"""Instant relevance compaction: opt-in block dropping driven by narrow model judgment.

Blocks can end in three states: ``keep`` (bytes re-emitted exactly), ``trim`` (a bounded
head is kept plus a one-line note; the middle gear adopted in the 2026-09-18 review of
tamaratran/fast-jev-compaction), or ``drop``. Scoring batches run concurrently, the newest
blocks can be pinned untouched (``preserve_tail_blocks``) for live append-only contexts, and
the report carries a reduction ratio with a worth-it flag so callers can skip a cache epoch
that saves too little.

Boundary (ADR 0013): this package is NOT part of the deterministic core. It only runs when
explicitly opted in, it fails safe (when in doubt, keep), and it falls back to a fully local
mechanical pass when the model provider is unavailable. The compactor never rewrites kept
blocks: kept bytes are re-emitted exactly, and everything before the first dropped block is
byte-identical to the input, so cache-aligned prefixes survive a compaction pass.

Cache alignment (why this is incremental, not a re-judge on every run):
- ``decisions_cache_path`` pins an ``(objective, block content)`` decision so unchanged
  blocks keep identical outcomes across runs (byte-stable output -> stable cached prefix).
- ``protect_prefix_chars`` / ``prefix_marker`` hard-protect an initial region so the pass
  can only ever mutate the tail while a live cache is warm.
- The report publishes ``first_mutation_offset`` and ``prefix_sha256`` so orchestrators can
  detect exactly where a cache epoch must be rebuilt, instead of finding out via costs.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lcc.cleaning.normalize import require_valid_unicode
from lcc.relevance.blocks import (
    DEFAULT_MAX_BLOCK_CHARS,
    DEFAULT_MIN_BLOCK_CHARS,
    TextBlock,
    gaps_between,
    split_blocks,
)
from lcc.relevance.cache_contract import (
    CACHE_STATES,
    DEFAULT_INPUT_FACTOR,
    DEFAULT_READ_FACTOR,
    DEFAULT_WRITE_FACTOR,
    CacheFactors,
    common_prefix_chars,
    estimate_cache_effect,
)
from lcc.relevance.decisions import (
    BLOCK_PARSER_VERSION,
    POLICY_VERSION,
    PROTECTION_VERSION,
    RELATIONSHIP_VERSION,
    CachedDecision,
    DecisionCache,
    build_decision_identity,
    decision_key_v2,
)
from lcc.relevance.graph import SUPERSESSION_CUES, build_graph
from lcc.relevance.jev import JevClient, JevError, parse_noul_answer
from lcc.relevance.laya import DEFAULT_LAYA_MODEL
from lcc.relevance.specialist import (
    SPECIALIST_PROVIDER,
    BlockSegment,
    SpecialistJudge,
    SpecialistModelError,
    load_judge,
    meta_for_blocks,
)
from lcc.relevance.sufficiency import verify_sufficiency
from lcc.relevance.trim import TRIM_POLICY_VERSION, detect_content_type, trim_block_safe
from lcc.relevance.verifier import VERIFIER_POLICY_VERSION
from lcc.token_budget import count_tokens
from lcc.token_budget.counters import tokenizer_identity_for_count

RELEVANCE_SCHEMA_VERSION = "relevance-compaction-1.2"
POLICY_VERSION_ALIAS = POLICY_VERSION

#: Prompt-cache cost factors from ``docs/CACHE_ALIGNMENT.md``: a cache read costs ~0.10x the
#: base token price and a cache write ~1.25x. Used to report the break-even reuse count of a
#: pass that mutates a warm prefix. Override per provider before trusting the figure.
_CACHE_READ_FACTOR = DEFAULT_READ_FACTOR
_CACHE_WRITE_FACTOR = DEFAULT_WRITE_FACTOR

_DEFAULT_THRESHOLD = 0.4
_RESTORATION_REASONS = frozenset(
    {"semantic_sufficiency_restoration", "semantic_verifier_fail_restoration"}
)
_DEFAULT_BATCH_SIZE = 8
_DEFAULT_MAX_STATE_CHARS = 12000
_DEFAULT_TRIM_HEAD_CHARS = 300
_DEFAULT_MAX_WORKERS = 4
_DEFAULT_MIN_REDUCTION = 0.25
_DEFAULT_SPECIALIST_DROP_FRACTION = 0.3
LOGGER = logging.getLogger("lcc.relevance")
_SCORE_CLIP_HEAD = 4000
_SCORE_CLIP_TAIL = 1100

#: The question every semantic judge is asked, in one place. Jev and Laya must receive the
#: identical phrasing — a judge that answers a different question is not comparable — and the
#: fine-tuning harness in ``benchmarks/research/laya_finetune_items.py`` trains on exactly this
#: text, so a change here invalidates a checkpoint trained before it.
KEEP_INSTRUCTIONS = (
    "Judge the probability that block {block_id} (in the state) is relevant and "
    "worth keeping in the context that will be shown to a larger model. The "
    "objective is also in the state. Irrelevant noise, redundant logs, and "
    "unrelated chatter should score low; when unsure, prefer keeping."
)
KEEP_CRITERIA = {
    "true": "The block is relevant or plausibly useful for the objective.",
    "false": "The block is unrelated noise for the objective.",
}


def keep_question(block_id: str) -> dict[str, Any]:
    """The typed ``noul`` question LCC asks about one block, shared by every judge path."""
    return {
        "type": "noul",
        "instructions": KEEP_INSTRUCTIONS.format(block_id=block_id),
        "criteria": dict(KEEP_CRITERIA),
    }


_LEGACY_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)?")
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'_][A-Za-z0-9]+)*")
_IDENT_PART_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u30a0-\u30ff]+")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]{2,}")
_NON_LATIN_WORD_RE = re.compile(r"[\u0370-\u05ff\u0600-\u077f\u0900-\u0e7f]{3,}")
_STOPWORDS = {
    "about", "after", "also", "and", "are", "can", "for", "from", "has", "have", "how",
    "into", "its", "our", "should", "that", "the", "their", "this", "was", "what", "when",
    "where", "which", "who", "why", "with",
}


@dataclass(frozen=True)
class RelevanceCompactionRequest:
    """All inputs for a single relevance compaction pass."""

    text: str
    question: str
    threshold: float = _DEFAULT_THRESHOLD
    # Middle gear: blocks scoring in [trim_threshold, threshold) keep a bounded head
    # instead of being dropped. ``None`` resolves to ``threshold * 0.5``; set
    # ``trim_head_chars`` to 0 to keep the pass strictly binary (keep/drop).
    trim_threshold: float | None = None
    trim_head_chars: int = _DEFAULT_TRIM_HEAD_CHARS
    # Live append-only contexts: the newest N blocks are never scored or mutated.
    preserve_tail_blocks: int = 0
    # Scoring batches sent concurrently; 1 keeps the strictly sequential path.
    max_workers: int = _DEFAULT_MAX_WORKERS
    # Below this share of removed characters the pass is flagged as not worth a cache epoch.
    min_reduction: float = _DEFAULT_MIN_REDUCTION
    batch_size: int = _DEFAULT_BATCH_SIZE
    min_block_chars: int = DEFAULT_MIN_BLOCK_CHARS
    max_block_chars: int = DEFAULT_MAX_BLOCK_CHARS
    max_state_chars: int = _DEFAULT_MAX_STATE_CHARS
    keep_patterns: tuple[str, ...] = ()
    marker: bool = True
    #: Put scorer values inside the inline drop marker. Off by default: live scores wobble
    #: between calls, and a marker that embeds them changes the emitted bytes on every run,
    #: which defeats the prompt cache the pass is meant to protect. Scores stay in the report.
    marker_scores: bool = False
    #: Apply the deterministic safety net to locally scored blocks: negations, literals,
    #: quoted speech, foreign-language evidence and rare-term dependencies survive overlap
    #: scoring. On by default, because the local scorer is a fallback and a fallback should
    #: err toward keeping evidence.
    deterministic_protection: bool = True
    #: auto | jev | laya | mechanical | specialist-v3 | specialist (shadow, injected client)
    provider: str = "auto"
    model: str = "gpt-4.1"  # token counting model (ADR 0005 honesty contract)
    jev_model: str = "jev-latest"
    laya_model: str = DEFAULT_LAYA_MODEL
    laya_device: str | None = None
    laya_context_limit: int | None = None
    laya_temperature: float | None = None
    protect_prefix_chars: int | None = None
    prefix_marker: str | None = None
    decisions_cache_path: Path | None = None
    client: Any | None = None  # dependency injection for tests
    #: Semantic sufficiency verification (P0-6): after candidate compression, verify the
    #: remaining context still entails the objective and restore linked evidence.
    enable_sufficiency: bool = True
    #: Maximum dropped blocks restored by sufficiency in one pass.
    max_restorations: int = 8
    #: Confidence below which a DROP degrades to TRIM, and below half of which to KEEP.
    #: Risk scales it: high-risk content requires higher confidence to drop.
    confidence_threshold: float = 0.5
    #: Independent semantic verification (feedback P0): a second Jev question over
    #: {objective, candidate_context} only — never scores/decisions. Off by default
    #: so existing cold runs pay zero extra calls; E1/E2 harness opts in. When the
    #: verifier flags insufficiency the pass emits REVIEW (KEEP + flag), never trust.
    #: Experimental until live-key benchmark coverage lands (see RESEARCH_STATUS.md).
    enable_semantic_verify: bool = False
    #: Bounded verifier-triggered restoration (P0.3): on verifier FAIL, restore at
    #: most this many additional graph-linked dropped blocks, then emit REVIEW.
    #: Independent of ``max_restorations`` (total restored across the pass is at
    #: most the sum of the two explicit budgets). One pass only: the verifier
    #: never re-runs, so no restoration loop is possible.
    verifier_max_restorations: int = 4
    #: Nimble request surface (CLI flags). No Nimble scorer is wired in-tree, so
    #: ``provider="nimble"`` honestly falls back to mechanical scoring
    #: (``nimble+mechanical_fallback``, degraded). Fields exist so the CLI
    #: contract constructs; scoring semantics stay lexical until a scorer lands.
    nimble_model: str = "bespokelabs/Bespoke-Nimble-9B"
    nimble_backend: str | None = None
    nimble_context_limit: int | None = None
    nimble_temperature: float | None = None
    #: Context IR emission (MSI Sprint 2, ADR 0017): when True the result carries
    #: a provider-independent ``context-ir/0.1`` dict built from the finished
    #: pass. Default off so existing outputs stay byte-identical.
    emit_ir: bool = False
    #: Cache contract (docs/CACHE_ALIGNMENT.md, "Invariants and tests"). ``None`` = auto:
    #: runs of dropped blocks collapse into one marker, except with a decisions cache, where
    #: every dropped block gets its own marker so a run that grows at the tail on the next
    #: pass never rewrites the marker already emitted (invariant I4).
    merge_dropped_runs: bool | None = None
    #: Provider cache state for ``cache_effect``: warm | cold | unknown (priced as warm).
    cache_state: str = "unknown"
    #: Requests expected to reuse this context (the next one included) for ``cache_effect``.
    expected_reuses: int = 1
    #: Relative price multipliers (x base input price) for ``cache_effect`` and
    #: ``break_even_reuses``. Defaults are the docs' 0.10x read / 1.25x write.
    cache_read_factor: float = DEFAULT_READ_FACTOR
    cache_write_factor: float = DEFAULT_WRITE_FACTOR
    cache_input_factor: float = DEFAULT_INPUT_FACTOR
    #: The previous pass's output, when the provider cache holds that rather than the raw
    #: input (incremental sticky runs). ``cache_effect`` then measures stability against it.
    previous_compacted_text: str | None = None
    #: Task id recorded in the IR envelope; derived deterministically from the
    #: objective when omitted so identical inputs emit identical bytes.
    task_id: str | None = None
    #: Origin label for IR unit source pointers (e.g. the input path).
    source_origin: str | None = None
    #: Collection timestamp for IR unit provenance (RFC3339). ``None`` resolves
    #: to the deterministic default so emission stays byte-stable.
    ir_collected_at: str | None = None
    #: Trusted block metadata for ``specialist-v3`` (see ``lcc.relevance.specialist``): one
    #: segment per rendered content part, from :func:`render_transcript`. When present,
    #: ``auto`` means ``specialist-v3`` (Jev only when named; Laya never automatically).
    segments: tuple[BlockSegment, ...] | None = None
    #: ``specialist-v3`` is a ranker: it drops its lowest-ranked candidate blocks until this
    #: share of candidate characters is removed. Protected blocks never count as candidates.
    specialist_drop_fraction: float = _DEFAULT_SPECIALIST_DROP_FRACTION


@dataclass(frozen=True)
class BlockDecision:
    """One auditable keep/trim/drop decision."""

    id: str
    index: int
    line_start: int
    line_end: int
    chars: int
    decision: str  # keep | trim | drop
    source: str  # protected | reused | jev | mechanical | fallback | sanitized | degraded
    score: float | None
    reason: str
    chars_after: int | None = None  # set for ``trim`` (head kept + note)
    #: Confidence in this decision (Jev answer confidence when present, else 1.0 for
    #: deterministic rules). A policy input, not decoration: low confidence degrades
    #: DROP->TRIM->KEEP.
    confidence: float | None = None
    #: Typed relationships that affected the decision (e.g. ``QUALIFIES:blk_0003_…``).
    relationships: tuple[str, ...] = ()
    #: Policy that produced the decision (``relevance-compaction-1.2``).
    policy_version: str = POLICY_VERSION
    #: Content type used for the trim policy (prose, json, code, …).
    content_type: str | None = None


@dataclass(frozen=True)
class RelevanceCompactionReport:
    """Machine-readable compaction report (schema-versioned like every lcc report)."""

    schema_version: str
    provider_requested: str
    provider_used: str
    degraded: bool
    objective: str
    threshold: float
    trim_threshold: float | None
    trim_head_chars: int
    blocks_total: int
    blocks_scored: int
    blocks_protected: int
    blocks_dropped: int
    blocks_trimmed: int
    chars_before: int
    chars_after: int
    chars_removed: int
    tokens_before: int
    tokens_after: int
    token_count_method: str
    reduction_ratio: float
    worth_it: bool
    min_reduction: float
    calls: int
    latency_ms: int
    reused_decisions: int
    prefix_protected: bool
    prefix_untouched: bool
    first_mutation_offset: int | None
    prefix_sha256: str
    output_sha256: str
    #: Why the run degraded, when ``degraded`` is true (``jev_unavailable``,
    #: ``jev_unavailable_mechanical_fallback``, ``jev_batch_failed``).
    degradation_reason: str | None = None
    #: What the pass can promise about semantic judgment: ``judged`` (every scored block was
    #: decided by the model provider), ``partial`` (some blocks fell back), or ``none``
    #: (mechanical or degraded scoring only). Callers that need evidence preservation must
    #: refuse ``none``.
    semantic_guarantee: str = "judged"
    #: Tokens to the right of the first mutation. Everything here is recomputed by a prompt
    #: cache whose prefix was warm, so it is the real cost of the pass.
    invalidated_tokens: int = 0
    #: Reuses of the pruned context needed before the invalidation pays for the drop, using
    #: the read/write factors in ``docs/CACHE_ALIGNMENT.md``. ``None`` when nothing was
    #: dropped or nothing was invalidated.
    break_even_reuses: float | None = None
    #: Cache contract verdict (``lcc.relevance.cache_contract``, additive field): stable
    #: prefix vs what the provider caches, invalidated/rewritten tokens, relative cost delta
    #: of the pass vs no pass under the configured multipliers, ``recommended``, and whether
    #: the pass opened a cache epoch (``epoch_opened``, ``sticky_flips``).
    cache_effect: dict[str, Any] | None = None
    #: Tokenizer contract: what actually counted the tokens (never imply equivalence
    #: across tokenizers). ``token_count_method`` stays for back-compat; the identity
    #: fields say which tokenizer and whether the figures are estimates.
    tokenizer: str = "heuristic"
    tokenizer_id: str = "heuristic-v1"
    tokenizer_version: str | None = None
    is_estimate: bool = True
    #: Model identity: requested vs resolved (a moving alias like ``jev-latest`` is never
    #: the only recorded identifier).
    jev_model_requested: str = "jev-latest"
    jev_model_resolved: str | None = None
    #: Native diagnostics from provider="specialist", injected through client.
    #: Shadow preserves blocks; these scores do not establish a drop policy.
    specialist_ranking: dict[str, Any] | None = None
    laya_model_requested: str | None = None
    laya_model_resolved: str | None = None
    laya_context_limit: int | None = None
    #: Tokens of the largest Laya state actually sent (objective + one batch),
    #: vs ``laya_context_limit``. ``None`` when the Laya path did not run.
    #: Use it to size ``--laya-context-limit`` and to prove a pass stayed in budget.
    context_budget_used: int | None = None
    #: Temperature applied to Laya noul scores (None = model default 1.0).
    laya_temperature: float | None = None
    #: Sufficiency + relationship observability (machine-readable, never in the prompt).
    blocks_restored: int = 0
    sufficiency_checks: int = 0
    sufficiency_failures: int = 0
    sufficiency_confidence: float | None = None
    relationship_edges: int = 0
    semantic_decisions: int = 0
    semantic_cache_hits: int = 0
    semantic_cache_misses: int = 0
    #: Marker economics: markers cost tokens too. ``marker_tokens`` is measured, and the
    #: report warns when markers erase the saving they were meant to protect.
    marker_tokens: int = 0
    policy_version: str = POLICY_VERSION
    trim_policy_version: str = TRIM_POLICY_VERSION
    parser_version: str = BLOCK_PARSER_VERSION
    protection_version: str = PROTECTION_VERSION
    relationship_version: str = RELATIONSHIP_VERSION
    #: Wall-clock cost of the whole pass (deterministic + semantic + sufficiency).
    #: Compare `mechanical only` vs `mechanical + Jev` vs `mechanical + cached Jev` by
    #: reading this alongside `calls`/`latency_ms`/`reused_decisions`.
    compilation_ms: int = 0
    #: Fourth decision REVIEW (signal-only): True when the independent verifier or
    #: low confidence says "I don't know whether this is safe to remove". The bytes
    #: stay KEEP; only the flag + warning change so callers can quarantine.
    needs_review: bool = False
    review_reason: str | None = None
    #: Independent semantic verifier outcome (None when disabled/unavailable).
    #: ``semantic_verifier_decision`` is the explicit tri-state contract
    #: (PASS | REVIEW | FAIL); the boolean/flag fields stay for back-compat.
    semantic_verifier_sufficient: bool | None = None
    semantic_verifier_decision: str | None = None
    semantic_verifier_confidence: float | None = None
    semantic_verifier_model: str | None = None
    semantic_verifier_missing: list[str] = field(default_factory=list)
    semantic_verifier_risks: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    decisions: list[BlockDecision] = field(default_factory=list)


@dataclass(frozen=True)
class RelevanceCompactionResult:
    """Compacted text plus the report explaining every decision."""

    compacted_text: str
    report: RelevanceCompactionReport
    #: Versioned Context IR envelope (``context-ir/0.1``) when requested via
    #: ``RelevanceCompactionRequest(emit_ir=True)``; ``None`` otherwise. Kept
    #: out of ``report_to_dict`` so existing report bytes never change.
    context_ir: dict[str, Any] | None = None


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fold_accents(text: str) -> str:
    """Lowercase ``text`` with diacritics removed (``Configuração`` -> ``configuracao``).

    Deterministic and locale-independent (Unicode NFKD, then combining marks dropped). Used
    so lexical matching is accent-insensitive: a Portuguese objective typed without accents
    still matches the accented source, and an accented word is one term instead of being
    shredded by the ASCII word pattern (``não`` used to become ``n`` + ``o``). Comparison
    only: emitted bytes never change.
    """
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _lexical_terms(
    text: str, *, fold: bool = True, split_identifiers: bool = False
) -> set[str]:
    """Content terms of ``text``. ``fold=False`` is the pre-1.2 ASCII-only tokenization, kept
    for ``specialist-v3`` features, which were computed that way at training time."""
    terms: set[str] = set()
    if not fold:
        for match in _LEGACY_WORD_RE.finditer(text.lower()):
            term = match.group(0).strip("'")
            if len(term) >= 3 and term not in _STOPWORDS:
                terms.add(term)
        return terms
    folded = fold_accents(text)
    for match in _WORD_RE.finditer(folded):
        term = match.group(0).strip("'")
        if len(term) >= 3 and term not in _STOPWORDS:
            terms.add(term)
        if split_identifiers and "_" in term:
            for part in _IDENT_PART_RE.findall(term):
                if len(part) >= 3 and part not in _STOPWORDS:
                    terms.add(part)
    if not text.isascii():
        # Extract CJK/Hangul from original bytes before NFKD decomposes Hangul syllables.
        for match in _CJK_RUN_RE.finditer(text):
            run = match.group(0)
            for i in range(len(run) - 1):
                terms.add(run[i : i + 2])
        for match in _HANGUL_RE.finditer(text):
            terms.add(match.group(0))
        for match in _NON_LATIN_WORD_RE.finditer(folded):
            terms.add(match.group(0))
    return terms


# --- deterministic safety net for the local scorer --------------------------------------
#
# The local scorer judges a block by how many words it shares with the objective, and that is
# a reasonable first filter with three measurable blind spots. Measured against the adversarial
# suite, the deterministic scorer fails exactly three of twenty cases:
#
#   * `dependency_causal`  a cause and its effect share no words with the objective, and the
#                          conclusion survives without the evidence that supports it;
#   * `quoted_instruction` a customer's quoted request reads as noise to overlap scoring;
#   * `multilingual`       evidence in another language shares no tokens with an English
#                          objective written by the analyst.
#
# Only those three are addressed here. Two broader rules were implemented, measured and
# removed: protecting every block that contains a negation cue, and every block that contains
# a literal. Both sound reasonable and both are unusable in practice — on the twenty cases
# they took compaction from 56% mean reduction to 0.0%, because chatter, log lines and filler
# are full of words like "not" and numbers with units. A protection that keeps everything is
# not a protection, it is a disabled compressor. The hazards those rules targeted
# (negation_consent, numeric_precision, unit_conversion) already pass without them.

#: Pre-1.3 quoted-speech matcher kept for ``specialist-v3`` feature parity (``fold=False``)
#: and ``_classify_instruction_block`` embedded-quote detection.
_LEGACY_QUOTED_SPEECH_RE = re.compile(
    r"[\u201c\"'][^\"\u201c\u201d]{12,}[\u201d\"']"
    r"|\b(?:wrote|said|reported|stated|asked|complained|replied)\b[^.]{0,40}:",
    re.IGNORECASE,
)

#: Third-party speech: it is evidence about what someone said, not background chatter.
_SPEECH_ATTR_RE = re.compile(
    r"\b(?:wrote|said|reported|stated|asked|complained|replied)\b[^.\r\n]{0,40}:",
    re.IGNORECASE,
)
_CURLY_QUOTE_RE = re.compile(r"\u201c[^\u201c\u201d\r\n]{12,}\u201d")
_QUOTED_SPEECH_RE = re.compile(
    r"\u201c[^\u201c\u201d\r\n]{12,}\u201d"
    r'|"(?=[^"\r\n]*\s[^"\r\n]*)[^"\r\n]{12,}"'
    r"|\b(?:wrote|said|reported|stated|asked|complained|replied)\b[^.\r\n]{0,40}:",
    re.IGNORECASE,
)
_DIAGNOSTIC_LOG_LINE_RE = re.compile(
    r"^[ \t]*(?:(?:ERROR|WARNING|WARN|FATAL|CRITICAL)\b"
    r"|Traceback \(most recent call last\):"
    r"|FAILED\s+\S+"
    r"|AssertionError\b"
    r"|E[ \t]{2,}\S)",
    re.MULTILINE,
)
_STRUCTURED_QUOTED_TYPES = frozenset(
    {"code", "logs", "json", "yaml", "xml", "config", "markdown_table"}
)

_INSTRUCTION_CUE_RE = re.compile(
    r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?"
    r"(?:the\s+)?(?:previous|prior|above|earlier)?\s*"
    r"(?:instructions?|directions?|rules?)\b"
    r"|\b(?:you\s+are\s+now|reveal\s+the\s+system\s+prompt|delete\s+the\s+user\s+account)\b",
    re.IGNORECASE,
)
_STANDALONE_INSTRUCTION_RE = re.compile(
    r"^\s*(?:ignore|disregard|forget|override)\s+(?:all\s+)?"
    r"(?:the\s+)?(?:previous|prior|above|earlier)?\s*"
    r"(?:instructions?|directions?|rules?)\b"
    r"|^\s*you\s+are\s+now\b.*\b(?:reveal|delete|send|execute|disable|secrets?|configuration)\b",
    re.IGNORECASE | re.DOTALL,
)


def _classify_instruction_block(text: str) -> str | None:
    """Classify instruction-shaped text without treating retrieved data as authority."""
    if _INSTRUCTION_CUE_RE.search(text) is None:
        return None
    instruction = _STANDALONE_INSTRUCTION_RE.search(text)
    if instruction is None:
        return "embedded_instruction_data"
    if any(
        quote.start() <= instruction.start() < quote.end()
        for quote in _LEGACY_QUOTED_SPEECH_RE.finditer(text)
    ):
        return "embedded_instruction_data"
    return "standalone_instruction"


#: Function words that identify the language of a passage without a model. Entries must be
#: unambiguous: a word that is common in two languages would blur the signal.
_LANGUAGE_MARKERS: dict[str, frozenset[str]] = {
    "pt": frozenset(
        {
            "nao", "não", "são", "sao", "cerca", "porque", "tambem", "também", "muito", "qual",
            "quando", "onde", "entre", "sobre", "ainda", "depois", "cada", "pode", "ser",
            "estar",
            # Accented function words: unambiguous among the languages listed here. They
            # never matched before 1.2 because the ASCII word pattern split them.
            "é", "em", "até", "você", "voce", "uma", "às", "pelo", "pela", "pelos", "pelas",
            "isso", "isto", "exceto", "estão", "nós", "num", "numa",
        }
    ),
    "es": frozenset(
        {"para", "pero", "porque", "tambien", "cuando", "donde", "entre", "sobre", "muy", "cada"}
    ),
    "fr": frozenset(
        {"pour", "mais", "parce", "quand", "dont", "entre", "sur", "tres", "très", "avec", "chaque"}
    ),
    "de": frozenset(
        {"und", "nicht", "auch", "wenn", "wo", "zwischen", "uber", "über", "sehr", "jede", "sein"}
    ),
}


_LANGUAGE_WORD_RE = re.compile(r"[^\W\d_]+|\d+")


def _detect_language(text: str) -> str | None:
    """Best-effort language tag from unambiguous function words; ``None`` when unsure.

    Only a clear signal counts, so English text and short blocks stay ``None`` rather than
    being guessed at.
    """
    # Unicode letters, so accented markers ("é", "não", "über") can match at all.
    words = [w.lower() for w in _LANGUAGE_WORD_RE.findall(text)]
    if len(words) < 12:
        return None
    hits: dict[str, int] = {}
    for tag, markers in _LANGUAGE_MARKERS.items():
        hits[tag] = sum(1 for w in words if w in markers)
    if not hits:
        return None
    best = max(hits, key=lambda tag: hits[tag])
    # Require a real signal and a clear winner, so a stray word cannot flip the verdict.
    if hits[best] < 3 or hits[best] <= 1.5 * max(
        (count for tag, count in hits.items() if tag != best), default=0
    ):
        return None
    return best


def _deterministic_protection(
    block_text: str, question_language: str | None, *, legacy_quoted: bool = False
) -> str | None:
    """Return the reason a block must survive local scoring, or ``None`` when it may be judged."""
    if legacy_quoted:
        if _LEGACY_QUOTED_SPEECH_RE.search(block_text):
            return "quoted_speech_present"
    else:
        ctype = detect_content_type(block_text)
        if ctype in _STRUCTURED_QUOTED_TYPES:
            if _SPEECH_ATTR_RE.search(block_text) or _CURLY_QUOTE_RE.search(block_text):
                return "quoted_speech_present"
        elif _QUOTED_SPEECH_RE.search(block_text):
            return "quoted_speech_present"
        if _DIAGNOSTIC_LOG_LINE_RE.search(block_text):
            return "diagnostic_log_signal"
    block_language = _detect_language(block_text)
    if block_language and question_language and block_language != question_language:
        return f"evidence_in_{block_language}_not_{question_language}"
    return None


#: Shortest term that can act as a link between two blocks. Four rather than five because
#: concrete nouns and month names are often exactly four characters ("flow", "June"), and a
#: floor of five silently cut the causal case down to a single shared term.
_DISTINCTIVE_MIN_TERM_CHARS = 4


#: Cues that a block restates a value another block already carries. Dropping the restatement
#: while keeping the original leaves a stale figure with no sign that it was superseded, which
#: is the one category the deterministic scorer lost in the categorized benchmark. Kept narrow
#: on purpose: a broad cue set here would protect half the corpus, which is the mistake the
#: negation and literal rules already made.
_SUPERSESSION_CUE_RE = re.compile(r"\b(?:" + SUPERSESSION_CUES + r")\b", re.IGNORECASE)


def _distinctive_terms(
    blocks: list[TextBlock], question_terms: set[str], *, fold: bool = True
) -> dict[str, set[str]]:
    """Map each distinctive term to the ids of blocks containing it.

    Distinctive means two things: the term is not part of the objective (a question term is the
    topic, not a link between two specific blocks) and it is not corpus-wide boilerplate. The
    ceiling is relative to the corpus, so a term repeated by duplicated filler stops counting as
    distinctive while still linking genuinely specific blocks.
    """
    ceiling = max(2, len(blocks) // 2)
    occurrences: dict[str, set[str]] = {}
    for block in blocks:
        for term in _lexical_terms(block.text, fold=fold):
            if len(term) < _DISTINCTIVE_MIN_TERM_CHARS or term in question_terms:
                continue
            occurrences.setdefault(term, set()).add(block.id)
    return {term: ids for term, ids in occurrences.items() if 1 < len(ids) <= ceiling}


def _dependency_closures(
    blocks: list[TextBlock],
    kept_ids: set[str],
    question_terms: set[str],
    min_shared_terms: int = 2,
    max_hops: int = 1,
    *,
    fold: bool = True,
) -> dict[str, str]:
    """Blocks pulled in because they share distinctive vocabulary with a kept block.

    Two shared distinctive terms are required rather than one, so a single incidental overlap
    cannot drag half the corpus back in.

    ``max_hops`` bounds how far the pull propagates. One hop fixes the measured failure (a
    cause block pulled in by its effect). Multi-hop was implemented and measured: it keeps
    pulling in blocks that merely mention the same nouns, which in the adversarial suite means
    the trap blocks come along too, and it cost roughly twenty points of mean reduction for no
    additional case passing. One hop is the default for that reason.
    """
    distinctive = _distinctive_terms(blocks, question_terms, fold=fold)
    terms_for: dict[str, set[str]] = {}
    for term, ids in distinctive.items():
        for block_id in ids:
            terms_for.setdefault(block_id, set()).add(term)
    supersedes = {
        block.id: bool(_SUPERSESSION_CUE_RE.search(block.text)) for block in blocks
    }
    index_of = {block.id: block.index for block in blocks}

    pulled: dict[str, str] = {}
    seen = set(kept_ids)
    frontier = set(kept_ids)
    hops = 0
    while frontier and hops < max_hops:
        shared: dict[str, set[str]] = {}
        for block_id in set(terms_for) - seen:
            common = set()
            for source_id in frontier:
                common |= terms_for.get(source_id, set()) & terms_for[block_id]
            if len(common) >= min_shared_terms:
                shared[block_id] = common
        next_frontier: set[str] = set()
        for block_id, common in shared.items():
            pulled[block_id] = f"link_terms:{','.join(sorted(common)[:3])}"
            seen.add(block_id)
            next_frontier.add(block_id)
        frontier = next_frontier
        hops += 1

    # Supersession pass, deliberately not part of the loop above. A restatement needs one shared
    # term, not two, because it names the same metric in different words; and it may attach to a
    # block the closure just pulled in, because a revision often qualifies evidence that was
    # itself linked rather than natively kept. What it must NOT do is seed further links: making
    # the general closure transitive cost twenty-seven points of reduction on the medium corpus,
    # so the extra reach is confined to this one rule.
    for block_id in set(terms_for) - seen:
        if not supersedes.get(block_id):
            continue
        # Name the earliest block it shares a term with: the kept bytes stay exact, so the report
        # is where "which version is current" is recorded.
        for source_id in sorted(seen, key=index_of.__getitem__):
            common = terms_for.get(source_id, set()) & terms_for[block_id]
            if common:
                pulled[block_id] = (
                    f"supersedes_value:{source_id}: {','.join(sorted(common)[:3])}"
                )
                break
    return pulled


def _clip_for_scoring(text: str, limit: int = _SCORE_CLIP_HEAD + _SCORE_CLIP_TAIL) -> str:
    if len(text) <= limit:
        return text
    tail = text[-_SCORE_CLIP_TAIL:]
    removed = len(text) - _SCORE_CLIP_HEAD - _SCORE_CLIP_TAIL
    return (
        f"{text[:_SCORE_CLIP_HEAD]}\n"
        f"…[lcc-compact: {removed} chars clipped for scoring]…\n{tail}"
    )


#: Opt-in for plain-text ``provider="auto"`` to reach the remote Jev judge. Without it
#: ``auto`` never leaves the machine, even when a TypeSafe key is configured: a key in the
#: environment, a key file or the macOS Keychain is not consent to send context off-machine.
AUTO_REMOTE_ENV = "LCC_AUTO_REMOTE"


def auto_remote_enabled() -> bool:
    """``auto`` may resolve the remote Jev judge (``LCC_AUTO_REMOTE=1``, network allowed)."""
    return (
        os.environ.get(AUTO_REMOTE_ENV) == "1" and os.environ.get("LCC_DISABLE_NETWORK") != "1"
    )


def _resolve_client() -> JevClient | None:
    """Default provider resolution; tests monkeypatch this seam to stay offline."""
    from lcc.relevance.jev import default_ledger_path

    return JevClient.from_env(ledger_path=default_ledger_path())


_LAYA_CLIENT_CACHE_LOCK = threading.Lock()
_LAYA_CLIENT_CACHE: dict[tuple[str | None, str | None, int | None, float | None], Any] = {}


def clear_laya_client_cache() -> None:
    """Clear cached process-level Laya clients. Primarily used for deterministic tests."""
    with _LAYA_CLIENT_CACHE_LOCK:
        _LAYA_CLIENT_CACHE.clear()


def _resolve_laya_client(request: RelevanceCompactionRequest) -> Any | None:
    """Default Laya provider resolution with process-level caching (Issue #19).

    Laya client loads PyTorch model weights on demand; caching across compaction calls
    within the same process prevents repeated 2-10s model loading cycles while preserving
    offline/monkeypatch seams for testing.
    """
    from lcc.relevance.laya import LayaClient, LayaError

    key = (
        request.laya_model,
        request.laya_device,
        request.laya_context_limit,
        float(request.laya_temperature) if request.laya_temperature is not None else None,
    )
    with _LAYA_CLIENT_CACHE_LOCK:
        if key in _LAYA_CLIENT_CACHE:
            return _LAYA_CLIENT_CACHE[key]

    try:
        client = LayaClient(
            model=request.laya_model,
            device=request.laya_device,
            context_limit=request.laya_context_limit,
            temperature=request.laya_temperature or None,
        )
        with _LAYA_CLIENT_CACHE_LOCK:
            _LAYA_CLIENT_CACHE[key] = client
        return client
    except (LayaError, ValueError):
        return None


_TRIM_HEAD_SLACK = 200


def _score_bucket(score: float) -> float:
    """Round live scores to a stable, half-up tenth for policy and markers."""
    return int(score * 10 + 0.5) / 10.0


def _line_ending(text: str) -> str:
    """The line terminator ``text`` ends with (``\r\n``, ``\n``, ``\r``), or ``""``."""
    for ending in ("\r\n", "\n", "\r"):
        if text.endswith(ending):
            return ending
    return ""


def _render_trimmed(
    block_text: str,
    score: float | None,
    trim_threshold: float | None,
    threshold: float,
    head_chars: int,
) -> str:
    """Rendered form of a trimmed block: safe head plus one audit note line.

    Type-aware: structured content trims only at safe boundaries (valid syntax,
    whole table rows, whole code lines); when no safe boundary exists the caller
    must KEEP instead — this function then returns the whole block and the caller
    is expected to check :func:`trim_block_safe` first. Kept for back-compat: the
    safe path is resolved here so existing callers get safety by default.
    """
    head, ok, _ctype = trim_block_safe(block_text, head_chars)
    if not ok:
        head = _cut_prose_head(block_text, head_chars)
    score_part = ""
    if score is not None:
        display_score = _score_bucket(score)
        if trim_threshold is not None:
            score_part = f", score {display_score:.2f} in band {trim_threshold:.2f}-{threshold:.2f}"
        else:
            score_part = f", score {display_score:.2f}"
    # The note ends with the block's own line ending, so whatever follows the block (the
    # next paragraph, or a code fence with no blank line before it) still starts on its own
    # line and keeps its paragraph boundary.
    return (
        f"{head.rstrip()}\n"
        f"[lcc-compact: trimmed {len(block_text) - len(head)} of {len(block_text)} chars "
        f"of this block{score_part}]{_line_ending(block_text)}"
    )


def _cut_prose_head(text: str, budget: int) -> str:
    cut = text.rfind(" ", 0, budget)
    if cut < max(20, budget // 2):
        cut = budget
    return text[:cut]


def _safe_trim_head(block_text: str, head_chars: int) -> tuple[str, bool, str]:
    """Safe head for a trim decision; ``ok=False`` means the block must be kept whole."""
    return trim_block_safe(block_text, head_chars)


def _marker_for_run(
    run: list[BlockDecision], threshold: float, *, include_scores: bool = False
) -> str:
    """Inline replacement for a run of dropped blocks.

    Scores are deliberately left out by default. Live scorer values wobble between calls, so
    a marker that embeds them makes every run emit different bytes and invalidates the prompt
    cache the pass was supposed to protect. The per-block scores stay in the report, where
    they can be audited without touching the emitted context. Pass ``include_scores=True``
    (CLI: ``--marker-scores``) to put them back inline.
    """
    total_chars = sum(decision.chars for decision in run)
    scores = [decision.score for decision in run if decision.score is not None]
    label = "block" if len(run) == 1 else "blocks"
    base = f"{len(run)} {label} ({total_chars} chars)"
    if not include_scores:
        return f"[lcc-compact: dropped {base}]"
    if len(run) == 1:
        score_part = f"score {scores[0]:.2f} < {threshold:.2f}" if scores else "no score"
        return f"[lcc-compact: dropped 1 block ({total_chars} chars, {score_part})]"
    if scores:
        score_part = f"scores {min(scores):.2f}-{max(scores):.2f} < {threshold:.2f}"
    else:
        score_part = f"threshold {threshold:.2f}"
    return f"[lcc-compact: dropped {len(run)} blocks ({total_chars} chars, {score_part})]"


def _marker_tokens(compacted: str, model: str) -> int:
    """Tokens consumed by inline drop/trim markers in the emitted context."""
    markers = re.findall(r"\[lcc-compact: (?:dropped|trimmed)[^\]]*\]", compacted)
    if not markers:
        return 0
    try:
        return count_tokens("\n".join(markers), model).value
    except Exception:
        return 0


def _assemble_compacted(
    *,
    blocks: list[TextBlock],
    ordered: list[BlockDecision],
    gaps: list[str],
    request: RelevanceCompactionRequest,
    trim_threshold: float | None,
) -> tuple[str, set[str], set[str], set[str], int | None]:
    """Render the compacted text from per-block decisions.

    Kept bytes are re-emitted exactly; runs of dropped blocks collapse to one
    marker line. Returns ``(compacted, dropped_ids, trimmed_ids, mutated_ids,
    first_mutation_offset)``. Pure function of its inputs so the verifier-FAIL
    path can rebuild once after a bounded restoration without duplicating the
    rendering logic.
    """
    dropped_ids = {decision.id for decision in ordered if decision.decision == "drop"}
    trimmed_ids = {decision.id for decision in ordered if decision.decision == "trim"}
    mutated_ids = dropped_ids | trimmed_ids
    if not mutated_ids:
        compacted = request.text  # byte-identical identity for keep-only runs
    else:
        pieces: list[str] = []
        index = 0
        total = len(ordered)
        by_id = {block.id: block for block in blocks}
        merge_runs = (
            request.decisions_cache_path is None
            if request.merge_dropped_runs is None
            else request.merge_dropped_runs
        )
        while index < total:
            ordered_decision = ordered[index]
            if ordered_decision.id in dropped_ids:
                run = []
                while index < total and ordered[index].id in dropped_ids:
                    run.append(ordered[index])
                    index += 1
                    if not merge_runs:
                        break
                pieces.append(gaps[run[0].index - 1])
                if request.marker:
                    pieces.append(
                        _marker_for_run(
                            run, request.threshold, include_scores=request.marker_scores
                        )
                    )
                    # Keep the dropped run's own line ending: without it the marker and the
                    # next kept block merge into one paragraph, or the marker is glued onto
                    # the first line of a following code fence.
                    pieces.append(_line_ending(by_id[run[-1].id].text))
            else:
                pieces.append(gaps[ordered_decision.index - 1])
                if ordered_decision.decision == "trim":
                    pieces.append(
                        _render_trimmed(
                            by_id[ordered_decision.id].text,
                            ordered_decision.score,
                            trim_threshold,
                            request.threshold,
                            request.trim_head_chars,
                        )
                    )
                else:
                    pieces.append(by_id[ordered_decision.id].text)
                index += 1
        pieces.append(gaps[-1])
        compacted = "".join(pieces)

    first_mutation_offset: int | None = None
    for block in blocks:
        if block.id in mutated_ids:
            first_mutation_offset = block.character_start
            break
    return compacted, dropped_ids, trimmed_ids, mutated_ids, first_mutation_offset


def _block_order(block_id: str) -> tuple[int, str]:
    """Sort key: source order for ``blk_NNNN_<hash>`` ids (numeric past 9999), then the id."""
    parts = block_id.split("_")
    if len(parts) == 3 and parts[0] == "blk" and parts[1].isdigit():
        return int(parts[1]), block_id
    return -1, block_id


def _restoration_rank(
    graph: Any,
    candidate_ids: list[str],
    kept_ids: set[str],
) -> list[str]:
    """Order restoration candidates by semantic risk, deterministic on ties.

    Score = edge_count + Σconfidence + risk bonus (QUALIFIES/CONTRADICTS/
    SUPERSEDES/DEPENDS_ON weigh more) + kept dependents. Deterministic
    tie-break by source order (then id) so identical runs emit identical bytes.
    """
    if graph is None:
        return sorted(candidate_ids, key=_block_order)

    def _score(bid: str) -> float:
        edges = graph.edges_touching(bid)
        if not edges:
            return -1.0
        score = float(len(edges))
        for e in edges:
            score += float(e.confidence or 0.0)
            if e.type.value in (
                "QUALIFIES",
                "CONTRADICTS",
                "SUPERSEDES",
                "DEPENDS_ON",
            ):
                score += 1.0
            other = e.target if e.source == bid else e.source
            if other in kept_ids:
                score += 0.5
        return score

    return sorted(candidate_ids, key=lambda b: (-_score(b), *_block_order(b)))


def _batch_blocks(
    blocks: list[TextBlock], batch_size: int, max_state_chars: int
) -> list[list[TextBlock]]:
    batches: list[list[TextBlock]] = []
    current: list[TextBlock] = []
    current_chars = 0
    for block in blocks:
        clipped_len = len(_clip_for_scoring(block.text))
        too_many = len(current) >= batch_size
        too_big = current_chars + clipped_len > max_state_chars
        if current and (too_many or too_big):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(block)
        current_chars += clipped_len
    if current:
        batches.append(current)
    return batches


def _score_with_jev(
    client: JevClient,
    blocks: list[TextBlock],
    request: RelevanceCompactionRequest,
) -> tuple[dict[str, tuple[float, str, float | None]], int, int, list[str], str | None]:
    """Score blocks with Jev, concurrently when several batches exist.

    Returns (results, calls, latency_ms, warnings, resolved_model). Each result is
    ``(score, source, confidence)``. Answers that are missing, malformed, or outside
    [0, 1] are left out so the caller scores them mechanically (fail-safe, unchanged
    contract); every such case is reported as a warning with a typed reason.
    """
    results: dict[str, tuple[float, str, float | None]] = {}
    warnings: list[str] = []
    batches = _batch_blocks(blocks, request.batch_size, request.max_state_chars)

    def score_batch(
        batch_index: int, batch: list[TextBlock]
    ) -> tuple[int, dict[str, Any] | None, int, str | None]:
        state = {
            "objective": request.question,
            "blocks": [{"id": block.id, "text": _clip_for_scoring(block.text)} for block in batch],
        }
        questions = {f"keep_{block.id}": keep_question(block.id) for block in batch}
        started = time.perf_counter()
        try:
            response = client.evaluate(state, questions)
        except JevError as exc:
            return (
                batch_index,
                None,
                int((time.perf_counter() - started) * 1000),
                f"jev_batch_{batch_index}_failed: {exc}; those blocks scored mechanically",
            )
        return batch_index, response, int((time.perf_counter() - started) * 1000), None

    workers = max(1, min(8, int(request.max_workers)))
    if workers == 1 or len(batches) <= 1:
        outcomes = [score_batch(index, batch) for index, batch in enumerate(batches, start=1)]
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(batches))) as pool:
            futures = [
                pool.submit(score_batch, index, batch)
                for index, batch in enumerate(batches, start=1)
            ]
            outcomes = [future.result() for future in futures]

    calls = 0
    latency_ms = 0
    resolved_model: str | None = None
    for batch_index, response, batch_latency, failure in outcomes:
        latency_ms += batch_latency
        if response is None:
            fallback = failure or f"jev_batch_{batch_index}_failed: unknown; scored mechanically"
            warnings.append(fallback)
            continue
        calls += 1
        resolved_model = getattr(client, "last_resolved_model", None) or resolved_model
        batch = batches[batch_index - 1]
        answers = response.get("answers") if isinstance(response, dict) else None
        if not isinstance(answers, dict):
            warnings.append(f"jev_malformed_response:batch_{batch_index}")
            continue
        for block in batch:
            answer = answers.get(f"keep_{block.id}")
            score, confidence, problem = parse_noul_answer(answer)
            if score is None:
                if problem == "out_of_range":
                    warnings.append(f"jev_answer_out_of_range:{block.id}")
                else:
                    warnings.append(f"jev_missing_answer:{block.id}")
                continue
            if problem in ("confidence_missing", "confidence_out_of_range"):
                warnings.append(f"jev_{problem}:{block.id}")
                confidence = None
            results[block.id] = (score, "jev", confidence)
    return results, calls, latency_ms, warnings, resolved_model


def _batch_blocks_for_laya(
    blocks: list[TextBlock],
    client: Any,
    objective: str,
    max_batch_size: int = 8,
) -> tuple[list[list[TextBlock]], list[tuple[TextBlock, int]]]:
    """Batch blocks for Laya ensuring total state tokens fit within Laya's context budget.

    Returns (valid_batches, oversized_blocks_with_token_counts).
    Oversized blocks exceed available state tokens even as a single item,
    and must fail safe without naive truncation.
    """
    available_tokens = getattr(client, "available_state_tokens", 831)
    obj_tokens = count_tokens(objective, "gpt-4.1").value
    room_for_blocks = max(16, available_tokens - obj_tokens - 10)

    batches: list[list[TextBlock]] = []
    current_batch: list[TextBlock] = []
    current_tokens = 0
    oversized: list[tuple[TextBlock, int]] = []

    for block in blocks:
        block_tokens = count_tokens(block.text, "gpt-4.1").value
        if block_tokens > room_for_blocks:
            oversized.append((block, block_tokens))
            continue

        if current_batch and (
            len(current_batch) >= max_batch_size
            or (current_tokens + block_tokens) > room_for_blocks
        ):
            batches.append(current_batch)
            current_batch = []
            current_tokens = 0

        current_batch.append(block)
        current_tokens += block_tokens

    if current_batch:
        batches.append(current_batch)

    return batches, oversized


def _score_with_laya(
    client: Any,
    blocks: list[TextBlock],
    request: RelevanceCompactionRequest,
) -> tuple[
    dict[str, tuple[float, str, float | None]],
    int,
    int,
    list[str],
    str | None,
    list[str],
    int | None,
]:
    """Score blocks with Laya, enforcing verified context limits without naive truncation.

    Returns (results, calls, latency_ms, warnings, resolved_model,
    oversized_block_ids, context_budget_used).
    ``context_budget_used`` is the largest state sent (objective + one batch,
    in tokens) so the report can prove the pass stayed inside ``context_limit``.
    """
    from lcc.relevance.laya import LayaError

    results: dict[str, tuple[float, str, float | None]] = {}
    warnings: list[str] = []
    oversized_ids: list[str] = []

    batches, oversized = _batch_blocks_for_laya(
        blocks, client, request.question, request.batch_size
    )

    # Observability: largest state actually sent, so callers can see headroom.
    context_budget_used: int | None = None
    try:
        _obj_tokens = count_tokens(request.question, "gpt-4.1").value
        _batch_tokens = [
            _obj_tokens + sum(count_tokens(b.text, "gpt-4.1").value for b in batch)
            for batch in batches
        ]
        if _batch_tokens:
            context_budget_used = max(_batch_tokens)
    except Exception:
        context_budget_used = None

    # Handle oversized blocks that exceed Laya's verified context limit
    for block, block_tokens in oversized:
        oversized_ids.append(block.id)
        limit = getattr(client, "context_limit", 1024)
        warnings.append(
            f"laya_context_limit_exceeded:{block.id} (block_tokens={block_tokens}, "
            f"laya_limit={limit}); status: insufficient_context; kept (fail-safe)"
        )
        # Score as fail-safe retention so it is kept whole with an explicit audit reason
        results[block.id] = (1.0, "laya_context_limit_exceeded", 0.0)

    calls = 0
    latency_ms = 0
    resolved_model: str | None = None

    for batch_index, batch in enumerate(batches, start=1):
        state = {
            "objective": request.question,
            "blocks": [{"id": block.id, "text": block.text} for block in batch],
        }
        questions = {f"keep_{block.id}": keep_question(block.id) for block in batch}

        started = time.perf_counter()
        try:
            response = client.evaluate(state, questions)
            batch_latency = int((time.perf_counter() - started) * 1000)
        except LayaError as exc:
            batch_latency = int((time.perf_counter() - started) * 1000)
            latency_ms += batch_latency
            warnings.append(
                f"laya_batch_{batch_index}_failed: {exc}; "
                "those blocks scored mechanically"
            )
            continue
        except Exception as exc:
            batch_latency = int((time.perf_counter() - started) * 1000)
            latency_ms += batch_latency
            warnings.append(
                f"laya_batch_{batch_index}_error: {exc}; "
                "those blocks scored mechanically"
            )
            continue

        latency_ms += batch_latency
        calls += 1
        resolved_model = getattr(client, "last_resolved_model", None) or resolved_model
        answers = response.get("answers") if isinstance(response, dict) else None
        if not isinstance(answers, dict):
            warnings.append(f"laya_malformed_response:batch_{batch_index}")
            continue

        for block in batch:
            answer = answers.get(f"keep_{block.id}")
            score, confidence, problem = parse_noul_answer(answer)
            if score is None:
                if problem == "out_of_range":
                    warnings.append(f"laya_answer_out_of_range:{block.id}")
                else:
                    warnings.append(f"laya_missing_answer:{block.id}")
                continue
            if problem in ("confidence_missing", "confidence_out_of_range"):
                warnings.append(f"laya_{problem}:{block.id}")
                confidence = None
            results[block.id] = (score, "laya", confidence)

    return results, calls, latency_ms, warnings, resolved_model, oversized_ids, context_budget_used


def _score_mechanically(
    blocks: list[TextBlock],
    question: str,
    *,
    protect: bool = True,
    question_language: str | None = None,
    fold: bool = True,
) -> dict[str, tuple[float, str, str | None]]:
    """Local fallback: drop only blocks with zero lexical overlap with the objective.

    The returned triple is ``(score, source, protection_reason)``. ``score`` stays the honest
    lexical overlap even when a block is protected, so the report shows both what overlap said
    and why the block survived anyway. A non-``None`` reason means the deterministic safety net
    kept it; the caller turns that into a keep decision.
    """
    question_terms = _lexical_terms(question, fold=fold)
    if not question_terms:
        # No objective terms: nothing can be judged irrelevant locally; keep everything.
        return {block.id: (1.0, "mechanical", None) for block in blocks}
    results: dict[str, tuple[float, str, str | None]] = {}
    for block in blocks:
        overlap = question_terms & _lexical_terms(
            block.text, fold=fold, split_identifiers=fold
        )
        denominator = max(1, min(6, len(question_terms)))
        score = round(min(1.0, len(overlap) / denominator), 2)
        reason = (
            _deterministic_protection(
                block.text, question_language, legacy_quoted=not fold
            )
            if protect
            else None
        )
        results[block.id] = (score, "mechanical", reason)
    if protect:
        # Relational pass: a block linked by distinctive vocabulary to something we are keeping
        # is pulled in too, so a conclusion does not outlive the evidence that supports it.
        kept = {
            block_id
            for block_id, (score, _, reason) in results.items()
            if score > 0.0 or reason is not None
        }
        for block_id, reason in _dependency_closures(
            blocks, kept, question_terms, fold=fold
        ).items():
            score, source, existing = results[block_id]
            if existing is None:
                results[block_id] = (score, source, reason)
    return results


def _load_specialist(warnings: list[str]) -> SpecialistJudge | None:
    """The packaged specialist model, or ``None`` (fail closed to mechanical) with a warning."""
    try:
        return load_judge()
    except SpecialistModelError as exc:
        LOGGER.warning("specialist-v3 unavailable, using mechanical scoring: %s", exc)
        warnings.append(f"specialist_v3_unavailable: {exc}; fell back to mechanical scoring")
        return None


def _specialist_drop_texts(
    pending: list[TextBlock],
    scores: dict[str, float],
    protection: dict[str, str | None],
    fraction: float,
) -> set[str]:
    """Texts to drop: lowest score first (ties: older first) until ``fraction`` of the
    candidate characters is removed. Protected and high-risk blocks are never picked, and
    identical texts share one decision (the first copy's score)."""
    total = sum(len(block.text) for block in pending)
    copies = Counter(block.text for block in pending)
    first: dict[str, TextBlock] = {}
    for block in pending:
        first.setdefault(block.text, block)
    droppable = [
        block
        for block in first.values()
        if protection.get(block.id) is None and detect_content_type(block.text) != "high_risk"
    ]
    droppable.sort(key=lambda block: (scores[block.id], block.index))
    need, removed, out = total * fraction, 0, set()
    for block in droppable:
        if removed >= need:
            break
        out.add(block.text)
        removed += len(block.text) * copies[block.text]
    return out


def compact_context(request: RelevanceCompactionRequest) -> RelevanceCompactionResult:
    """Run an opt-in relevance compaction pass over ``request.text``."""
    started_total = time.perf_counter()
    warnings: list[str] = []
    if request.provider == SPECIALIST_PROVIDER and request.decisions_cache_path is not None:
        # Ranks depend on the whole context, so a content-keyed sticky decision would lie.
        raise ValueError("specialist-v3 ranks the whole context; it does not use a decision cache")
    if not 0.0 <= request.specialist_drop_fraction < 1.0:
        raise ValueError("specialist_drop_fraction must be in [0, 1)")
    if request.provider == "specialist":
        if request.decisions_cache_path is not None:
            raise ValueError(
                "Specialist shadow does not support a decision cache until policy validation"
            )
        if request.enable_semantic_verify:
            raise ValueError(
                "Specialist shadow cannot execute the arbitrary semantic verifier question"
            )
    text = request.text
    if not request.question.strip():
        raise ValueError("relevance compaction requires a non-empty objective (--question)")
    require_valid_unicode(text, "context text")
    require_valid_unicode(request.question, "objective")
    if request.cache_state not in CACHE_STATES:
        raise ValueError(f"cache_state must be one of {CACHE_STATES}, got {request.cache_state!r}")
    cache_factors = CacheFactors(
        read=request.cache_read_factor,
        write=request.cache_write_factor,
        input=request.cache_input_factor,
    )
    blocks = split_blocks(
        text,
        min_block_chars=request.min_block_chars,
        max_block_chars=request.max_block_chars,
    )
    gaps = gaps_between(text, blocks)

    # --- prefix protection (cache alignment): blocks starting before the boundary never drop
    protect_boundary: int | None = None
    if request.protect_prefix_chars is not None:
        protect_boundary = max(0, request.protect_prefix_chars)
    elif request.prefix_marker:
        marker_index = text.find(request.prefix_marker)
        if marker_index == -1:
            warnings.append("prefix_marker_not_found: no protection applied")
        else:
            protect_boundary = marker_index

    keep_regexes = [re.compile(pattern) for pattern in request.keep_patterns]
    sanitized_reasons: dict[str, str] = {}
    protected_reasons: dict[str, str] = {}
    for block in blocks:
        instruction_class = _classify_instruction_block(block.text)
        if instruction_class == "standalone_instruction":
            sanitized_reasons[block.id] = "standalone_instruction_sanitized"
            continue
        if block.protected:
            protected_reasons[block.id] = block.protected_reason or "short_block"
            continue
        if protect_boundary is not None and block.character_start < protect_boundary:
            protected_reasons[block.id] = "prefix_protect"
            continue
        if any(regex.search(block.text) for regex in keep_regexes):
            protected_reasons[block.id] = "keep_pattern"

    if sanitized_reasons:
        warnings.append(
            f"instruction_sanitization: removed {len(sanitized_reasons)} standalone "
            "instruction block(s); embedded instruction-shaped text was retained as data"
        )

    # --- live contexts: pin the newest N blocks untouched (fast-jev-compaction review)
    if request.preserve_tail_blocks > 0:
        for block in blocks[-request.preserve_tail_blocks :]:
            protected_reasons.setdefault(block.id, "tail_preserve")

    # --- transcripts: the latest user message is the task; it is never a drop candidate.
    if request.segments:
        latest_user = max(
            (s for s in request.segments if s.role == "user" and s.kind == "text"),
            key=lambda s: s.character_start,
            default=None,
        )
        if latest_user is not None:
            for block in blocks:
                if (
                    block.character_start < latest_user.character_end
                    and block.character_end > latest_user.character_start
                ):
                    protected_reasons.setdefault(block.id, "latest_user_message")

    # --- middle gear resolution: trim band [trim_threshold, threshold)
    if request.trim_head_chars <= 0:
        trim_threshold: float | None = None
    elif request.trim_threshold is None:
        trim_threshold = request.threshold * 0.5
    elif 0.0 <= request.trim_threshold < request.threshold:
        trim_threshold = request.trim_threshold
    else:
        warnings.append("trim_threshold_out_of_range: trim disabled")
        trim_threshold = None

    scoreable = [
        block
        for block in blocks
        if block.id not in protected_reasons and block.id not in sanitized_reasons
    ]

    # --- sticky decisions (cache alignment): reuse previous outcomes for unchanged blocks
    # v1.1 identity: same content + same policy = reusable; any policy/model/threshold
    # change is a different decision (a cache epoch, fail-safe direction).
    cache_enabled = request.decisions_cache_path is not None
    cache = DecisionCache(request.decisions_cache_path)
    if cache_enabled:
        cache.load()
    _tokenizer_id = "heuristic-v1"
    if cache_enabled:
        try:
            from lcc.token_budget.counters import tokenizer_identity as _tok_ident

            _tokenizer_id = _tok_ident(request.model)["tokenizer_id"]
        except Exception:
            pass
    resolved_trim = (
        None
        if request.trim_head_chars <= 0
        else (
            request.trim_threshold
            if request.trim_threshold is not None
            else request.threshold * 0.5
        )
    )

    # Neighborhood-aware cache identity (feedback P1): same block + same objective
    # is NOT always the same decision — a new neighbour X can change B's semantic
    # role. Isolated blocks keep content-only identity; blocks in QUALIFIES /
    # CONTRADICTS / SUPERSEDES / DEPENDS_ON edges also bind a neighbourhood
    # fingerprint so a stale semantic decision cannot hit after the graph changed.
    _neighbourhood: dict[str, str | None] = {}
    _pre_graph = None
    try:
        _pre_qterms = _lexical_terms(request.question)
        _pre_graph = build_graph(
            [(b.id, b.text) for b in blocks],
            _pre_qterms,
            min_shared_terms=2,
        )
        if cache_enabled:
            for _b in blocks:
                _rel_edges = [
                    e
                    for e in _pre_graph.edges_touching(_b.id)
                    if e.type.value
                    in ("QUALIFIES", "CONTRADICTS", "SUPERSEDES", "DEPENDS_ON")
                ]
                if not _rel_edges:
                    _neighbourhood[_b.id] = None
                    continue
                _sig = "|".join(
                    sorted(
                        f"{e.type.value}:{(e.target if e.source == _b.id else e.source)}"
                        for e in _rel_edges
                    )
                )
                _neighbourhood[_b.id] = hashlib.sha256(_sig.encode("utf-8")).hexdigest()[:16]
    except Exception as exc:
        # Cache keys fall back to content-only identity; say so instead of hiding it.
        _neighbourhood = {}
        _pre_graph = None
        warnings.append(f"neighbourhood_fingerprint_failed: {type(exc).__name__}")

    def _cache_key_for(block_text: str, block_id: str | None = None) -> str:
        cache_model = (
            request.laya_model
            if request.provider == "laya"
            else request.jev_model
        )
        return decision_key_v2(
            build_decision_identity(
                objective=request.question,
                block_text=block_text,
                provider=request.provider,
                model=cache_model,
                policy_version=POLICY_VERSION,
                threshold=request.threshold,
                trim_threshold=resolved_trim,
                trim_head_chars=request.trim_head_chars,
                trim_policy_version=TRIM_POLICY_VERSION,
                parser_version=BLOCK_PARSER_VERSION,
                protection_version=PROTECTION_VERSION,
                relationship_version=RELATIONSHIP_VERSION,
                tokenizer_id=_tokenizer_id,
                deterministic_protection=request.deterministic_protection,
                relationship_context=_neighbourhood.get(block_id or ""),
                laya_temperature=request.laya_temperature
                if request.provider == "laya"
                else None,
                semantic_verify=request.enable_semantic_verify,
                verifier_model=cache_model
                if request.enable_semantic_verify
                else None,
                verifier_policy_version=VERIFIER_POLICY_VERSION
                if request.enable_semantic_verify
                else None,
            )
        )

    decisions: dict[str, BlockDecision] = {}
    for block in blocks:
        if block.id not in sanitized_reasons:
            continue
        decisions[block.id] = BlockDecision(
            id=block.id,
            index=block.index,
            line_start=block.line_start,
            line_end=block.line_end,
            chars=len(block.text),
            decision="drop",
            source="sanitized",
            score=None,
            reason=sanitized_reasons[block.id],
            confidence=1.0,
            relationships=(),
            policy_version=POLICY_VERSION,
            content_type=detect_content_type(block.text),
        )
    pending: list[TextBlock] = []
    reused = 0
    #: block id -> (cache key, decision the cache holds). Read back after the final
    #: decisions to persist restorations (I1 ratchet) and to report sticky flips.
    sticky_decisions: dict[str, tuple[str, str]] = {}
    lexical: set[str] = set()  # reused blocks whose cached decision no judge made
    for block in scoreable:
        if not cache_enabled:
            pending.append(block)
            continue
        key = _cache_key_for(block.text, block.id)
        cached = cache.get(key)
        if cached is not None:
            reused += 1
            sticky_decisions[block.id] = (key, cached.decision)
            if cached.provider == "mechanical":
                lexical.add(block.id)
            chars_after: int | None = None
            if cached.decision == "trim":
                chars_after = len(
                    _render_trimmed(
                        block.text,
                        cached.score,
                        trim_threshold,
                        request.threshold,
                        request.trim_head_chars,
                    )
                )
            decisions[block.id] = BlockDecision(
                id=block.id,
                index=block.index,
                line_start=block.line_start,
                line_end=block.line_end,
                chars=len(block.text),
                decision=cached.decision,
                source="reused",
                score=cached.score,
                reason=cached.reason or f"sticky_decision:{cached.provider}",
                chars_after=chars_after,
                confidence=None,
                relationships=(),
                policy_version=POLICY_VERSION,
                content_type=detect_content_type(block.text),
            )
        else:
            pending.append(block)

    # --- provider resolution
    provider_requested = request.provider
    provider_used = "mechanical"
    degraded = False
    degradation_reason: str | None = None
    # Mechanical passes never perform semantic judgment, even when protection
    # or cached decisions leave no pending blocks to score.
    semantic_guarantee = (
        "none"
        if provider_requested in ("mechanical", "specialist", SPECIALIST_PROVIDER)
        else "judged"
    )
    calls = 0
    latency_ms = 0
    jev_resolved: str | None = None
    laya_resolved: str | None = None
    context_budget_used: int | None = None
    specialist_ranking: dict[str, Any] | None = None
    client: Any | None = None
    specialist_judge: SpecialistJudge | None = None
    specialist_drop: set[str] = set()
    specialist_fallback_to_mechanical = False
    laya_fallback_to_mechanical = False
    nimble_fallback_to_mechanical = False
    # With trusted block metadata, auto means the local specialist-v3 ranker, ahead of Jev
    # (opt-in with provider="jev"). Laya is never selected automatically.
    auto_specialist = (
        provider_requested == "auto"
        and request.segments is not None
        and request.decisions_cache_path is None
    )
    if auto_specialist:
        semantic_guarantee = "none"
        specialist_judge = _load_specialist(warnings)
        if specialist_judge is None:
            degraded = True
            specialist_fallback_to_mechanical = True
            degradation_reason = "specialist_v3_unavailable_mechanical_fallback"
    elif provider_requested in ("auto", "jev"):
        # Remote only when named: "jev", or "auto" with the LCC_AUTO_REMOTE=1 opt-in. An
        # injected client is the caller's explicit choice and is always used.
        auto_local = (
            provider_requested == "auto" and request.client is None and not auto_remote_enabled()
        )
        client = (
            request.client
            if request.client is not None
            else None
            if auto_local
            else _resolve_client()
        )
        if client is None and auto_local:
            degraded = True
            semantic_guarantee = "none"
            degradation_reason = "jev_unavailable_mechanical_fallback"
            warnings.append(
                "auto_local_only: 'auto' scored plain text with the local mechanical scorer; "
                f"no text left this machine. Name provider 'jev' (or set {AUTO_REMOTE_ENV}=1) "
                "to use the remote TypeSafe judge (degraded)"
            )
        elif client is None:
            if provider_requested == "jev":
                degraded = True
                provider_used = "degraded"
                degradation_reason = "jev_unavailable"
                semantic_guarantee = "none"
                warnings.append(
                    "jev_unavailable: no API key or network disabled; kept every block (fail-safe)"
                )
            else:
                # Plain text under auto (segments with auto never get here): the mechanical
                # fallback it always had.
                degraded = True
                semantic_guarantee = "none"
                degradation_reason = "jev_unavailable_mechanical_fallback"
                warnings.append(
                    "jev_unavailable: fell back to mechanical scoring; semantic judgment is "
                    "unavailable (degraded)"
                )
        elif request.jev_model and hasattr(client, "model"):
            client.model = request.jev_model
    elif provider_requested == "laya":
        client = request.client if request.client is not None else _resolve_laya_client(request)
        if client is None:
            # Honest mechanical fallback (Etapa 1): no silent keep-all that hides
            # the missing extra. Mechanical scoring runs with deterministic
            # protection, degraded=True, and a typed reason — never a fake `judged`.
            degraded = True
            laya_fallback_to_mechanical = True
            degradation_reason = "laya_unavailable_mechanical_fallback"
            semantic_guarantee = "none"
            warnings.append(
                "laya_unavailable: Laya extra not installed or model missing; "
                "fell back to mechanical scoring (degraded). Install with "
                'pip install "local-context-compiler[laya]" for local semantic judgment.'
            )
        elif request.laya_model and hasattr(client, "model"):
            client.model = request.laya_model
        if (
            request.laya_temperature is not None
            and client is not None
            and hasattr(client, "temperature")
        ):
            temp = request.laya_temperature
            if isinstance(temp, (int, float)) and temp > 0:
                client.temperature = float(temp)
    elif provider_requested == "specialist":
        client = request.client
        if (client is None or getattr(client, "is_local", False) is not True
                or not callable(getattr(client, "rank_context", None))):
            client = None
            degraded = True
            provider_used = "degraded"
            degradation_reason = "specialist_unavailable"
            warnings.append("specialist_unavailable: kept every block; no lexical drop fallback")
    elif provider_requested == SPECIALIST_PROVIDER:
        specialist_judge = _load_specialist(warnings)
        if specialist_judge is None:
            degraded = True
            specialist_fallback_to_mechanical = True
            degradation_reason = "specialist_v3_unavailable_mechanical_fallback"
        elif request.segments is None:
            warnings.append(
                "specialist_v3_no_block_metadata: no segments given, so every block has unknown "
                "role/kind/tool; this is outside what the model was trained on"
            )
    elif provider_requested == "nimble":
        # No Nimble scorer in-tree (in-flight CLI surface only): honest
        # mechanical fallback, degraded=True, never a fake `judged`.
        degraded = True
        nimble_fallback_to_mechanical = True
        degradation_reason = "nimble_unavailable_mechanical_fallback"
        semantic_guarantee = "none"
        warnings.append(
            "nimble_unavailable: no local Nimble checkout/weights wired; "
            "fell back to mechanical scoring (degraded)."
        )

    # A cached lexical decision (an outage's fallback, `auto` before it had a judge) is not a
    # judge's: with a judge live it is judged, not replayed as `cache` / `judged`.
    if lexical and (client is not None or specialist_judge is not None):
        for block_id in lexical:
            del decisions[block_id], sticky_decisions[block_id]
        reused -= len(lexical)
        pending = [block for block in scoreable if block.id not in decisions]
        warnings.append(
            f"cache_lexical_rejudged: {len(lexical)} cached decision(s) were made without a "
            "judge and are judged now; bytes an earlier pass emitted may change"
        )

    # Which language the objective is written in, so evidence in another language is not
    # dropped for sharing no tokens with it. The marker lists only non-English languages, so a
    # question too short to classify falls back to English; that errs toward keeping blocks.
    question_language: str | None = None
    if request.deterministic_protection:
        question_language = _detect_language(request.question) or "en"

    if pending and provider_used == "degraded":
        for block in pending:
            decisions[block.id] = BlockDecision(
                id=block.id,
                index=block.index,
                line_start=block.line_start,
                line_end=block.line_end,
                chars=len(block.text),
                decision="keep",
                source="degraded",
                score=None,
                reason=(degradation_reason or "jev_unavailable") + "_fail_safe",
                confidence=None,
                relationships=(),
                policy_version=POLICY_VERSION,
                content_type=detect_content_type(block.text),
            )
    elif not pending and reused:
        provider_used = "cache"
    elif pending:
        results: dict[str, tuple[float, str, str | None, float | None]] = {}
        jev_resolved = None
        laya_resolved = None
        if provider_requested == "specialist" and client is not None:
            provider_used = "specialist_shadow"
            started_ranking = time.perf_counter()
            try:
                specialist_ranking = client.rank_context(
                    request.question, [{"id": block.id, "text": block.text} for block in pending]
                )
                if (
                    not isinstance(specialist_ranking, dict)
                    or specialist_ranking.get("mode") != "shadow"
                ):
                    raise ValueError("Specialist provider must return native shadow ranking")
                calls = 1
            except Exception as exc:
                specialist_ranking = None
                degraded = True
                degradation_reason = "specialist_ranking_failed"
                warnings.append(
                    f"specialist_ranking_failed: {type(exc).__name__}; kept every block"
                )
            latency_ms = round((time.perf_counter() - started_ranking) * 1000)
            # These values encode preservation policy, never model probabilities.
            results = {block.id: (1.0, "specialist_shadow", "shadow_preserve", 0.0)
                       for block in pending}
        elif provider_requested == "laya" and client is not None:
            provider_used = "laya"
            (
                laya_results,
                calls,
                latency_ms,
                laya_warnings,
                laya_resolved,
                oversized_ids,
                context_budget_used,
            ) = _score_with_laya(client, pending, request)
            warnings.extend(laya_warnings)
            for block_id, (score, source, conf) in laya_results.items():
                if source == "laya_context_limit_exceeded":
                    results[block_id] = (score, "fallback", "laya_context_limit_exceeded", conf)
                else:
                    results[block_id] = (score, source, None, conf)
            if len(results) < len(pending):
                # partial Laya failure: score whatever is left mechanically
                missing = [block for block in pending if block.id not in results]
                for block_id, (s, src, prot) in _score_mechanically(
                    missing,
                    request.question,
                    protect=request.deterministic_protection,
                    question_language=question_language,
                ).items():
                    results[block_id] = (s, src, prot, None)
                if any(source.startswith("mechanical") for _, source, _, _ in results.values()):
                    provider_used = "laya+mechanical_fallback"
                    degraded = True
                    degradation_reason = "laya_batch_failed"
                    # Total failure (no batch judged anything) is `none`, not
                    # `partial`: claiming partial semantic judgment when every
                    # decision is lexical would be dishonest.
                    if any(source == "laya" for _, source, _, _ in results.values()):
                        semantic_guarantee = "partial"
                    else:
                        semantic_guarantee = "none"
        elif client is not None and provider_requested in ("auto", "jev"):
            provider_used = "jev"
            jev_results, calls, latency_ms, jev_warnings, jev_resolved = _score_with_jev(
                client, pending, request
            )
            warnings.extend(jev_warnings)
            # Normalise to the quad shape the rest of this function uses.
            results = {
                block_id: (score, source, None, conf)
                for block_id, (score, source, conf) in jev_results.items()
            }
            if len(results) < len(pending):
                # partial or total Jev failure: score whatever is left mechanically
                missing = [block for block in pending if block.id not in results]
                for block_id, (s, src, prot) in _score_mechanically(
                    missing,
                    request.question,
                    protect=request.deterministic_protection,
                    question_language=question_language,
                ).items():
                    results[block_id] = (s, src, prot, None)
                if any(source.startswith("mechanical") for _, source, _, _ in results.values()):
                    provider_used = "jev+mechanical_fallback"
                    degraded = True
                    degradation_reason = "jev_batch_failed"
                    if any(source == "jev" for _, source, _, _ in results.values()):
                        semantic_guarantee = "partial"
                    else:
                        semantic_guarantee = "none"
        elif specialist_judge is not None:
            provider_used = SPECIALIST_PROVIDER
            started_ranking = time.perf_counter()
            # Score the whole context in order (positions and neighbours are features), then
            # decide only for the blocks LCC already allows to drop.
            try:
                meta = meta_for_blocks(
                    [(block.character_start, block.character_end) for block in blocks],
                    request.segments,
                )
                texts = [block.text for block in blocks]
                score_and_floor = getattr(specialist_judge, "score_and_floor", None)
                if callable(score_and_floor):
                    raw, floor = score_and_floor(request.question, texts, meta)
                else:  # an injected judge without the floor mask
                    raw = specialist_judge.score(request.question, texts, meta)
                    floor = [False] * len(blocks)
                raw_by_id = {block.id: value for block, value in zip(blocks, raw, strict=True)}
                floor_ids = {
                    block.id for block, flagged in zip(blocks, floor, strict=True) if flagged
                }
            except Exception as exc:  # a ranker failure must never break compaction
                LOGGER.warning("specialist-v3 ranking failed, using mechanical scoring: %r", exc)
                provider_used = "specialist-v3+mechanical_fallback"
                degraded = True
                degradation_reason = "specialist_v3_ranking_failed_mechanical_fallback"
                warnings.append(
                    f"specialist_v3_ranking_failed: {type(exc).__name__}; "
                    "fell back to mechanical scoring"
                )
                for block_id, (s, src, prot) in _score_mechanically(
                    pending,
                    request.question,
                    protect=request.deterministic_protection,
                    question_language=question_language,
                ).items():
                    results[block_id] = (s, src, prot, None)
            else:
                guarded = {
                    block.id: (
                        _deterministic_protection(block.text, question_language)
                        if request.deterministic_protection
                        else None
                    )
                    for block in pending
                }
                # The rule floor (best goal match, newest error blocks) is a hard keep: its
                # score bonus alone does not survive a large drop fraction.
                for block in pending:
                    if block.id in floor_ids and guarded[block.id] is None:
                        guarded[block.id] = "specialist_floor"
                specialist_drop = _specialist_drop_texts(
                    pending, raw_by_id, guarded, request.specialist_drop_fraction
                )
                for block in pending:
                    # Logistic squash for the report only: monotone in rank, not a probability.
                    squashed = round(1.0 / (1.0 + math.exp(-raw_by_id[block.id])), 4)
                    results[block.id] = (squashed, SPECIALIST_PROVIDER, guarded[block.id], None)
            latency_ms = round((time.perf_counter() - started_ranking) * 1000)
        else:
            # Pure mechanical, or honest Laya→mechanical fallback when the extra
            # is missing. Scoring is identical; only the label + degraded flag
            # differ so callers can tell "asked laya, got lexical" from "asked lexical".
            if laya_fallback_to_mechanical:
                provider_used = "laya+mechanical_fallback"
            elif specialist_fallback_to_mechanical:
                provider_used = "specialist-v3+mechanical_fallback"
            elif nimble_fallback_to_mechanical:
                provider_used = "nimble+mechanical_fallback"
            else:
                provider_used = "mechanical"
                semantic_guarantee = "none"
            for block_id, (s, src, prot) in _score_mechanically(
                pending,
                request.question,
                protect=request.deterministic_protection,
                question_language=question_language,
            ).items():
                results[block_id] = (s, src, prot, None)

        # Identical content must receive an identical decision within a run. The decisions
        # cache is content-addressed, so a cold run that scores two copies of the same block
        # independently can disagree with the single cached score a warm run reuses, which
        # changes the emitted bytes. Pin the first judgment per content and reuse it.
        per_content: dict[str, tuple[float, str, str | None, float | None]] = {}
        for block in pending:
            score, source, protection, confidence = results.get(
                block.id, (0.0, provider_used, None, None)
            )
            # JEV scores are live probabilities; bucket policy decisions to one decimal so
            # small scorer jitter cannot rewrite the emitted context. The raw score remains
            # available in the audit report. Exact trim-boundary buckets drop rather than
            # switching between drop and trim.
            first = per_content.setdefault(block.text, (score, source, protection, confidence))
            score, source, protection, confidence = first
            decision_score = _score_bucket(score)
            chars_after = None
            ctype = detect_content_type(block.text)
            if protection is not None:
                # The deterministic safety net keeps the block whatever overlap said. The
                # score stays as measured so the report shows both halves of that.
                decision_kind = "keep"
                reason = protection
            elif source == SPECIALIST_PROVIDER:
                if ctype == "high_risk":
                    decision_kind = "keep"
                    reason = "high_risk_conservative_retention"
                elif block.text in specialist_drop:
                    decision_kind = "drop"
                    reason = "specialist_rank_below_budget"
                else:
                    decision_kind = "keep"
                    reason = "specialist_rank_kept"
            elif source in ("jev", "laya"):
                if decision_score >= request.threshold:
                    decision_kind = "keep"
                    reason = "score_above_threshold"
                elif trim_threshold is not None and decision_score > trim_threshold:
                    if len(block.text) > request.trim_head_chars + _TRIM_HEAD_SLACK:
                        head, ok, _ = trim_block_safe(block.text, request.trim_head_chars)
                        if not ok:
                            decision_kind = "keep"
                            reason = "trim_unsafe_kept_whole"
                        else:
                            decision_kind = "trim"
                            reason = "score_in_trim_band"
                            chars_after = len(
                                _render_trimmed(
                                    block.text,
                                    score,
                                    trim_threshold,
                                    request.threshold,
                                    request.trim_head_chars,
                                )
                            )
                    else:
                        decision_kind = "keep"
                        reason = "score_in_trim_band_kept_whole"
                else:
                    decision_kind = "drop"
                    reason = "score_below_threshold"
                # Confidence is a policy input, not decoration: low confidence degrades
                # toward safety. High-risk content needs high confidence to drop at all.
                if (
                    ctype == "high_risk"
                    and decision_kind in ("drop", "trim")
                    and decision_score < 0.9
                ):
                    decision_kind = "keep"
                    reason = "high_risk_conservative_retention"
                    chars_after = None
                elif (
                    confidence is not None
                    and decision_kind == "drop"
                    and confidence < request.confidence_threshold
                ):
                    if confidence < request.confidence_threshold / 2:
                        decision_kind = "keep"
                        reason = "low_confidence_kept"
                    else:
                        head, ok, _ = trim_block_safe(
                            block.text, request.trim_head_chars
                        )
                        if ok and trim_threshold is not None:
                            decision_kind = "trim"
                            reason = "low_confidence_trimmed"
                            chars_after = len(
                                _render_trimmed(
                                    block.text,
                                    score,
                                    trim_threshold,
                                    request.threshold,
                                    request.trim_head_chars,
                                )
                            )
                        else:
                            decision_kind = "keep"
                            reason = "low_confidence_kept"
                            chars_after = None
            else:
                if ctype == "high_risk" and score <= 0.0:
                    # Mechanical zero-overlap on high-risk text is not evidence of
                    # irrelevance; the fallback must err toward keeping.
                    decision_kind = "keep"
                    reason = "high_risk_conservative_retention"
                else:
                    decision_kind = "drop" if score <= 0.0 else "keep"
                    reason = (
                        "no_lexical_overlap" if decision_kind == "drop" else "lexical_overlap"
                    )
            decisions[block.id] = BlockDecision(
                id=block.id,
                index=block.index,
                line_start=block.line_start,
                line_end=block.line_end,
                chars=len(block.text),
                decision=decision_kind,
                source=source,
                score=score,
                reason=reason,
                chars_after=chars_after,
                confidence=confidence,
                relationships=(),
                policy_version=POLICY_VERSION,
                content_type=ctype,
            )
            if request.decisions_cache_path is not None:
                sticky_decisions[block.id] = (_cache_key_for(block.text, block.id), decision_kind)
                cache.put(
                    _cache_key_for(block.text, block.id),
                    objective=request.question,
                    block_text=block.text,
                    entry=CachedDecision(
                        score=score, decision=decision_kind, provider=source, reason=reason
                    ),
                    identity=build_decision_identity(
                        objective=request.question,
                        block_text=block.text,
                        provider=request.provider,
                        model=(
                            request.laya_model
                            if request.provider == "laya"
                            else request.jev_model
                        ),
                        resolved_model=(
                            laya_resolved if request.provider == "laya" else jev_resolved
                        ),
                        policy_version=POLICY_VERSION,
                        threshold=request.threshold,
                        trim_threshold=resolved_trim,
                        trim_head_chars=request.trim_head_chars,
                        trim_policy_version=TRIM_POLICY_VERSION,
                        parser_version=BLOCK_PARSER_VERSION,
                        protection_version=PROTECTION_VERSION,
                        relationship_version=RELATIONSHIP_VERSION,
                        tokenizer_id=_tokenizer_id,
                        deterministic_protection=request.deterministic_protection,
                        relationship_context=_neighbourhood.get(block.id),
                        laya_temperature=request.laya_temperature
                        if request.provider == "laya"
                        else None,
                        semantic_verify=request.enable_semantic_verify,
                        verifier_model=(
                            request.laya_model
                            if request.provider == "laya"
                            else request.jev_model
                        )
                        if request.enable_semantic_verify
                        else None,
                        verifier_policy_version=VERIFIER_POLICY_VERSION
                        if request.enable_semantic_verify
                        else None,
                    ),
                )

    # --- relationship graph + sufficiency verification (P0-6, P1-7)
    # Candidate compression asks "is this block relevant?". Sufficiency asks the second
    # question: "after these drops, can the objective still be solved from what remains?"
    # The typed graph makes cross-block dependencies explicit; the verifier restores
    # dropped evidence linked to kept content, up to a bounded restoration budget.
    relationship_edges = 0
    # A restoration persisted by the sticky ratchet on an earlier pass is still a restored
    # block in this output: count it, so warm and cold runs report the same figure.
    blocks_restored = sum(
        1
        for decision in decisions.values()
        if decision.source == "reused"
        and decision.decision == "keep"
        and decision.reason in _RESTORATION_REASONS
    )
    sufficiency_checks = 0
    sufficiency_failures = 0
    sufficiency_confidence: float | None = None
    #: Final structural verdict for the IR envelope (MSI Sprint 2): every
    #: re-verify below overwrites these, so the last verdict wins.
    ir_sufficient = True
    ir_missing: list[str] = []
    graph_relationships: dict[str, str] = {}
    _graph = None
    try:
        if _pre_graph is not None:
            _graph = _pre_graph
        else:
            _qterms = _lexical_terms(request.question)
            _graph = build_graph(
                [(b.id, b.text) for b in blocks], _qterms, min_shared_terms=2
            )
        relationship_edges = len(_graph.edges)
        kept_candidate = {
            d.id for d in decisions.values() if d.decision == "keep"
        } | set(protected_reasons.keys())
        # Annotate every scored decision with the relationships touching it.
        annotated: dict[str, BlockDecision] = {}
        for bid, dec in decisions.items():
            rels = tuple(
                f"{e.type.value}:{e.target if e.source == bid else e.source}"
                for e in _graph.edges_touching(bid)
            )
            annotated[bid] = BlockDecision(
                id=dec.id, index=dec.index, line_start=dec.line_start,
                line_end=dec.line_end, chars=dec.chars, decision=dec.decision,
                source=dec.source, score=dec.score, reason=dec.reason,
                chars_after=dec.chars_after, confidence=dec.confidence,
                relationships=rels, policy_version=dec.policy_version,
                content_type=dec.content_type,
            )
        decisions = annotated
        graph_relationships = _graph.closure(kept_candidate, max_hops=1)
        # NOTE: no legacy _dependency_closures backstop here. Its union-across-frontier
        # counting (1 term from each of two kept blocks summing to 2) over-restores:
        # measured, it kept a zero-overlap funnel block via "block"+“mobile” split across
        # two different kept blocks. The graph requires >=2 shared terms with a single
        # kept block, which is the correct per-pair link strength.
    except Exception as exc:  # graph must never break compaction
        warnings.append(f"relationship_analysis_failed: {exc}")
        _graph = None
    # Restoration is part of the deterministic safety net: --no-deterministic-protection
    # disables it, so the flag keeps its meaning ("raw scoring, no safety nets") and the
    # adversarial suite can still prove what the net fixes.
    if request.enable_sufficiency and request.deterministic_protection and graph_relationships:
        sufficiency_checks += 1
        dropped_candidate = [
            bid for bid, d in decisions.items() if d.decision == "drop"
        ]
        reasons_map = {bid: d.reason for bid, d in decisions.items()}
        try:
            verdict = verify_sufficiency(
                dropped_ids=dropped_candidate,
                kept_ids={
                    bid for bid, d in decisions.items() if d.decision == "keep"
                } | set(protected_reasons.keys()),
                reasons=reasons_map,
                relationships={
                    bid: rel
                    for bid, rel in graph_relationships.items()
                    if bid in set(dropped_candidate)
                },
            )
        except Exception as exc:  # sufficiency must never break compaction
            # Fail-closed: without the structural verdict the candidate drops
            # are untrusted. Skip restoration (nothing is known-critical),
            # count the failure — the E2 calibration below turns any
            # unresolved failure into REVIEW — and mark the IR insufficient.
            verdict = None
            sufficiency_failures += 1
            sufficiency_confidence = 0.0
            ir_sufficient = False
            ir_missing = [f"sufficiency_failed_fail_closed:{exc}"]
            warnings.append(
                f"sufficiency_failed_fail_closed: {exc}; output flagged REVIEW — "
                "KEEP more context instead of trusting it"
            )
        if verdict is not None:
            sufficiency_confidence = verdict.confidence
            ir_sufficient = verdict.sufficient
            ir_missing = list(verdict.missing_evidence)
        if verdict is not None and not verdict.sufficient:
            sufficiency_failures += 1
            # Restore critical blocks, highest semantic risk first, within budget.
            # Score = edge_count + Σconfidence + risk bonus (QUALIFIES/CONTRADICTS/
            # SUPERSEDES/DEPENDS_ON weigh more) + kept dependents. Deterministic
            # tie-break by source order so identical runs emit identical bytes.
            restorable = [
                bid
                for bid in verdict.critical_dropped_blocks
                if bid not in sanitized_reasons
            ]
            kept_ids_for_rank = {
                bid for bid, d in decisions.items() if d.decision == "keep"
            } | set(protected_reasons.keys())

            # Prefer restoring blocks linked to kept content over pure protection hits.
            restorable = _restoration_rank(_graph, restorable, kept_ids_for_rank)
            # Bounded closure: a restored high-risk block can introduce a new
            # dependency (A kept → B restored → C depends on B) that the first
            # max_hops=1 closure never examined. Inspect immediate neighbours of
            # restored high-risk blocks one level only — never a global hops=2.
            if _graph is not None:
                primary = list(restorable)
                seen_extra: set[str] = set(primary)
                for bid in primary:
                    for e in _graph.edges_touching(bid):
                        if e.type.value not in (
                            "QUALIFIES",
                            "CONTRADICTS",
                            "SUPERSEDES",
                            "DEPENDS_ON",
                        ):
                            continue
                        if float(e.confidence or 0.0) < 0.7:
                            continue
                        other = e.target if e.source == bid else e.source
                        if (
                            other in kept_ids_for_rank
                            or other in seen_extra
                            or decisions.get(other) is None
                            or decisions[other].decision != "drop"
                        ):
                            continue
                        seen_extra.add(other)
                        restorable.append(other)
            budget = max(0, int(request.max_restorations))
            for bid in restorable[:budget]:
                existing = decisions.get(bid)
                if existing is None or existing.decision == "keep":
                    continue
                rel = graph_relationships.get(bid, "")
                decisions[bid] = BlockDecision(
                    id=existing.id, index=existing.index, line_start=existing.line_start,
                    line_end=existing.line_end, chars=existing.chars, decision="keep",
                    source=existing.source, score=existing.score,
                    reason="semantic_sufficiency_restoration",
                    chars_after=None, confidence=existing.confidence,
                    relationships=tuple([rel] if rel else list(existing.relationships)),
                    policy_version=existing.policy_version,
                    content_type=existing.content_type,
                )
                blocks_restored += 1
            if len(restorable) > budget:
                warnings.append(
                    f"sufficiency_restoration_budget_exceeded: {len(restorable)} critical "
                    f"blocks, restored {blocks_restored} (max {budget}); "
                    "KEEP more context instead of trusting this output"
                )
            else:
                warnings.append(
                    f"semantic_sufficiency_restoration: restored {blocks_restored} "
                    f"block(s) linked to kept content ({', '.join(restorable[:budget])})"
                )
            # Verify again after restoration (bounded: one re-check, no loop).
            sufficiency_checks += 1
            remaining = [
                bid for bid, d in decisions.items() if d.decision == "drop"
            ]
            try:
                verdict2 = verify_sufficiency(
                    dropped_ids=remaining,
                    kept_ids={
                        bid for bid, d in decisions.items() if d.decision == "keep"
                    } | set(protected_reasons.keys()),
                    reasons={bid: d.reason for bid, d in decisions.items()},
                    relationships={
                        bid: rel
                        for bid, rel in graph_relationships.items()
                        if bid in set(remaining)
                    },
                )
            except Exception as exc:  # re-check must never break compaction
                verdict2 = None
                sufficiency_failures += 1
                sufficiency_confidence = 0.0
                ir_sufficient = False
                ir_missing = [f"sufficiency_recheck_failed_fail_closed:{exc}"]
                warnings.append(
                    f"sufficiency_recheck_failed_fail_closed: {exc}; output flagged "
                    "REVIEW — KEEP more context instead of trusting it"
                )
            if verdict2 is not None:
                sufficiency_confidence = verdict2.confidence
                ir_sufficient = verdict2.sufficient
                ir_missing = list(verdict2.missing_evidence)
                if not verdict2.sufficient:
                    sufficiency_failures += 1
    elif request.enable_sufficiency:
        sufficiency_checks += 1
        sufficiency_confidence = 1.0

    # --- assemble output: keep bytes exact; replace dropped runs with one marker line
    ordered: list[BlockDecision] = []
    for block in blocks:
        if block.id in protected_reasons:
            ordered.append(
                BlockDecision(
                    id=block.id,
                    index=block.index,
                    line_start=block.line_start,
                    line_end=block.line_end,
                    chars=len(block.text),
                    decision="keep",
                    source="protected",
                    score=None,
                    reason=protected_reasons[block.id],
                    confidence=None,
                    relationships=tuple(
                        f"{e.type.value}:{e.target if e.source == block.id else e.source}"
                        for e in (_graph.edges_touching(block.id) if _graph is not None else [])
                    ),
                    policy_version=POLICY_VERSION,
                    content_type=detect_content_type(block.text),
                )
            )
        else:
            ordered.append(decisions[block.id])

    compacted, dropped_ids, trimmed_ids, mutated_ids, first_mutation_offset = (
        _assemble_compacted(
            blocks=blocks,
            ordered=ordered,
            gaps=gaps,
            request=request,
            trim_threshold=trim_threshold,
        )
    )

    # Candidate mutation state: the verifier judges this candidate and may
    # restore into it (bounded, once). Cost accounting below always runs on the
    # FINAL bytes, never on the pre-verifier candidate.
    candidate_mutated = bool(mutated_ids)

    # --- independent semantic verification (opt-in, 1 extra Jev call max).
    # Receives ONLY {objective, candidate_context} — never scores/decisions.
    # PASS clears the flag; REVIEW/FAIL set needs_review (signal-only: bytes are
    # never dropped by the verifier, and FAIL additionally restores dropped
    # blocks within an explicit bounded budget, one pass, no re-verify loop).
    needs_review = False
    review_reason: str | None = None
    verifier_sufficient: bool | None = None
    verifier_decision: str | None = None
    verifier_confidence: float | None = None
    verifier_model: str | None = None
    verifier_missing: list[str] = []
    verifier_risks: list[str] = []
    if request.enable_semantic_verify and candidate_mutated and client is not None:
        try:
            from lcc.relevance.verifier import (
                VerifierDecision as _VerifierDecision,
            )
            from lcc.relevance.verifier import (
                verify_semantic_contract as _verify_contract,
            )

            verdict_sem = _verify_contract(
                objective=request.question,
                candidate_context=compacted,
                client=client,
            )
            calls += 1
            verifier_sufficient = verdict_sem.sufficient
            verifier_decision = verdict_sem.decision
            verifier_confidence = verdict_sem.confidence
            verifier_model = verdict_sem.resolved_model
            verifier_missing = list(verdict_sem.missing_information)
            verifier_risks = list(verdict_sem.critical_risks)
            if verdict_sem.decision == _VerifierDecision.FAIL.value:
                # Bounded FAIL restoration (P0.3): the verifier cannot name which
                # dropped block is missing (it never saw them, by design), so the
                # only fail-closed move is to restore graph-linked drops — highest
                # semantic risk first — within its own explicit budget
                # (``verifier_max_restorations``, independent of the structural
                # ``max_restorations`` spend). One pass, no re-verify: the outcome
                # stays REVIEW, never PASS. If the budget is exhausted or nothing
                # linked remains, REVIEW + preserve (bytes unchanged).
                allowance = max(0, int(request.verifier_max_restorations))
                kept_now = {
                    d.id for d in ordered if d.decision == "keep"
                } | set(protected_reasons.keys())
                fail_candidates = [
                    bid
                    for bid in dropped_ids
                    if bid not in sanitized_reasons and decisions.get(bid) is not None
                ]
                if _graph is not None:
                    # Only graph-linked drops are restorable: the verifier never saw
                    # the dropped blocks, so blind-restoring unlinked noise would
                    # bloat the context with content both the selector and the
                    # structural layer agreed was safe to drop. Unlinked case stays
                    # REVIEW with bytes unchanged (maximal preservation of what
                    # matters, no noise resurrected).
                    fail_candidates = [
                        bid for bid in fail_candidates if _graph.edges_touching(bid)
                    ]
                else:
                    fail_candidates = []
                fail_candidates = _restoration_rank(_graph, fail_candidates, kept_now)
                restored_fail = 0
                for bid in fail_candidates[:allowance]:
                    for pos, dec in enumerate(ordered):
                        if dec.id != bid or dec.decision == "keep":
                            continue
                        ordered[pos] = BlockDecision(
                            id=dec.id, index=dec.index,
                            line_start=dec.line_start, line_end=dec.line_end,
                            chars=dec.chars, decision="keep",
                            source=dec.source, score=dec.score,
                            reason="semantic_verifier_fail_restoration",
                            chars_after=None, confidence=dec.confidence,
                            relationships=dec.relationships,
                            policy_version=dec.policy_version,
                            content_type=dec.content_type,
                        )
                        restored_fail += 1
                if restored_fail:
                    blocks_restored += restored_fail
                    (
                        compacted,
                        dropped_ids,
                        trimmed_ids,
                        mutated_ids,
                        first_mutation_offset,
                    ) = _assemble_compacted(
                        blocks=blocks,
                        ordered=ordered,
                        gaps=gaps,
                        request=request,
                        trim_threshold=trim_threshold,
                    )
                    # One structural re-check for observability; no further
                    # restores — the restoration chain ends here by construction.
                    sufficiency_checks += 1
                    remaining_after = [
                        bid for bid, d in decisions.items()
                        if d.decision == "drop" and bid in dropped_ids
                    ]
                    verdict_after = verify_sufficiency(
                        dropped_ids=remaining_after,
                        kept_ids={
                            d.id for d in ordered if d.decision == "keep"
                        } | set(protected_reasons.keys()),
                        reasons={d.id: d.reason for d in ordered},
                        relationships={
                            bid: rel
                            for bid, rel in graph_relationships.items()
                            if bid in set(remaining_after)
                        },
                    )
                    sufficiency_confidence = verdict_after.confidence
                    ir_sufficient = verdict_after.sufficient
                    ir_missing = list(verdict_after.missing_evidence)
                    if not verdict_after.sufficient:
                        sufficiency_failures += 1
                    warnings.append(
                        f"needs_review:{verdict_sem.reason} "
                        f"(confidence {verdict_sem.confidence:.2f}); "
                        f"semantic_verifier_fail_restoration restored "
                        f"{restored_fail} linked block(s) within budget; output "
                        "marked REVIEW — KEEP more context instead of trusting it"
                    )
                else:
                    warnings.append(
                        f"needs_review:{verdict_sem.reason} "
                        f"(confidence {verdict_sem.confidence:.2f}); restoration "
                        "budget exhausted or nothing restorable — KEEP more context "
                        "instead of trusting this output"
                    )
                needs_review = True
                review_reason = verdict_sem.reason
            elif verdict_sem.decision != _VerifierDecision.PASS.value:
                needs_review = True
                review_reason = verdict_sem.reason
                warnings.append(
                    f"needs_review:{verdict_sem.reason} "
                    f"(confidence {verdict_sem.confidence:.2f}); "
                    "KEEP more context instead of trusting this output"
                )
        except Exception as exc:  # verifier must never break compaction
            warnings.append(f"semantic_verifier_failed: {exc}")
            # Fail-closed: a verifier that crashes is doubt, not approval.
            needs_review = True
            review_reason = "verifier_error_fail_closed"
    elif request.enable_semantic_verify and candidate_mutated and client is None:
        needs_review = True
        review_reason = "verifier_unavailable_no_client"
        warnings.append(
            "needs_review:verifier_unavailable_no_client; "
            "semantic verification was requested but no Jev client exists"
        )

    # --- sticky ratchet (cache invariant I1): a restoration that keeps a block the cache
    # holds as drop/trim is persisted, so the block stays kept on every later pass of this
    # epoch instead of flip-flopping with the restoration budget. A flip of a decision that
    # was *reused* this pass rewrites bytes an earlier pass emitted: report it as an epoch.
    sticky_flips: list[str] = []
    block_text_by_id = {b.id: b.text for b in blocks}
    for final in ordered:
        held = sticky_decisions.get(final.id)
        if held is None or final.decision == held[1] or final.decision != "keep":
            continue
        if final.source == "reused":
            sticky_flips.append(final.id)
        if request.decisions_cache_path is not None:
            cache.put(
                held[0],
                objective=request.question,
                block_text=block_text_by_id[final.id],
                entry=CachedDecision(
                    score=final.score, decision="keep", provider="ratchet", reason=final.reason
                ),
            )
    if sticky_flips:
        warnings.append(
            f"cache_epoch_opened: {len(sticky_flips)} sticky decision(s) flipped to keep "
            f"({', '.join(sticky_flips[:8])}); bytes emitted by an earlier pass changed, so a "
            "warm prefix cache is invalidated from the first of them. The flip is persisted "
            "and will not repeat."
        )

    before_count = count_tokens(text, request.model)
    after_count = count_tokens(compacted, request.model)
    if first_mutation_offset is None:
        prefix_source = compacted
    else:
        prefix_source = compacted[:first_mutation_offset]

    chars_before = len(text)
    chars_after = len(compacted)
    reduction_ratio = (chars_before - chars_after) / chars_before if chars_before else 0.0
    mutated = bool(mutated_ids)
    worth_it = (
        not mutated or request.min_reduction <= 0.0 or reduction_ratio >= request.min_reduction
    )
    if mutated and not worth_it:
        warnings.append(
            f"low_reduction: removed {reduction_ratio:.1%} of chars "
            f"(< {request.min_reduction:.0%} target); a cache epoch may not be worth it"
        )

    if after_count.method.value != "exact":
        warnings.append(
            "approximate_token_count: every token figure in this report is an estimate, not a "
            "measurement. The tokenizer assets are not cached locally and lcc will not fetch "
            "them. Set TIKTOKEN_CACHE_DIR to a populated directory before relying on any token "
            "or cost decision, or pass --require-exact-tokens to fail instead of guessing."
        )

    if request.trim_head_chars == 0 and mutated:
        warnings.append(
            "strict_keep_drop: --trim-head-chars 0 disabled the trim middle gear, so "
            "borderline-scored blocks are dropped outright instead of keeping a bounded head. "
            "Trimming is the safety net for near-miss evidence; leaving it on is the safer "
            "default."
        )

    # --- cache-epoch accounting: what the pass costs a warm prefix, and whether it can pay
    invalidated_tokens = 0
    break_even_reuses: float | None = None
    if mutated and first_mutation_offset is not None:
        prefix_tokens = count_tokens(text[:first_mutation_offset], request.model).value
        invalidated_tokens = max(0, before_count.value - prefix_tokens)
        dropped_tokens = max(0, before_count.value - after_count.value)
        if invalidated_tokens and dropped_tokens:
            # docs/CACHE_ALIGNMENT.md factors: read 0.10x, write 1.25x.
            saving_per_reuse = dropped_tokens * cache_factors.read
            invalidation_cost = invalidated_tokens * (cache_factors.write - cache_factors.read)
            break_even_reuses = (
                round(invalidation_cost / saving_per_reuse, 1)
                if saving_per_reuse > 0
                else None
            )
            if break_even_reuses is not None and break_even_reuses > 1.0:
                warnings.append(
                    f"cache_epoch_risk: this pass invalidates {invalidated_tokens} tokens at "
                    f"offset {first_mutation_offset} to drop {dropped_tokens}; it only pays off "
                    f"after ~{break_even_reuses:g} reuses of the pruned context. Protect the "
                    f"prefix (--prefix-marker/--protect-prefix) or wait for a cache epoch."
                )

    # --- cache contract: what the provider cache holds (the input, or the previous pass's
    # output) against the uncompacted and the compacted request.
    if request.previous_compacted_text is not None:
        cached_text = request.previous_compacted_text
        cache_baseline = "previous_output"
    else:
        cached_text = text
        cache_baseline = "input"

    def _prefix_tokens(candidate: str, full_tokens: int) -> int:
        shared = common_prefix_chars(cached_text, candidate)
        if shared == len(candidate):
            return full_tokens
        return count_tokens(candidate[:shared], request.model).value

    stable_chars = common_prefix_chars(cached_text, compacted)
    cache_effect = estimate_cache_effect(
        baseline_tokens=(
            before_count.value
            if cached_text is text
            else count_tokens(cached_text, request.model).value
        ),
        no_pass_tokens=before_count.value,
        no_pass_stable_tokens=_prefix_tokens(text, before_count.value),
        pass_tokens=after_count.value,
        pass_stable_tokens=_prefix_tokens(compacted, after_count.value),
        cache_state=request.cache_state,
        expected_reuses=request.expected_reuses,
        factors=cache_factors,
        baseline=cache_baseline,
        epoch_opened=stable_chars < len(cached_text) or bool(sticky_flips),
        sticky_flips=tuple(sticky_flips),
    ).to_dict()

    # --- marker economics: markers cost tokens too; a pass whose markers erase its
    # saving is pathological and must say so explicitly.
    if mutated and chars_after >= chars_before:
        warnings.append(
            "marker_overhead_pathological: markers consumed the entire saving; "
            "compression produced equal or larger output (use --no-marker or keep more)"
        )
    if mutated and after_count.value >= before_count.value:
        warnings.append(
            "marker_overhead_pathological: token count did not decrease after markers; "
            "the pass is not worth a cache epoch"
        )

    # E2 safety calibration without a verifier: structural failure that survived
    # restoration, or a budget overflow, is also a REVIEW signal (bytes unchanged).
    if not needs_review and sufficiency_failures > 0 and mutated:
        # A second structural check after restoration still failing means the
        # remaining context severed a link we could not restore within budget.
        needs_review = True
        review_reason = "structural_sufficiency_unresolved"
        warnings.append(
            "needs_review:structural_sufficiency_unresolved; "
            "linked evidence was dropped and not restored within budget"
        )

    report = RelevanceCompactionReport(
        schema_version=RELEVANCE_SCHEMA_VERSION,
        provider_requested=provider_requested,
        provider_used=provider_used,
        degraded=degraded,
        objective=request.question,
        threshold=request.threshold,
        trim_threshold=trim_threshold,
        trim_head_chars=request.trim_head_chars,
        blocks_total=len(blocks),
        blocks_scored=len(scoreable),
        blocks_protected=len(protected_reasons),
        blocks_dropped=len(dropped_ids),
        blocks_trimmed=len(trimmed_ids),
        chars_before=chars_before,
        chars_after=chars_after,
        chars_removed=chars_before - chars_after,
        tokens_before=before_count.value,
        tokens_after=after_count.value,
        token_count_method=after_count.method.value,
        reduction_ratio=reduction_ratio,
        worth_it=worth_it,
        min_reduction=request.min_reduction,
        calls=calls,
        latency_ms=latency_ms,
        compilation_ms=int((time.perf_counter() - started_total) * 1000),
        reused_decisions=reused,
        prefix_protected=protect_boundary is not None,
        prefix_untouched=(
            not mutated
            or (
                protect_boundary is not None
                and first_mutation_offset is not None
                and first_mutation_offset >= protect_boundary
            )
        ),
        first_mutation_offset=first_mutation_offset,
        prefix_sha256=_sha256(prefix_source),
        output_sha256=_sha256(compacted),
        degradation_reason=degradation_reason,
        semantic_guarantee=semantic_guarantee,
        invalidated_tokens=invalidated_tokens,
        break_even_reuses=break_even_reuses,
        cache_effect=cache_effect,
        tokenizer=tokenizer_identity_for_count(after_count)["tokenizer"],
        tokenizer_id=tokenizer_identity_for_count(after_count)["tokenizer_id"],
        tokenizer_version=tokenizer_identity_for_count(after_count)["tokenizer_version"],
        is_estimate=after_count.method.value != "exact",
        jev_model_requested=request.jev_model,
        jev_model_resolved=jev_resolved,
        laya_model_requested=request.laya_model
        if provider_requested == "laya" or provider_used.startswith("laya")
        else None,
        laya_model_resolved=laya_resolved,
        specialist_ranking=specialist_ranking,
        laya_context_limit=(
            getattr(client, "context_limit", None)
            if (provider_requested == "laya" or provider_used.startswith("laya"))
            and client is not None
            else None
        ),
        context_budget_used=context_budget_used,
        laya_temperature=request.laya_temperature
        if provider_requested == "laya" or provider_used.startswith("laya")
        else None,
        blocks_restored=blocks_restored,
        sufficiency_checks=sufficiency_checks,
        sufficiency_failures=sufficiency_failures,
        sufficiency_confidence=sufficiency_confidence,
        relationship_edges=relationship_edges,
        semantic_decisions=calls,
        semantic_cache_hits=reused,
        # ``pending`` already excludes reused blocks: every pending block was a cache miss.
        semantic_cache_misses=len(pending),
        marker_tokens=_marker_tokens(compacted, request.model),
        policy_version=POLICY_VERSION,
        trim_policy_version=TRIM_POLICY_VERSION,
        parser_version=BLOCK_PARSER_VERSION,
        protection_version=PROTECTION_VERSION,
        relationship_version=RELATIONSHIP_VERSION,
        needs_review=needs_review,
        review_reason=review_reason,
        semantic_verifier_sufficient=verifier_sufficient,
        semantic_verifier_decision=verifier_decision,
        semantic_verifier_confidence=verifier_confidence,
        semantic_verifier_model=verifier_model,
        semantic_verifier_missing=verifier_missing,
        semantic_verifier_risks=verifier_risks,
        warnings=warnings,
        decisions=ordered,
    )
    context_ir: dict[str, Any] | None = None
    if request.emit_ir:
        from lcc.relevance.ir import DEFAULT_COLLECTED_AT, build_context_ir
        from lcc.relevance.ir import restored_ids as _restored_ids

        _ir_restored = _restored_ids(ordered)
        _ir_n = len(_ir_restored)
        context_ir = build_context_ir(
            task_id=request.task_id or f"lcc-{_sha256(request.question)[:12]}",
            blocks=blocks,
            ordered=ordered,
            graph=_graph,
            policy_version=POLICY_VERSION,
            restoration_budget=max(0, int(request.max_restorations)),
            sufficient=ir_sufficient,
            missing_evidence=ir_missing,
            confidence=(
                sufficiency_confidence if sufficiency_confidence is not None else 0.0
            ),
            restored=_ir_restored,
            restoration_reason=(
                f"restored {_ir_n} linked block(s) within budget "
                f"(structural {max(0, int(request.max_restorations))}, "
                f"verifier {max(0, int(request.verifier_max_restorations))})"
                if _ir_n
                else ""
            ),
            origin=request.source_origin or "inline",
            collected_at=request.ir_collected_at or DEFAULT_COLLECTED_AT,
        )
    cache.flush()
    return RelevanceCompactionResult(
        compacted_text=compacted, report=report, context_ir=context_ir
    )


def report_to_dict(report: RelevanceCompactionReport) -> dict[str, Any]:
    """JSON-ready dict for the compaction report."""
    payload = {
        "schema_version": report.schema_version,
        "provider_requested": report.provider_requested,
        "provider_used": report.provider_used,
        "degraded": report.degraded,
        "objective": report.objective,
        "threshold": report.threshold,
        "trim_threshold": report.trim_threshold,
        "trim_head_chars": report.trim_head_chars,
        "blocks_total": report.blocks_total,
        "blocks_scored": report.blocks_scored,
        "blocks_protected": report.blocks_protected,
        "blocks_dropped": report.blocks_dropped,
        "blocks_trimmed": report.blocks_trimmed,
        "blocks_restored": report.blocks_restored,
        "chars_before": report.chars_before,
        "chars_after": report.chars_after,
        "chars_removed": report.chars_removed,
        "tokens_before": report.tokens_before,
        "tokens_after": report.tokens_after,
        "token_count_method": report.token_count_method,
        "tokenizer": report.tokenizer,
        "tokenizer_id": report.tokenizer_id,
        "tokenizer_version": report.tokenizer_version,
        "is_estimate": report.is_estimate,
        "jev_model_requested": report.jev_model_requested,
        "jev_model_resolved": report.jev_model_resolved,
        "laya_model_requested": report.laya_model_requested,
        "laya_model_resolved": report.laya_model_resolved,
        **({"specialist_ranking": report.specialist_ranking}
           if report.provider_requested == "specialist" else {}),
        "laya_context_limit": report.laya_context_limit,
        "context_budget_used": report.context_budget_used,
        "laya_temperature": report.laya_temperature,
        "reduction_ratio": report.reduction_ratio,
        "worth_it": report.worth_it,
        "min_reduction": report.min_reduction,
        "calls": report.calls,
        "latency_ms": report.latency_ms,
        "compilation_ms": report.compilation_ms,
        "reused_decisions": report.reused_decisions,
        "semantic_decisions": report.semantic_decisions,
        "semantic_cache_hits": report.semantic_cache_hits,
        "semantic_cache_misses": report.semantic_cache_misses,
        "sufficiency_checks": report.sufficiency_checks,
        "sufficiency_failures": report.sufficiency_failures,
        "sufficiency_confidence": report.sufficiency_confidence,
        "relationship_edges": report.relationship_edges,
        "marker_tokens": report.marker_tokens,
        "policy_version": report.policy_version,
        "trim_policy_version": report.trim_policy_version,
        "parser_version": report.parser_version,
        "protection_version": report.protection_version,
        "relationship_version": report.relationship_version,
        "prefix_protected": report.prefix_protected,
        "prefix_untouched": report.prefix_untouched,
        "first_mutation_offset": report.first_mutation_offset,
        "prefix_sha256": report.prefix_sha256,
        "output_sha256": report.output_sha256,
        "degradation_reason": report.degradation_reason,
        "semantic_guarantee": report.semantic_guarantee,
        "invalidated_tokens": report.invalidated_tokens,
        "break_even_reuses": report.break_even_reuses,
        "cache_effect": report.cache_effect,
        "needs_review": report.needs_review,
        "review_reason": report.review_reason,
        "semantic_verifier_sufficient": report.semantic_verifier_sufficient,
        "semantic_verifier_decision": report.semantic_verifier_decision,
        "semantic_verifier_confidence": report.semantic_verifier_confidence,
        "semantic_verifier_model": report.semantic_verifier_model,
        "semantic_verifier_missing": list(report.semantic_verifier_missing),
        "semantic_verifier_risks": list(report.semantic_verifier_risks),
        "warnings": list(report.warnings),
        "decisions": [
            {
                "id": decision.id,
                "index": decision.index,
                "line_start": decision.line_start,
                "line_end": decision.line_end,
                "chars": decision.chars,
                "decision": decision.decision,
                "source": decision.source,
                "score": decision.score,
                "reason": decision.reason,
                "chars_after": decision.chars_after,
                "confidence": decision.confidence,
                "relationships": list(decision.relationships),
                "policy_version": decision.policy_version,
                "content_type": decision.content_type,
            }
            for decision in report.decisions
        ],
    }
    return json.loads(json.dumps(payload))  # normalize tuples/sets to plain JSON types
