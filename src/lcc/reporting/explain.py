"""Human-readable explanation of a relevance compaction report.

The report already records every decision, its score, its source and a reason code. This module
turns that into the answer to the question a person actually asks when a compaction pass looks
wrong: *why was this block dropped, and what was in it?*

Nothing here re-runs compaction or touches the network. It reads the report, and optionally the
source file, so a reviewer can audit a pass after the fact.
"""

from __future__ import annotations

import re
from typing import Any

#: C0 controls except tab/newline, DEL, and C1 controls (incl. the 8-bit CSI ``\x9b``).
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def terminal_safe(text: str) -> str:
    """Escape control characters so untrusted report or source text cannot drive a terminal.

    A report or ``--source`` file can carry tool output from anywhere (web pages, logs); an
    ANSI/OSC escape in it would otherwise recolour, hide or rewrite what ``lcc explain``
    prints, or set the terminal title/clipboard. Escapes become visible ``\\x1b`` text.
    """
    return _CONTROL.sub(lambda match: f"\\x{ord(match.group()):02x}", text)


#: Reason code to plain-language explanation. Keys are exact codes; ``DYNAMIC_REASONS`` covers
#: the codes that carry a payload after a prefix.
REASON_EXPLANATIONS: dict[str, str] = {
    # model-scored path
    "score_above_threshold": "scored at or above the keep threshold",
    "score_in_trim_band": "borderline: only a bounded head of the block was kept",
    "score_in_trim_band_kept_whole": "borderline: too short to trim, so it was kept whole",
    "score_below_threshold": "scored below the drop threshold",
    # locally scored path
    "lexical_overlap": "shares words with the objective (local scorer)",
    "no_lexical_overlap": "shares no words with the objective (local scorer)",
    "short_block": "below the scoring floor, so it was never judged",
    "jev_unavailable_fail_safe": "the model scorer was unavailable, so nothing was dropped",
    # laya local model path
    "laya_unavailable_fail_safe": (
        "the local Laya decision model was unavailable, so nothing was dropped"
    ),
    "laya_context_limit_exceeded": (
        "context exceeded Laya's verified token limit without naive truncation, kept fail-safe"
    ),
    "insufficient_context": "context too large for the local decision model",
    "laya": "scored by local Laya decision model",
    # deterministic safety net
    "negation_or_exception_present": "carries a negation or an exception",
    "literal_value_present": "carries a literal value (number, unit, date or identifier)",
    "quoted_speech_present": "carries quoted third-party speech",
    "diagnostic_log_signal": "carries an error, warning, or test-failure diagnostic line",
    # sufficiency + confidence + type-aware trim (ADR 0014)
    "semantic_sufficiency_restoration": "restored by sufficiency: linked to kept content",
    "high_risk_conservative_retention": "high-stakes content kept despite a low score",
    "low_confidence_kept": "low judge confidence, kept instead of dropped",
    "low_confidence_trimmed": "low judge confidence, trimmed instead of dropped",
    "trim_unsafe_kept_whole": "borderline but no safe trim boundary exists, kept whole",
    # tool-call mode (docs/TOOL_CALLS.md)
    "result_still_needed": "the judge says this tool output is still needed",
    "call_kept_result_trimmed": (
        "the call still matters but its output is spent: only the head was kept"
    ),
    "short_result_kept_whole": (
        "the call still matters and the output was too short to trim, so it was kept whole"
    ),
    "call_and_result_not_needed": "the judge says this call and its output are spent",
    "pinned_first_message": "the first message is never scored",
    "pinned_recent": "inside the newest messages, which are never scored",
    "not_judged_fail_safe": (
        "the judge gave no complete answer for this call, so it was kept unjudged"
    ),
    "error_result_kept": "a failed tool result is never removed on the judge's word",
    # provider="rules" (offline policy, docs/TOOL_CALLS.md)
    "not_stash_eligible": "no stash rule applies to this call (kept as is)",
    "identical_output_kept_later": "the same output is kept unchanged later in the session",
    "stale_read_far_from_recent_work": "an old file read, far from the recent work",
    "already_stashed": "already a stash pointer from an earlier pass",
}

#: Reason codes whose explanation depends on the payload after the prefix.
DYNAMIC_REASONS: dict[str, str] = {
    "evidence_in_": "written in another language than the objective ({payload}), kept because "
    "sharing no tokens with an English objective is not evidence of irrelevance",
    "link_terms:": "shares distinctive terms ({payload}) with a block that is being kept, so it "
    "is pulled in to avoid keeping a conclusion without its supporting evidence",
    "supersedes_value:": "revises or corrects a value carried by a kept block ({payload}), so it "
    "is kept to avoid leaving a superseded figure with no sign that it was replaced",
    "supports:": "supports kept content ({payload})",
    "qualifies:": "qualifies kept content ({payload})",
    "contradicts:": "contradicts kept content ({payload}), kept for review rather than dropped",
    "supersedes:": "supersedes kept content ({payload})",
    "duplicates:": "duplicates kept content ({payload})",
    "protected:": "explicitly protected ({payload}), never scored",
    "kept_by:": "kept by an explicit rule ({payload})",
    "sticky_decision:": "reused sticky decision first made by {payload}",
    "superseded_by_later_call:": "a later call ({payload}) read the same file or reran the same "
    "command",
}

#: Prefix of a ``rules_mode="stashed"`` reason; the rest is the rule that made it eligible.
_STASHED = "stashed:"


def explain_reason(reason: str | None) -> str:
    """Plain-language explanation for a decision reason code."""
    if not reason:
        return "no reason recorded"
    if reason in REASON_EXPLANATIONS:
        return REASON_EXPLANATIONS[reason]
    if reason.startswith(_STASHED):
        rule = reason[len(_STASHED) :].strip()
        return f"stashed, exact bytes recoverable: {explain_reason(rule)}"
    for prefix, template in DYNAMIC_REASONS.items():
        if reason.startswith(prefix):
            payload = reason[len(prefix) :].strip()
            return template.format(payload=payload or "unspecified")
    return f"recorded as {reason!r}"


def _block_preview(source_lines: list[str], start: int, end: int, width: int = 96) -> str:
    """First non-empty line of a block, trimmed to a readable width."""
    for line in source_lines[max(0, start - 1) : end]:
        text = line.strip()
        if text:
            return text if len(text) <= width else text[: width - 1] + "…"
    return ""


def _fmt_int(value: Any) -> str:
    return f"{value:,}".replace(",", " ") if isinstance(value, int) else str(value)


#: Decision kinds only the tool-call rules modes produce. They get their own group (and a
#: count) when a report holds them; block reports render exactly as before.
_EXTRA_KINDS = ("replace", "dedupe")
_EXTRA_GROUPS = (("replace", "REPLACED"), ("dedupe", "DEDUPED"))


def summarize(report: dict[str, Any]) -> list[tuple[str, str]]:
    """Header rows: what the pass was asked to do and what it cost."""
    rows: list[tuple[str, str]] = [
        ("Objective", str(report.get("objective", ""))),
        (
            "Provider",
            f"{report.get('provider_used', '?')} "
            f"(requested {report.get('provider_requested', '?')})",
        ),
        ("Semantic guarantee", str(report.get("semantic_guarantee", "?"))),
    ]
    if report.get("laya_model_resolved") or report.get("laya_model_requested"):
        laya_m = report.get("laya_model_resolved") or report.get("laya_model_requested")
        limit = report.get("laya_context_limit")
        limit_str = f" (limit {limit} tokens)" if limit else ""
        rows.append(("Laya Model", f"{laya_m}{limit_str}"))
    elif (report.get("jev_model_resolved") or report.get("jev_model_requested")) and (
        report.get("provider_used") == "jev"
    ):
        jev_m = report.get("jev_model_resolved") or report.get("jev_model_requested")
        rows.append(("Jev Model", str(jev_m)))

    if report.get("degraded"):
        rows.append(("Degraded", str(report.get("degradation_reason") or "yes, reason unrecorded")))

    threshold = report.get("threshold")
    trim = report.get("trim_threshold")
    # The rules policy has no scores, so a threshold row would describe nothing it did.
    if threshold is not None and report.get("provider_used") != "rules":
        band = f"keep >= {threshold:.2f}" if trim is None else (
            f"keep >= {threshold:.2f}, trim {trim:.2f}-{threshold:.2f}"
        )
        rows.append(("Thresholds", band))

    decisions = report.get("decisions") or []
    counts = {"keep": 0, "trim": 0, "drop": 0}
    for decision in decisions:
        kind = decision.get("decision", "keep")
        counts[kind] = counts.get(kind, 0) + 1
    rows.append(
        (
            "Blocks",
            f"{_fmt_int(report.get('blocks_total', len(decisions)))} total | "
            f"{_fmt_int(report.get('blocks_scored', 0))} scored | "
            f"{_fmt_int(report.get('blocks_protected', 0))} protected",
        )
    )
    decided = f"{counts['keep']} keep | {counts['trim']} trim | {counts['drop']} drop"
    for extra in _EXTRA_KINDS:
        if counts.get(extra):
            decided += f" | {counts[extra]} {extra}"
    rows.append(("Decisions", decided))
    rows.append(
        (
            "Chars",
            f"{_fmt_int(report.get('chars_before'))} -> {_fmt_int(report.get('chars_after'))} "
            f"({float(report.get('reduction_ratio', 0.0)):.1%} smaller)",
        )
    )
    rows.append(
        (
            "Tokens",
            f"{_fmt_int(report.get('tokens_before'))} -> {_fmt_int(report.get('tokens_after'))} "
            f"({report.get('token_count_method', '?')})",
        )
    )

    mutation = report.get("first_mutation_offset")
    if mutation is not None:
        cache = f"first mutation at offset {_fmt_int(mutation)}"
        if report.get("prefix_protected"):
            cache += ", prefix protected" + (
                " and untouched" if report.get("prefix_untouched") else " but not untouched"
            )
        if report.get("invalidated_tokens"):
            cache += f", invalidates {_fmt_int(report['invalidated_tokens'])} tokens"
        if report.get("break_even_reuses") is not None:
            cache += f", pays off after ~{report['break_even_reuses']:g} reuses"
        rows.append(("Cache", cache))

    if report.get("provider_used") == "cache":
        reused = _fmt_int(report.get("reused_decisions", 0))
        rows.append(("Scoring", f"fully reused {reused} cached decisions"))
    elif report.get("calls"):
        rows.append(
            (
                "Scoring",
                f"{_fmt_int(report['calls'])} call(s) in {_fmt_int(report.get('latency_ms', 0))} ms"
                + (
                    f", {_fmt_int(report['reused_decisions'])} reused"
                    if report.get("reused_decisions")
                    else ""
                ),
            )
        )

    rows.append(
        (
            "Verdict",
            "worth a cache epoch" if report.get("worth_it", True) else "NOT worth a cache epoch",
        )
    )
    return rows


def render(
    report: dict[str, Any],
    *,
    only: str | None = None,
    limit: int | None = None,
    source_text: str | None = None,
) -> str:
    """Render the explanation as plain text.

    ``only`` filters to one decision kind, ``limit`` caps how many blocks are listed, and
    ``source_text`` adds a preview of each block read from the original input.
    """
    lines: list[str] = []
    lines.append("lcc explain — why every block was kept, trimmed or dropped")
    lines.append("")
    for label, value in summarize(report):
        lines.append(f"{label:<19} {value}")

    source_lines = source_text.splitlines() if source_text is not None else []
    decisions = list(report.get("decisions") or [])

    groups: list[tuple[str, str]] = [("drop", "DROPPED"), ("trim", "TRIMMED"), ("keep", "KEPT")]
    present = {d.get("decision") for d in decisions}
    groups[2:2] = [(name, title) for name, title in _EXTRA_GROUPS if name in present]
    if only:
        wanted = only.strip().lower()
        if wanted not in {name for name, _ in groups} | set(_EXTRA_KINDS):
            raise ValueError(
                f"unknown decision {only!r}; expected keep, trim or drop "
                "(or replace, dedupe for a tool-calls rules report)"
            )
        groups = [*groups, *_EXTRA_GROUPS]
        groups = [(name, title) for name, title in groups if name == wanted][:1]

    total_shown = 0
    for name, title in groups:
        selected = [d for d in decisions if d.get("decision") == name]
        lines.append("")
        header = f"{title} ({len(selected)})"
        lines.append(header)
        lines.append("-" * len(header))
        if limit is not None:
            selected = selected[:limit]
        if not selected:
            lines.append("  (none)")
            continue
        for decision in selected:
            total_shown += 1
            score = decision.get("score")
            score_text = "  n/a " if score is None else f"{score:5.2f}"
            if "line_start" not in decision and "tool" in decision:
                # A tool-call decision: where it sits in the session, not a line span.
                where = f"msg {decision.get('message_index', '?')} {decision['tool']}"
                where = f"{where[:17]:<17}"
            else:
                span = f"{decision.get('line_start', '?')}-{decision.get('line_end', '?')}"
                where = f"lines {span:<11}"
            lines.append(
                f"  {decision.get('id', '?')[:22]:<22} {score_text}  "
                f"{where} {decision.get('chars', 0):>6} chars  "
                f"{decision.get('source', '?')}"
            )
            lines.append(f"      why: {explain_reason(decision.get('reason'))}")
            if decision.get("note"):
                lines.append(f"      now: {decision['note']}")
            if name == "trim" and decision.get("chars_after") is not None:
                kept = decision["chars_after"]
                lines.append(f"      kept {kept} of {decision.get('chars', 0)} chars")
            if source_lines:
                preview = _block_preview(
                    source_lines,
                    int(decision.get("line_start", 1)),
                    int(decision.get("line_end", 1)),
                )
                if preview:
                    lines.append(f"      text: {preview}")

    if limit is not None and total_shown:
        lines.append("")
        lines.append(f"(limited to {limit} per group; drop --limit for the full trail)")

    warnings = report.get("warnings") or []
    if warnings:
        lines.append("")
        lines.append(f"WARNINGS ({len(warnings)})")
        lines.append("-" * 10)
        for warning in warnings:
            lines.append(f"  - {warning}")

    return "\n".join(lines)
