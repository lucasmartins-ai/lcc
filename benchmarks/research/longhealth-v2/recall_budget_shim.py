"""LongHealth v2: stdio MCP recall wrapper adding a cumulative per-answer token budget (N - P).

Wraps v1's frozen `recall_shim.py` without editing it. Enforces:
- $RECALL_MAX_CALLS (default 8, from v1)
- $RECALL_MAX_TOKENS (default 20000 per call, from v1)
- $RECALL_MAX_TOTAL_TOKENS (session budget N - P for `stashed_tN`; unset/negative = unlimited)

When a recall would exceed the remaining total budget, it returns the longest prefix that fits
within the remaining budget (including its truncation notice) and logs `budget_hit=True`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

V1_DIR = Path(__file__).resolve().parent.parent / "longhealth-v1"
if str(V1_DIR) not in sys.path:
    sys.path.insert(0, str(V1_DIR))

import recall_shim as v1_shim  # noqa: E402

BUDGET_NOTICE = "\n[recall truncated: session recall token budget reached]"


def do_recall_budgeted(args: dict[str, Any], state: dict[str, Any]) -> tuple[str, bool]:
    from lcc.relevance.transcript_stash import StashError, recall

    max_calls = int(os.environ.get("RECALL_MAX_CALLS", "8"))
    max_per_call = int(os.environ.get("RECALL_MAX_TOKENS", "20000"))
    raw_total = os.environ.get("RECALL_MAX_TOTAL_TOKENS", "").strip()
    parsed_total = int(raw_total) if raw_total else None
    max_total = parsed_total if (parsed_total is not None and parsed_total >= 0) else None

    state["calls"] += 1
    spent = int(state.get("total_tokens", 0))
    rec: dict[str, Any] = {"n": state["calls"], "id": args.get("id"), "lines": args.get("lines")}

    if state["calls"] > max_calls:
        v1_shim._log(dict(rec, ok=False, error="cap"))
        return (
            f"recall limit reached ({max_calls} calls per answer); answer with what you have.",
            True,
        )

    if max_total is not None and spent >= max_total:
        v1_shim._log(dict(rec, ok=False, error="budget", total_tokens=spent, max_total=max_total))
        return "recall token budget reached; answer with what you have.", True

    sid, lines = args.get("id"), args.get("lines")
    if not isinstance(sid, str) or not (lines is None or isinstance(lines, str)):
        v1_shim._log(dict(rec, ok=False, error="bad arguments"))
        return 'recall failed: id must be a string and lines a string such as "40-120"', True

    try:
        text = recall(sid.strip(), lines or None, ledger=False)
    except (StashError, TypeError, ValueError) as exc:
        v1_shim._log(dict(rec, ok=False, error=str(exc)[:200]))
        return f"recall failed: {exc}", True

    rem = (max_total - spent) if max_total is not None else None
    per_call_notice = (
        f'\n[recall truncated at {max_per_call} tokens; pass lines="a-b" for the rest]'
    )

    def _fit_with_notice(src: str, limit: int, notice: str) -> str:
        notice_toks = v1_shim._tokens(notice)
        if limit <= notice_toks:
            fitted, _ = v1_shim._truncate(src, max(0, limit))
            return fitted
        body, _ = v1_shim._truncate(src, limit - notice_toks)
        combined = body + notice
        if v1_shim._tokens(combined) > limit:
            combined, _ = v1_shim._truncate(combined, limit)
        return combined

    budget_hit = False
    cut = False
    text_toks = v1_shim._tokens(text)
    if rem is not None and text_toks > rem and rem <= max_per_call:
        budget_hit = True
        cut = True
        out_text = _fit_with_notice(text, rem, BUDGET_NOTICE)
    elif text_toks > max_per_call:
        cut = True
        out_text = _fit_with_notice(text, max_per_call, per_call_notice)
        if rem is not None and v1_shim._tokens(out_text) > rem:
            budget_hit = True
            out_text = _fit_with_notice(text, rem, BUDGET_NOTICE)
    else:
        out_text = text
        if rem is not None and v1_shim._tokens(out_text) > rem:
            budget_hit = True
            cut = True
            out_text = _fit_with_notice(text, rem, BUDGET_NOTICE)

    toks = v1_shim._tokens(out_text)
    state["total_tokens"] = spent + toks
    v1_shim._log(
        dict(
            rec,
            ok=True,
            truncated=cut,
            budget_hit=budget_hit,
            chars=len(out_text),
            tokens=toks,
            total_tokens=state["total_tokens"],
            max_total=max_total,
            text=out_text,
        )
    )
    return out_text, False


def handle(msg: dict[str, Any], state: dict[str, Any]) -> dict[str, Any] | None:
    if msg.get("method") == "tools/call":
        mid = msg.get("id")
        p = msg.get("params") or {}
        if p.get("name") != "recall":
            v1_shim._log(
                {"n": state["calls"], "ok": False, "error": f"unknown tool {p.get('name')}"}
            )
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32602, "message": "unknown tool"},
            }
        text, err = do_recall_budgeted(p.get("arguments") or {}, state)
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {"content": [{"type": "text", "text": text}], "isError": err},
        }
    return v1_shim.handle(msg, state)


def main() -> None:
    state: dict[str, Any] = {"calls": 0, "total_tokens": 0}
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        out = handle(msg, state)
        if out is not None:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
