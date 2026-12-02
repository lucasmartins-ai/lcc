"""agent-trajectories-v1 Part A (benchmarks/research/agent-trajectories-v1): converter, repository rule and the
independent checks, on synthetic rows. No SWE-smith data and no model call is used here."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1] / "benchmarks" / "research" / "agent-trajectories-v1"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


T = _load("trajectories")
A = _load("part_a")

INSTANCE = "pallets__jinja.ada0a9a6.lm_rewrite__i9fx70a0"


def _call(cid: str, name: str, args: dict) -> dict:
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _row(*tool_texts: str, tool_content_as_str: bool = False) -> str:
    msgs = [
        {"role": "system", "content": "You are an agent."},
        {"role": "user", "content": [{"type": "text", "text": "Fix the bug."}], "agent": "main"},
    ]
    for i, text in enumerate(tool_texts):
        cid = f"call_{i}"
        msgs.append({"role": "assistant", "content": f"step {i}", "thought": f"step {i}", "action": "x",
                     "agent": "main", "message_type": "action",
                     "tool_calls": [_call(cid, "bash", {"command": "cat a.py"})]})
        content = text if tool_content_as_str else [{"type": "text", "text": text}]
        msgs.append({"role": "tool", "content": content, "tool_call_ids": [cid], "agent": "main",
                     "message_type": "observation", "cache_control": {"type": "ephemeral"}})
    msgs.append({"role": "assistant", "content": "done"})
    return json.dumps(msgs)


# --- repository rule and conversion -----------------------------------------------------------------------------
@pytest.mark.parametrize(("iid", "repo"), [
    (INSTANCE, "pallets__jinja"),
    ("django-money__django-money.835c1ab8.func_pm_ctrl_shuffle__viqnyl9u", "django-money__django-money"),
    ("a.b__c.d.0123abcd.task", "a.b__c.d"),
    ("pallets__jinja.ada0a9a.task", None),  # 7 hex digits
    ("pallets__jinja.ada0a9a6", None),
    ("pallets__jinja.ADA0A9A6.task", None),
    ("", None),
])
def test_repository_rule(iid, repo):
    assert T.repository(iid) == repo


def test_convert_maps_roles_calls_and_results():
    p = T.convert(INSTANCE, _row("out 0\nline", "out 1"))
    assert [m["role"] for m in p] == ["system", "user", "assistant", "user", "assistant", "user", "assistant"]
    assert p[1] == {"role": "user", "text": "Fix the bug."}
    assert p[2] == {"role": "assistant", "text": "step 0",
                    "toolUses": [{"tool_use_id": "call_0", "tool": "bash", "input": {"command": "cat a.py"}}]}
    assert p[3] == {"role": "user", "text": "", "toolResults": [{"tool_use_id": "call_0", "text": "out 0\nline"}]}
    assert all(set(m) <= {"role", "text", "toolUses", "toolResults"} for m in p)  # thought/action/agent dropped


def test_convert_joins_text_blocks_and_accepts_string_content():
    msgs = json.loads(_row("x"))
    msgs[3]["content"] = [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]
    assert T.convert(INSTANCE, json.dumps(msgs))[3]["toolResults"][0]["text"] == "a\nb"
    assert T.convert(INSTANCE, _row("plain", tool_content_as_str=True))[3]["toolResults"][0]["text"] == "plain"


@pytest.mark.parametrize(("mutate", "reason"), [
    (lambda m: m[3].update(content=[{"type": "image", "source": {}}]), "non_text_block"),
    (lambda m: m[3].update(tool_call_ids=["a", "b"]), "tool_ids_not_one"),
    (lambda m: m[3].update(tool_call_ids=[]), "tool_ids_not_one"),
    (lambda m: m[2]["tool_calls"][0]["function"].update(arguments="[1, 2]"), "arguments_not_object"),
    (lambda m: m[2]["tool_calls"][0]["function"].update(arguments="{not json"), "arguments_not_object"),
    (lambda m: m[1].update(role="critic"), "unknown_role"),
])
def test_convert_refuses(mutate, reason):
    msgs = json.loads(_row("x"))
    mutate(msgs)
    with pytest.raises(T.Unconvertible, match=reason):
        T.convert(INSTANCE, json.dumps(msgs))


def test_convert_refuses_bad_instance_and_json():
    with pytest.raises(T.Unconvertible, match="instance_id"):
        T.convert("no-commit-here", _row("x"))
    with pytest.raises(T.Unconvertible, match="messages_json"):
        T.convert(INSTANCE, "{not json")


def test_checker_imports_no_lcc():
    code = (f"import sys; sys.path.insert(0, {str(HERE)!r}); import trajectories; "
            "assert not any(m == 'lcc' or m.startswith('lcc.') for m in sys.modules), 'lcc imported'")
    subprocess.run([sys.executable, "-I", "-c", code], check=True)


# --- A1 / A2 on hand-built compactions --------------------------------------------------------------------------
BIG = "\n".join(f"line {i} of the first output" for i in range(40))
SUB = "\n".join(BIG.split("\n")[2:12])  # lines 3-12 of BIG


def _payload() -> list[dict]:
    return T.convert(INSTANCE, _row(BIG, "short", SUB, BIG))


def _replace(payload: list[dict], m: int, text: str) -> list[dict]:
    out = json.loads(json.dumps(payload))
    out[m]["toolResults"][0]["text"] = text
    return out


def _stash(tmp_path: Path, text: str) -> tuple[Path, str]:
    d = tmp_path / "stash"
    d.mkdir(exist_ok=True)
    sha = hashlib.sha256(text.encode()).hexdigest()
    (d / sha).write_bytes(text.encode())
    return d, sha


def test_a1_rebuilds_every_pointer_form(tmp_path):
    c = _payload()
    stash, sha = _stash(tmp_path, "short")
    cp = _replace(c, 3, "[identical output kept at call_3]")
    cp = _replace(cp, 5, f"[removed: 1 line, 5 B · lcc recall {sha[:12]}]")
    cp = _replace(cp, 7, "[output = lines 3-12 of call_3]")
    assert T.check_a1(c, cp, stash) == {"violations": [], "normalized": 0}
    assert T.check_a2(c, cp) == []
    assert T.changed_results(c, cp) == 3


def test_a1_follows_a_pointer_chain(tmp_path):
    c = _payload()
    cp = _replace(_replace(c, 7, "[output = lines 3-12 of call_0]"), 3, "[identical output kept at call_3]")
    assert T.check_a1(c, cp, None)["violations"] == []


@pytest.mark.parametrize("bad", [
    "tampered_blob", "missing_blob", "wrong_pointer_id", "wrong_line_range", "edited_input", "edited_text",
    "reordered", "dropped_message",
])
def test_a1_catches(tmp_path, bad):
    c = _payload()
    stash, sha = _stash(tmp_path, "short")
    cp = _replace(c, 5, f"[removed: 1 line, 5 B · lcc recall {sha[:12]}]")
    if bad == "tampered_blob":
        (stash / sha).write_bytes(b"shorT")
    elif bad == "missing_blob":
        (stash / sha).unlink()
    elif bad == "wrong_pointer_id":
        cp = _replace(cp, 3, "[identical output kept at call_1]")
    elif bad == "wrong_line_range":
        cp = _replace(cp, 7, "[output = lines 2-11 of call_3]")
    elif bad == "edited_input":
        cp[2]["toolUses"][0]["input"]["command"] = "cat b.py"
    elif bad == "edited_text":
        cp[1]["text"] = "Fix the bug!"
    elif bad == "reordered":
        cp[2], cp[4] = cp[4], cp[2]
    elif bad == "dropped_message":
        del cp[-1]
    assert T.check_a1(c, cp, stash)["violations"], bad
    if bad in ("edited_input", "edited_text", "reordered", "dropped_message"):
        assert T.check_a2(c, cp), bad


def test_a1_counts_codex_normalization_not_violation():
    first = "Chunk ID: a\nWall time: 1s\nProcess exited with code 0\nOutput:\nhello"
    later = "Chunk ID: b\nWall time: 2s\nProcess exited with code 0\nOutput:\nhello"
    c = T.convert(INSTANCE, _row(first, later))
    cp = _replace(c, 3, "[identical output kept at call_1]")
    assert T.check_a1(c, cp, None) == {"violations": [], "normalized": 1}
    exit_differs = T.convert(INSTANCE, _row(first, later.replace("code 0", "code 1")))
    assert T.check_a1(exit_differs, _replace(exit_differs, 3, "[identical output kept at call_1]"), None)["violations"]


def test_a2_kept_allows_dropped_pairs_and_catches_edits():
    c = _payload()
    cp = json.loads(json.dumps(c))
    del cp[4:6]  # auto dropped call_1 with its result, and the message the drop left empty
    r = T.check_a2_kept(c, cp)
    assert r == {"violations": [], "dropped_calls": 1, "dropped_messages": 2}
    cp[2]["toolUses"][0]["input"] = {"command": "ls"}
    assert T.check_a2_kept(c, cp)["violations"]
    swapped = json.loads(json.dumps(c))
    swapped[1], swapped[-1] = swapped[-1], swapped[1]
    assert T.check_a2_kept(c, swapped)["violations"]


def test_changed_results_handles_repeated_ids():
    c = T.convert(INSTANCE, _row("a", "b"))
    c[5]["toolResults"][0]["tool_use_id"] = "call_0"  # an id that repeats
    assert T.changed_results(c, c) == 0
    assert T.changed_results(c, _replace(c, 5, "z")) == 1


def test_upper_bound_and_pooled_ci():
    assert T.upper_bound(128) == pytest.approx(1 - 0.05 ** (1 / 128))
    assert T.upper_bound(0) == 1.0
    rows = [("r1", 100, 80), ("r1", 100, 60), ("r2", 200, 200)]
    s = A.pooled_ci(rows)
    assert s["pooled"] == pytest.approx(1 - 340 / 400)
    assert s["ci95"][0] <= s["pooled"] <= s["ci95"][1]
    assert s["repositories"] == 2 and s["sessions"] == 3 and s["median"] == 0.2


# --- end to end with lcc (the pin on PYTHONPATH when run for the freeze) -----------------------------------------
@pytest.fixture
def word_tokens(monkeypatch):
    """A5 refuses approximate counts, and an exact one needs tiktoken's encoding cached offline, which CI lacks
    (lcc never downloads it). No test below asserts an A5 value, so A5 counts words here."""
    monkeypatch.setattr(A, "_tok", lambda text: len(text.split()))


def test_a5_refuses_an_approximate_count(monkeypatch):
    from lcc.token_budget import counters

    exact_or_not = counters.count_tokens
    monkeypatch.setattr(counters, "count_tokens", lambda text, model=None: exact_or_not(text, model, allow_exact=False))
    with pytest.raises(SystemExit, match="not exact"):
        A._tok.__wrapped__("x")  # past the lru_cache


@pytest.mark.usefixtures("word_tokens")
@pytest.mark.parametrize("mode", ["lossless", "stashed", "auto"])
def test_run_mode_on_a_synthetic_session(tmp_path, monkeypatch, mode):
    for k, v in A.ENV.items():
        monkeypatch.setenv(k, v)
    # 30 large distinct outputs (old ones are stashed) with one repeated at both ends (a lossless dedupe).
    large = "\n".join(f"line {i} of a long output with words" for i in range(200))
    many = [large] + [large.replace("long", f"v{i}") for i in range(30)] + [large]
    c = T.convert(INSTANCE, _row(*many))
    rec = A.run_mode(c, mode, tmp_path / mode, full=True)
    assert "error" not in rec, rec
    assert rec["a4"] and rec["blobs_after_a4"]
    if mode == "auto":
        assert rec["a2"]["violations"] == []
    else:
        assert rec["a1"]["violations"] == [] and rec["a2"] == [] and rec["lcc_violations"] == 0
        assert rec["changed"] >= 1  # not a vacuous pass: at least the duplicate was replaced
    if mode == "stashed":
        assert rec["blobs"], "stashed wrote no blob on a session with stale outputs"
    assert not (tmp_path / mode).exists()  # the stash is deleted after its checks


@pytest.mark.usefixtures("word_tokens")
def test_summarize_counts_a3_and_refuses_same_seed(tmp_path, monkeypatch):
    for k, v in A.ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(A, "ROOT", tmp_path)
    monkeypatch.setattr(A, "HERE", tmp_path)
    c = T.convert(INSTANCE, _row(BIG, "short"))
    passes = {1: [], 2: []}
    for n in (1, 2):
        for tid in ("t1", "t2"):
            rec = {"traj_id": tid, "repo": "pallets__jinja", "model": "m", "hashseed": str(n), "cwd": f"/c{n}",
                   "pin": "abc", "calls": 2, "results": 2, "sha_c": T.payload_sha(c), "tok_c": 10,
                   "modes": {m: A.run_mode(c, m, tmp_path / "s" / m, full=n == 1) for m in A.MODES}}
            passes[n].append(rec)
    passes[2][1]["modes"]["stashed"]["sha"] = "0" * 64  # t2 differs between passes
    passes[1].append({"traj_id": "t3", "repo": None, "model": "m", "hashseed": "1", "cwd": "/c1", "pin": "abc",
                      "unconvertible": "instance_id"})
    passes[2].append({**passes[1][-1], "hashseed": "2", "cwd": "/c2"})
    (tmp_path / "part-a").mkdir()
    for n, recs in passes.items():
        (tmp_path / "part-a" / f"pass{n}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    A.summarize()
    res = json.loads((tmp_path / "results-part-a.json").read_text())
    assert res["unconvertible"] == {"instance_id": 1} and res["convertible"] == 2
    assert res["modes"]["stashed"]["all"]["a3"] == 1 and res["modes"]["lossless"]["all"]["a3"] == 0
    assert [v["check"] for v in res["violations"]] == ["A3"]
    assert (tmp_path / "receipt-part-a.jsonl.gz").exists()
    (tmp_path / "part-a" / "pass2.jsonl").write_text(
        "".join(json.dumps({**r, "hashseed": "1"}) + "\n" for r in passes[2]))
    with pytest.raises(SystemExit, match="different PYTHONHASHSEED"):
        A.summarize()


def test_pooled_ci_empty_is_none():
    assert A.pooled_ci([])["pooled"] is None and A.pooled_ci([])["ci95"] is None
