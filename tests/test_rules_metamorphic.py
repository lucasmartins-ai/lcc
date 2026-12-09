"""Metamorphic properties of the rules modes' decisions (``lossy``, ``recoverable``, ``stashed``).

``tests/invariants.py`` checks that the output is well formed; these check that the rules decide
*correctly*: change the input in a way whose effect is known, and the decisions must move
(or not move) accordingly. Each is a hypothesis property over the transcripts of
``test_invariants_fuzz.py`` (unique tool ids; duplicate ids are covered there). Plain pytest runs
a fixed-seed batch; ``LCC_FUZZ_SECONDS`` switches to random seeds and a bigger batch.

1. renaming paths consistently (same length, same shape) changes no decision;
2. inserting an unrelated call away from the end changes no other call's decision, except for a
   call whose age crosses ``STALE_AFTER_MESSAGES`` / ``TRIM_MIN_AGE_MESSAGES`` (the documented
   position thresholds) and a lossless dedupe whose kept copy is such a call;
3. a Read followed by an Edit of the same file is never "recoverable from disk";
4. naming a file in the goal never removes more than before;
5. a later whole-file Read of X never turns a removal of another call back into a keep.
"""

from __future__ import annotations

import os
import re
from typing import Any

import pytest

pytest.importorskip("hypothesis")

from hypothesis import HealthCheck, assume, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from invariants import Rejected, compact  # noqa: E402
from lcc.relevance.transcript_rules import (  # noqa: E402
    STALE_AFTER_MESSAGES,
    TRIM_MIN_AGE_MESSAGES,
)
from test_invariants_fuzz import PATHS, SUMMARY, transcripts  # noqa: E402

MODES = ("lossy", "recoverable", "stashed")
REMOVALS = {"drop", "trim", "replace"}
RECOVERABLE = ("recoverable_file_read", "replace_disk_verified")
TAIL = 6  # preserve_recent: the newest messages are pinned and never change
BUDGET = float(os.environ.get("LCC_FUZZ_SECONDS") or 0)

PROPERTY = settings(
    max_examples=int(max(40, BUDGET * 3)), deadline=None, database=None,
    derandomize=not BUDGET, suppress_health_check=list(HealthCheck),
)
# Long enough (about 60-90 messages) for calls to cross the age thresholds.
LONG = transcripts(dup_ids=False, min_calls=25, max_calls=45)
Payload = list[dict[str, Any]]
Decisions = dict[str, tuple[str, str, int]]


@pytest.fixture(autouse=True)
def _private_stash(tmp_path, monkeypatch):
    monkeypatch.setenv("LCC_STASH_DIR", str(tmp_path / "stash"))


def decide_with_targets(payload: Payload, goal: str, mode: str) -> tuple[Decisions, dict[str, str]]:
    """:func:`decide`, plus call id -> ``kept_at`` (the kept copy) for every lossless dedupe."""
    try:
        result = compact(payload, mode, goal)
    except Rejected:
        assume(False)
    decisions = [d for d in result.decisions if d["source"] != "pin"]
    return ({d["id"]: (d["decision"], d["reason"], d["message_index"]) for d in decisions},
            {d["id"]: d["kept_at"] for d in decisions if d["decision"] == "dedupe"})


def decide(payload: Payload, goal: str, mode: str) -> Decisions:
    """call id -> (decision, reason, message index) for every call the mode could change."""
    return decide_with_targets(payload, goal, mode)[0]


def pair(call_id: str, tool: str, args: dict[str, Any], text: str) -> Payload:
    return [{"role": "assistant", "text": "", "toolUses": [
                {"tool_use_id": call_id, "tool": tool, "input": args}]},
            {"role": "user", "text": "", "toolResults": [{"tool_use_id": call_id, "text": text}]}]


def slots(payload: Payload) -> list[int]:
    """Where a call pair can go: before an assistant message, clear of the pinned tail, with a
    call after it (so the pair is never the latest result)."""
    last_call = max((i for i, m in enumerate(payload) if m.get("toolUses")), default=0)
    return [i for i, m in enumerate(payload)
            if 1 <= i <= min(len(payload) - TAIL - 1, last_call) and m["role"] == "assistant"]


def insert(payload: Payload, at: int, extra: Payload) -> Payload:
    return [*payload[:at], *extra, *payload[at:]]


def rotate(text: str) -> str:
    """Shift ASCII letters by one: same length and shape, another name."""
    return re.sub(r"[A-Za-z]", lambda m: chr((ord(m.group()) - (65 if m.group() < "a" else 97) + 1)
                                              % 26 + (65 if m.group() < "a" else 97)), text)


NAMES = sorted({*PATHS, "/work", *(re.split(r"[/\\]", p)[-1] for p in PATHS)}, key=len, reverse=True)
NAME_RE = re.compile("|".join(map(re.escape, NAMES)))


def _renamed(match: re.Match[str]) -> str:
    stem, dot, ext = match.group().rpartition(".")
    return rotate(stem) + dot + ext if dot else rotate(ext)  # "/work", the workdir, has none


def rename(value: Any) -> Any:
    """Rename every known path, bare file name and the workdir (extension kept), in one pass."""
    if isinstance(value, str):
        return NAME_RE.sub(_renamed, value)
    if isinstance(value, list):
        return [rename(v) for v in value]
    if isinstance(value, dict):
        return {k: rename(v) for k, v in value.items()}
    return value


@PROPERTY
@given(case=LONG, mode=st.sampled_from(MODES))
def test_renaming_paths_changes_no_decision(case: tuple[Payload, str], mode: str) -> None:
    payload, goal = case
    assert decide(rename(payload), rename(goal), mode) == decide(payload, goal, mode)


def with_unrelated_call(payload: Payload, at: int) -> Payload:
    # `pwd` is read-only (no later write), its output is unique, and it names no file.
    return insert(payload, at, pair("zz-unrelated", "Bash", {"command": "pwd"},
                                    "/zz/unrelated-output"))


def check_unrelated_call(payload: Payload, goal: str, mode: str, at: int) -> None:
    """Property 2 at one slot: insert an unrelated call at ``at`` and compare the decisions."""
    inserted = with_unrelated_call(payload, at)
    before, kept_at = decide_with_targets(payload, goal, mode)
    after, kept_at_after = decide_with_targets(inserted, goal, mode)
    # recoverable/stashed build on the lossy rules and may show another reason there (a lossless
    # dedupe), so read the positional protection from lossy, before and after the insertion.
    rules = before if mode == "lossy" else decide(payload, goal, "lossy")
    rules_after = after if mode == "lossy" else decide(inserted, goal, "lossy")
    last = len(payload) - 1  # last message index

    def changed(call_id: str | None) -> bool:  # kept <-> replaced, not a reason within one
        return call_id in before and call_id in after and before[call_id][0] != after[call_id][0]

    for call_id, (decision, reason, index) in before.items():
        # Two messages were inserted: a call before the slot ages by 2 and may cross a threshold.
        old_age = last - index
        crosses = index < at and old_age <= max(STALE_AFTER_MESSAGES, TRIM_MIN_AGE_MESSAGES) \
            < old_age + 2
        # `call_before_latest_error` is positional by design: a call inserted right before the
        # latest error becomes that "call before".
        moved = (rules[call_id][1] == "call_before_latest_error"
                 and rules_after[call_id][1] != "call_before_latest_error")
        if crosses or reason == "call_before_latest_error" or moved:
            continue
        # A lossless dedupe points at a later copy kept whole, and recoverable/stashed never point
        # at a result they replace. When that copy's own decision moves (it crossed a threshold,
        # so stashed now stashes it), the dedupe moves with it: to a keep, a stash, or another
        # copy. The copy is checked in its own turn of this loop; this call's rules must hold.
        if changed(kept_at.get(call_id)) or changed(kept_at_after.get(call_id)):
            assert rules_after[call_id][:2] == rules[call_id][:2], (
                f"{mode}: an unrelated call at {at} moved the rules decision of {call_id}: "
                f"{rules[call_id][:2]} -> {rules_after[call_id][:2]}"
            )
            continue
        assert after[call_id][:2] == (decision, reason), (
            f"{mode}: an unrelated call at {at} moved {call_id}: "
            f"{(decision, reason)} -> {after[call_id][:2]}"
        )


@PROPERTY
@given(case=LONG, mode=st.sampled_from(MODES), data=st.data())
def test_an_unrelated_call_changes_no_other_decision(
    case: tuple[Payload, str], mode: str, data: st.DataObject
) -> None:
    payload, goal = case
    candidates = slots(payload)
    assume(candidates)
    check_unrelated_call(payload, goal, mode, data.draw(st.sampled_from(candidates)))


def _stale_copy_case() -> Payload:
    """``ls`` and a later Read print the same 2000 characters; the Read's call is exactly
    ``STALE_AFTER_MESSAGES`` messages from the end, so two more messages make it a stale read."""
    same = "a" * 2000  # under LARGE_RESULT_CHARS: neither result is ever trimmed
    head = [{"role": "user", "text": "router"},
            *pair("ls", "Bash", {"command": "ls"}, same),
            *pair("read", "Read", {"file_path": "jobs/tenant_import.py"}, same)]
    end = [*pair("last", "Bash", {"command": "date"}, "Tue Dec  8"),
           *({"role": "user", "text": f"next {i}"} for i in range(TAIL))]
    # The Read's call is message 3: pad until the last message is STALE_AFTER_MESSAGES after it.
    pad = 3 + STALE_AFTER_MESSAGES + 1 - len(head) - len(end)
    steps = [{"role": "user" if i % 2 else "assistant", "text": f"step {i}"} for i in range(pad)]
    return [*head, *steps, *end]


def test_a_dedupe_follows_its_kept_copy_across_the_stale_threshold() -> None:
    """Regression for the nightly fuzz failure (2026-10-26 to 2026-12-07): the inserted call is
    unrelated, but it ages the kept copy of a lossless dedupe past ``STALE_AFTER_MESSAGES``.

    stashed then stashes that copy, and a pointer never names a replaced result, so the earlier
    duplicate is kept whole instead. One full copy stays either way; the property allows it."""
    payload = _stale_copy_case()
    at = 5  # the first padding message, after both copies
    assert at in slots(payload)
    before, kept_at = decide_with_targets(payload, "router", "stashed")
    after, kept_at_after = decide_with_targets(with_unrelated_call(payload, at), "router", "stashed")
    assert (before["ls"][:2], kept_at["ls"]) == (("dedupe", "identical_output_kept_later"), "read")
    assert before["read"][:2] == ("keep", "not_stash_eligible")
    assert after["read"][:2] == ("replace", "stashed:stale_read_far_from_recent_work")
    assert after["ls"][:2] == ("keep", "not_stash_eligible")
    assert "ls" not in kept_at_after
    for mode in MODES:
        check_unrelated_call(payload, "router", mode, at)


def _nightly_2026_12_07() -> Payload:
    """The input the nightly shrank to in run 47829905498 (inserted at slot 34): ``a4`` (``ls``)
    and ``a16`` (a Read) print the same 2000 characters, and ``a16`` sits at age 40."""
    def use(i: int) -> dict[str, Any]:
        if i in (4, 42):
            return {"tool_use_id": f"a{i}", "tool": "Bash", "input": {"command": "ls"}}
        return {"tool_use_id": f"a{i}", "tool": "Read",
                "input": {"file_path": "jobs/tenant_import.py"}}

    def res(i: int) -> dict[str, Any]:
        if i in (4, 16):
            return {"tool_use_id": f"a{i}", "text": "a" * 2000}
        return {"tool_use_id": f"a{i}", "text": "a" * 8000, "is_error": True}

    blank = {"role": "user", "text": "\ufeff"}
    summary = {"role": "user", "text": f"{SUMMARY}\ufeff"}
    # (call ids, results in one message?, then the plain messages after the results)
    turns: list[tuple[range, bool, list[dict[str, Any]]]] = [
        (range(1, 4), False, []), (range(4, 5), False, [blank]), (range(5, 6), False, [blank]),
        (range(6, 8), False, [blank]), (range(8, 11), False, [blank]),
        (range(11, 12), False, []), (range(12, 13), False, [summary]),
        (range(13, 15), False, [blank, summary]), (range(15, 18), False, []),
        (range(18, 19), False, []), (range(19, 21), False, []),
        (range(21, 24), False, [blank]), (range(24, 27), True, []),
        (range(27, 28), False, [blank]), (range(28, 30), True, []),
        (range(30, 31), False, []), (range(31, 32), False, [blank]),
        *((range(i, i + 1), False, []) for i in range(32, 36)),
        (range(36, 39), True, []), (range(39, 42), True, []), (range(42, 43), False, []),
    ]
    payload: Payload = [{"role": "user", "text": "router"}]
    for ids, together, after in turns:
        payload.append({"role": "assistant", "text": "", "toolUses": [use(i) for i in ids]})
        if together:
            payload.append({"role": "user", "text": "", "toolResults": [res(i) for i in ids]})
        else:
            payload += [{"role": "user", "text": "", "toolResults": [res(i)]} for i in ids]
        payload += after
    return [*payload, {"role": "user", "text": "router"}]


def test_the_nightly_failing_input_of_2026_12_07() -> None:
    payload = _nightly_2026_12_07()
    assert len(payload) == 71
    before, kept_at = decide_with_targets(payload, "router", "stashed")
    after = decide(with_unrelated_call(payload, 34), "router", "stashed")
    assert (before["a4"][:2], kept_at["a4"]) == (("dedupe", "identical_output_kept_later"), "a16")
    assert (after["a4"][:2], after["a16"][:2]) == (
        ("keep", "not_stash_eligible"), ("replace", "stashed:stale_read_far_from_recent_work"))
    for mode in MODES:
        check_unrelated_call(payload, "router", mode, 34)


@PROPERTY
@given(case=LONG, mode=st.sampled_from(("recoverable", "stashed")),
       path=st.sampled_from([p for p in PATHS if p.startswith("/")]), data=st.data())
def test_a_read_then_an_edit_is_never_recoverable_from_disk(
    case: tuple[Payload, str], mode: str, path: str, data: st.DataObject
) -> None:
    payload, goal = case
    candidates = slots(payload)
    assume(candidates)
    first = data.draw(st.sampled_from(candidates))
    second = data.draw(st.sampled_from([c for c in candidates if c >= first]))
    body = "\n".join(f"line {n} of the file" for n in range(40))
    edited = insert(payload, second, pair("zz-edit", "Edit", {
        "file_path": path, "old_string": "line 3", "new_string": "line three"}, "edited"))
    edited = insert(edited, first, pair("zz-read", "Read", {"file_path": path}, body))
    reason = decide(edited, goal, mode)["zz-read"][1]
    assert not any(tag in reason for tag in RECOVERABLE), (
        f"{mode}: a Read of {path} followed by an Edit of it is {reason}"
    )


def test_a_read_without_an_edit_is_recoverable_in_the_same_setup() -> None:
    """The control for the property above: drop the Edit and the pointer is allowed."""
    path = "/work/src/a.py"
    body = "\n".join(f"line {n} of the file" for n in range(40))
    payload = [{"role": "user", "text": "router"},
               *pair("zz-read", "Read", {"file_path": path}, body),
               *({"role": "user", "text": f"next {i}"} for i in range(TAIL + 1))]
    assert decide(payload, "router", "recoverable")["zz-read"][1] == "recoverable_file_read"


@PROPERTY
@given(case=LONG, mode=st.sampled_from(MODES), named=st.sampled_from(
    [*PATHS, *(re.split(r"[/\\]", p)[-1] for p in PATHS)]))
def test_naming_a_file_in_the_goal_only_protects_more(
    case: tuple[Payload, str], mode: str, named: str
) -> None:
    payload, goal = case
    before = {i for i, (d, _r, _m) in decide(payload, goal, mode).items() if d in REMOVALS}
    after = {i for i, (d, _r, _m) in decide(payload, f"{goal} {named}", mode).items()
             if d in REMOVALS}
    assert after <= before, f"{mode}: naming {named!r} in the goal removed {sorted(after - before)}"


@PROPERTY
@given(case=LONG, mode=st.sampled_from(MODES),
       path=st.sampled_from(PATHS), data=st.data())
def test_a_later_whole_file_read_never_unstashes_anything_else(
    case: tuple[Payload, str], mode: str, path: str, data: st.DataObject
) -> None:
    payload, goal = case
    candidates = slots(payload)
    assume(candidates)
    at = data.draw(st.sampled_from(candidates))
    extra = pair("zz-reread", "Read", {"file_path": path}, "a whole file\n" * 20)
    before = decide(payload, goal, mode)
    after = decide(insert(payload, at, extra), goal, mode)
    for call_id, (decision, reason, _index) in before.items():
        if decision in REMOVALS:
            assert after[call_id][0] != "keep", (
                f"{mode}: a later read of {path} un-removed {call_id} ({reason} -> "
                f"{after[call_id][1]})"
            )
