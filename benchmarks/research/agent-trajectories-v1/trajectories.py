"""agent-trajectories-v1: the converter and the independent Part A checks (protocol: PROTOCOL.md here).

Standard library only. This module never imports lcc: A1 and A2 must not trust the code they check
(a test asserts `lcc` stays out of `sys.modules` after importing it).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

REPO_RE = re.compile(r"^(.+)\.[0-9a-f]{8}\.[^.]+$")
DROPPED_KEYS = frozenset({"thought", "action", "agent", "message_type", "cache_control"})  # Amendment 1
ROLES = frozenset({"system", "user", "assistant", "tool"})

# The pointer forms lcc documents (transcript_lossless.py, transcript_stash.py), copied, not imported.
IDENTICAL_RE = re.compile(r"^\[identical output kept at (.+)\]$")
LINES_RE = re.compile(r"^\[output = lines ([1-9][0-9]*)-([1-9][0-9]*) of (.+)\]$")
STASH_RE = re.compile(
    r"^\[removed: (?:\d+ tokens|\d+ lines?, \d+(?:\.\d)? K?B)(?: · [^\n]*)? · lcc recall ([0-9a-f]{12})\]$"
)
HEADER_RE = re.compile(
    r"^(?:Chunk ID|Wall time|Process exited with code|Process running with session ID|Original token count)\b.*$"
)
VOLATILE_RE = re.compile(r"^(?:Chunk ID|Wall time|Original token count):")
HEX64 = re.compile(r"^[0-9a-f]{64}$")


class Unconvertible(ValueError):
    """A row the protocol leaves out of both parts; str(e) is the reason counted."""


def repository(instance_id: str) -> str | None:
    m = REPO_RE.match(instance_id or "")
    return m.group(1) if m else None


# --- conversion -------------------------------------------------------------------------------------------------
def _text(content) -> str:
    """A string is one text (Amendment 1); a list must hold only text blocks, joined by newlines."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise Unconvertible("non_text_block")
    parts = []
    for b in content:
        if not (isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)):
            raise Unconvertible("non_text_block")
        parts.append(b["text"])
    return "\n".join(parts)


def convert(instance_id: str, messages_json: str) -> list[dict]:
    """One SWE-agent row -> an lcc transcript payload (one message per SWE-agent message, in order)."""
    if repository(instance_id) is None:
        raise Unconvertible("instance_id")
    try:
        messages = json.loads(messages_json)
    except (TypeError, ValueError):
        raise Unconvertible("messages_json") from None
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise Unconvertible("messages_json")
    out = []
    for m in messages:
        role = m.get("role")
        if role not in ROLES:
            raise Unconvertible("unknown_role")
        text = _text(m.get("content"))
        if role == "tool":
            ids = m.get("tool_call_ids")
            if not (isinstance(ids, list) and len(ids) == 1 and isinstance(ids[0], str) and ids[0]):
                raise Unconvertible("tool_ids_not_one")
            out.append({"role": "user", "text": "", "toolResults": [{"tool_use_id": ids[0], "text": text}]})
            continue
        entry = {"role": role, "text": text}
        uses = []
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            args = fn.get("arguments")
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                raise Unconvertible("arguments_not_object") from None
            if not isinstance(args, dict) or not isinstance(call.get("id"), str) or not isinstance(fn.get("name"), str):
                raise Unconvertible("arguments_not_object")
            uses.append({"tool_use_id": call["id"], "tool": fn["name"], "input": args})
        if uses:
            entry["toolUses"] = uses
        out.append(entry)
    return out


# --- canonical form ---------------------------------------------------------------------------------------------
def _dump(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def canon(payload: list[dict]) -> list[tuple]:
    """Per message: (role, text, ((id, tool, input json), ...), ((id, text), ...)). Missing lists are empty."""
    return [
        (
            m.get("role"),
            m.get("text") or "",
            tuple((c.get("tool_use_id"), c.get("tool"), _dump(c.get("input") or {})) for c in m.get("toolUses") or []),
            tuple((r.get("tool_use_id"), r.get("text") or "") for r in m.get("toolResults") or []),
        )
        for m in payload
    ]


def payload_sha(payload: list[dict]) -> str:
    return hashlib.sha256(_dump(canon(payload)).encode("utf-8", "surrogatepass")).hexdigest()


def comparable_lines(text: str) -> list[str]:
    lines = text.split("\n")
    end = 0
    while end < len(lines) and HEADER_RE.match(lines[end]):
        end += 1
    if end < len(lines) and lines[end] == "Output:":
        return [x for x in lines[:end] if not VOLATILE_RE.match(x)] + lines[end:]
    return lines


# --- A1: rebuild C from C' (+ stash) ----------------------------------------------------------------------------
def stash_blob(stash: Path, short: str) -> str:
    """The text of the one blob whose name starts with `short`, after re-hashing it. Raises ValueError."""
    names = [p for p in stash.iterdir() if HEX64.match(p.name) and p.name.startswith(short)] if stash.is_dir() else []
    if len(names) != 1:
        raise ValueError("blob_missing" if not names else "blob_ambiguous")
    data = names[0].read_bytes()
    if hashlib.sha256(data).hexdigest() != names[0].name:
        raise ValueError("blob_corrupt")
    return data.decode("utf-8")


def rebuild(compacted: list[dict], stash: Path | None) -> tuple[list[tuple], list[dict]]:
    """C' (+ stash) -> (rebuilt canon, unresolved pointers). Pointers resolve to C' texts, chains followed."""
    c = canon(compacted)
    by_id: dict[str, list[str]] = {}
    for _, _, _, results in c:
        for rid, text in results:
            by_id.setdefault(rid, []).append(text)
    problems: list[dict] = []

    def resolve(text: str, depth: int = 0) -> str:
        if depth > 32:
            raise ValueError("pointer_loop")
        if m := IDENTICAL_RE.match(text):
            return resolve(_target(m.group(1)), depth + 1)
        if m := LINES_RE.match(text):
            a, b = int(m.group(1)), int(m.group(2))
            lines = resolve(_target(m.group(3)), depth + 1).split("\n")
            if b < a or b > len(lines):
                raise ValueError("line_range")
            return "\n".join(lines[a - 1 : b])
        if (m := STASH_RE.match(text)) and stash is not None:
            return stash_blob(stash, m.group(1))
        return text

    def _target(rid: str) -> str:
        texts = by_id.get(rid) or []
        if len(texts) != 1:
            raise ValueError("pointer_target_missing" if not texts else "pointer_target_ambiguous")
        return texts[0]

    out = []
    for i, (role, text, calls, results) in enumerate(c):
        rebuilt = []
        for rid, rtext in results:
            try:
                rebuilt.append((rid, resolve(rtext)))
            except (ValueError, OSError, UnicodeDecodeError) as e:
                problems.append({"m": i, "why": str(e) if isinstance(e, ValueError) else type(e).__name__})
                rebuilt.append((rid, rtext))
        out.append((role, text, calls, tuple(rebuilt)))
    return out, problems


def check_a1(original: list[dict], compacted: list[dict], stash: Path | None) -> dict:
    """Byte-for-byte reconstruction. `normalized` counts results equal only under lcc's documented Codex rule."""
    want = canon(original)
    got, problems = rebuild(compacted, stash)
    viol = [{"m": p["m"], "why": p["why"]} for p in problems]
    normalized = 0
    if len(got) != len(want):
        return {"violations": viol + [{"m": -1, "why": "message_count"}], "normalized": 0}
    for i, (g, w) in enumerate(zip(got, want, strict=True)):
        if g == w:
            continue
        if g[:3] == w[:3] and [r[0] for r in g[3]] == [r[0] for r in w[3]]:
            bad = [(a, b) for a, b in zip(g[3], w[3], strict=True) if a != b]
            if all(comparable_lines(a[1]) == comparable_lines(b[1]) for a, b in bad):
                normalized += len(bad)
                continue
        viol.append({"m": i, "why": "differs"})
    return {"violations": viol, "normalized": normalized}


# --- A2: never cut ----------------------------------------------------------------------------------------------
def check_a2(original: list[dict], compacted: list[dict]) -> list[dict]:
    """lossless/stashed: same messages in the same order; only tool-result texts may differ."""
    a, b = canon(original), canon(compacted)
    if len(a) != len(b):
        return [{"m": -1, "why": "message_count"}]
    viol = []
    for i, (x, y) in enumerate(zip(a, b, strict=True)):
        if x[0] != y[0] or x[1] != y[1]:
            viol.append({"m": i, "why": "role_or_text"})
        elif x[2] != y[2]:
            viol.append({"m": i, "why": "calls"})
        elif [r[0] for r in x[3]] != [r[0] for r in y[3]]:
            viol.append({"m": i, "why": "result_ids"})
    return viol


def check_a2_kept(original: list[dict], compacted: list[dict]) -> dict:
    """auto: every kept message and call is byte-identical to C, in C's order (greedy in-order alignment)."""
    a, b = canon(original), canon(compacted)

    def sub(small, big) -> bool:
        it = iter(big)
        return all(any(s == x for x in it) for s in small)

    viol, j = [], 0
    for i, (role, text, calls, results) in enumerate(b):
        while j < len(a) and not (a[j][0] == role and a[j][1] == text and sub(calls, a[j][2])
                                  and sub([r[0] for r in results], [r[0] for r in a[j][3]])):
            j += 1
        if j == len(a):
            viol.append({"m": i, "why": "no_match_in_order"})
            break
        j += 1
    n_calls = lambda c: sum(len(m[2]) for m in c)  # noqa: E731
    return {"violations": viol, "dropped_calls": n_calls(a) - n_calls(b), "dropped_messages": len(a) - len(b)}


def changed_results(original: list[dict], compacted: list[dict]) -> int:
    """Results of C not kept verbatim in C' (changed or dropped), as a multiset of (id, text): ids may repeat."""
    from collections import Counter

    keep = Counter(r for m in canon(compacted) for r in m[3])
    return sum((Counter(r for m in canon(original) for r in m[3]) - keep).values())


def upper_bound(n: int) -> float:
    """One-sided 95% upper bound on a failure share after 0 failures in n independent units."""
    return 1 - 0.05 ** (1 / n) if n else 1.0
