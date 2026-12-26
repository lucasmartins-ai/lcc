"""Typed context graph: relationships between blocks as explicit edges.

The previous dependency logic (shared distinctive vocabulary) was a useful heuristic,
not a semantic model. This module represents it explicitly so policy can reason about
*why* two blocks are linked instead of accumulating more regex rules.

Nodes are block ids. Edges are typed::

    SUPPORTS / DEPENDS_ON / QUALIFIES / CONTRADICTS / SUPERSEDES / DUPLICATES / DERIVED_FROM

Construction is deliberately conservative and deterministic today (lexical links +
supersession cues + exact duplicates + negation/qualifier cues); a Jev-assisted pass
can add edges later through :meth:`ContextGraph.add_edge`. Compaction only needs two
operations: ``edges_touching(kept)`` and ``closure(kept_ids)``.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum

RELATIONSHIP_VERSION = "relationships-1.3"
#: A term in more blocks than this is session boilerplate, not a link between two of them.
MAX_TERM_BLOCKS = 64


class EdgeType(StrEnum):
    SUPPORTS = "SUPPORTS"
    QUALIFIES = "QUALIFIES"
    CONTRADICTS = "CONTRADICTS"
    SUPERSEDES = "SUPERSEDES"
    DEPENDS_ON = "DEPENDS_ON"
    DUPLICATES = "DUPLICATES"
    DERIVED_FROM = "DERIVED_FROM"


@dataclass(frozen=True)
class GraphEdge:
    source: str  # dependent / qualifying / newer block
    target: str  # block it relates to
    type: EdgeType
    confidence: float = 0.7
    reason: str = ""


@dataclass
class ContextGraph:
    nodes: set[str] = field(default_factory=set)
    edges: list[GraphEdge] = field(default_factory=list)
    #: Block id -> positions in ``edges``. Kept in step by ``add_edge``; mutating ``edges``
    #: directly bypasses it, so every writer goes through ``add_edge``.
    _touching: dict[str, list[int]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        for pos, edge in enumerate(self.edges):
            self._index(pos, edge)

    def _index(self, pos: int, edge: GraphEdge) -> None:
        self._touching.setdefault(edge.source, []).append(pos)
        if edge.target != edge.source:  # a self-loop is listed once
            self._touching.setdefault(edge.target, []).append(pos)

    def add_edge(self, edge: GraphEdge) -> None:
        self.nodes.add(edge.source)
        self.nodes.add(edge.target)
        self.edges.append(edge)
        self._index(len(self.edges) - 1, edge)

    def edges_touching(self, block_id: str) -> list[GraphEdge]:
        # Insertion order, same as the linear scan it replaced.
        return [self.edges[pos] for pos in self._touching.get(block_id, ())]

    def neighbours_of(self, kept_ids: set[str]) -> dict[str, GraphEdge]:
        """Blocks linked to any kept block, mapped to their strongest edge."""
        out: dict[str, GraphEdge] = {}
        for edge in self.edges:
            if edge.target in kept_ids and edge.source not in kept_ids:
                prev = out.get(edge.source)
                if prev is None or edge.confidence > prev.confidence:
                    out[edge.source] = edge
            elif edge.source in kept_ids and edge.target not in kept_ids:
                prev = out.get(edge.target)
                if prev is None or edge.confidence > prev.confidence:
                    out[edge.target] = edge
        return out

    def closure(self, kept_ids: set[str], *, max_hops: int = 1) -> dict[str, str]:
        """Pull in blocks linked to kept blocks; returns ``{block_id: reason}``."""
        pulled: dict[str, str] = {}
        seen = set(kept_ids)
        frontier = set(kept_ids)
        for _ in range(max(0, max_hops)):
            nxt: dict[str, GraphEdge] = {}
            for edge in self.edges:
                if edge.target in frontier and edge.source not in seen and (
                    edge.source not in nxt or edge.confidence > nxt[edge.source].confidence
                ):
                    nxt[edge.source] = edge
                elif edge.source in frontier and edge.target not in seen and (
                    edge.target not in nxt or edge.confidence > nxt[edge.target].confidence
                ):
                    nxt[edge.target] = edge
            if not nxt:
                break
            frontier = set()
            for block_id, edge in nxt.items():
                if edge.reason:
                    pulled[block_id] = f"{edge.type.value.lower()}:{edge.reason}"
                else:
                    pulled[block_id] = edge.type.value.lower()
                seen.add(block_id)
                frontier.add(block_id)
        return pulled


#: Conversational reversals: a decision changed mid-session rarely says "revised". Shared with
#: the mechanical closure in ``compactor`` so the two passes cannot drift apart. Bare "actually"
#: / "na verdade" are left out, they are filler far more often than reversals.
REVERSAL_CUES = (
    r"scratch that|on second thought|changed (?:my|our) minds?|change of plans?"
    r"|mudei de ideia|mudamos de ideia|pensando melhor|esquece isso|em vez de|ao inv[eé]s de"
)
#: Restatement cues shared with the mechanical closure in ``compactor``, which keeps exactly
#: this set (narrow on purpose: a broad set there protects half the corpus).
SUPERSESSION_CUES = (
    r"revised|revision|superseded|supersedes|corrected|correction|amended|amendment|"
    r"restated|restatement|down from|up from|" + REVERSAL_CUES
)
#: The graph only adds SUPERSEDES edges between blocks that already share a term, so it can
#: afford two extra cues the closure deliberately leaves out.
_SUPERSESSION_CUE_RE = re.compile(
    r"\b(?:" + SUPERSESSION_CUES + r"|deprecated|supersede)\b", re.IGNORECASE
)
_QUALIFIER_RE = re.compile(
    r"\b(except|exception|unless|however|but |although|though|nevertheless|"
    r"for payment|for .* requests?,|normally|generally|in general)\b",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(
    r"\b(not|no\b|never|n't\b|without|forbidden|prohibited|must not|do not|don't|cannot|can't)\b",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)?")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u30a0-\u30ff]+")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]{2,}")
_NON_LATIN_WORD_RE = re.compile(r"[\u0370-\u05ff\u0600-\u077f\u0900-\u0e7f]{3,}")
_STOPWORDS = frozenset(
    {"about", "after", "also", "and", "are", "can", "for", "from", "has", "have", "how",
     "into", "its", "our", "should", "that", "the", "their", "this", "was", "what", "when",
     "where", "which", "who", "why", "with"}
)


def _terms(text: str) -> set[str]:
    # Accent-insensitive, matching the compactor's question terms (``fold_accents``).
    lowered = text.lower()
    if lowered.isascii():
        folded = lowered
    else:
        decomposed = unicodedata.normalize("NFKD", lowered)
        folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    stopwords = _STOPWORDS
    out: set[str] = set()
    for raw in _WORD_RE.findall(folded):
        t = raw.strip("'")
        if len(t) >= 4 and t not in stopwords:
            out.add(t)
    if not text.isascii():
        for match in _CJK_RUN_RE.finditer(text):
            run = match.group(0)
            for i in range(len(run) - 1):
                out.add(run[i : i + 2])
        for match in _HANGUL_RE.finditer(text):
            out.add(match.group(0))
        for match in _NON_LATIN_WORD_RE.finditer(folded):
            out.add(match.group(0))
    return out


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_graph(
    blocks: list[tuple[str, str]],
    question_terms: set[str],
    *,
    min_shared_terms: int = 2,
) -> ContextGraph:
    """Build a deterministic graph from ``[(block_id, text)]``.

    - exact content duplicates -> DUPLICATES
    - >= ``min_shared_terms`` distinctive shared terms -> SUPPORTS (dependency link)
    - supersession cue + >=1 shared term with another block -> SUPERSEDES
    - qualifier cue + shared terms with another block -> QUALIFIES
    - negation cue + shared terms with another block -> CONTRADICTS (conservative:
      a negation sharing vocabulary with kept content must be reviewed, not dropped)
    """
    if min_shared_terms < 1:  # pairs come from shared-term postings: zero shared is no link
        raise ValueError("min_shared_terms must be >= 1")
    graph = ContextGraph()
    for block_id, _ in blocks:
        graph.nodes.add(block_id)
    # Duplicates (exact bytes): link later copies to the first.
    seen_text: dict[str, str] = {}
    for bid, txt in blocks:
        h = _sha(txt)
        if h in seen_text:
            graph.add_edge(GraphEdge(source=bid, target=seen_text[h],
                                     type=EdgeType.DUPLICATES, confidence=1.0,
                                     reason="identical_bytes"))
        else:
            seen_text[h] = bid
    # Distinctive terms (not question terms, not corpus-wide boilerplate). The absolute cap
    # keeps the graph linear: a term in k blocks links k*k/2 pairs, so with only the relative
    # ceiling a long session's SUPPORTS edges grew with the square of its blocks (4,604 blocks
    # of a real 60 MB session -> 2.9M edges, ~15 s per build). Below 2*MAX_TERM_BLOCKS blocks
    # the relative ceiling is the smaller one, so short inputs are unchanged.
    ceiling = min(max(2, len(blocks) // 2), MAX_TERM_BLOCKS)
    occurrences: dict[str, set[str]] = {}
    for bid, txt in blocks:
        for t in _terms(txt):
            if t not in question_terms:
                occurrences.setdefault(t, set()).add(bid)
    distinctive = {t: bids for t, bids in occurrences.items() if 1 < len(bids) <= ceiling}
    dterms: dict[str, set[str]] = {bid: set() for bid, _ in blocks}
    for term, bids in distinctive.items():
        for bid in bids:
            dterms[bid].add(term)
    # Shared-term counts per block pair, from the postings instead of every pair: same edges,
    # same order as the pairwise scan, at a cost bounded by sum(df^2) <= ceiling * postings.
    order = {bid: pos for pos, bid in enumerate(dterms)}
    postings = {t: sorted(order[b] for b in bids) for t, bids in distinctive.items()}
    ordered = list(dterms)
    shared: list[Counter[int]] = []
    for pos, bid in enumerate(ordered):
        counts: Counter[int] = Counter()
        for t in dterms[bid]:
            counts.update(postings[t])
        del counts[pos]
        shared.append(counts)
    for i, a in enumerate(ordered):
        for j in sorted(j for j, n in shared[i].items() if j > i and n >= min_shared_terms):
            b = ordered[j]
            reason = ",".join(sorted(dterms[a] & dterms[b])[:3])
            graph.add_edge(GraphEdge(source=b, target=a, type=EdgeType.SUPPORTS,
                                     confidence=0.6, reason=f"link_terms:{reason}"))

    def first_sharing(bid: str, at_least: int) -> tuple[str, str] | None:
        # The earliest other block sharing >= at_least terms, as the scan in block order found.
        hits = [j for j, n in shared[order[bid]].items() if n >= at_least]
        if not hits:
            return None
        other = ordered[min(hits)]
        return other, ",".join(sorted(dterms[bid] & dterms[other])[:3])

    # Supersession / qualifier / contradiction passes (one shared term suffices: a
    # restatement names the same metric in different words).
    for bid, txt in blocks:
        if _SUPERSESSION_CUE_RE.search(txt):
            if hit := first_sharing(bid, 1):
                graph.add_edge(GraphEdge(
                    source=bid, target=hit[0], type=EdgeType.SUPERSEDES,
                    confidence=0.75, reason=f"supersedes_value:{hit[1]}"))
        elif _QUALIFIER_RE.search(txt):
            if len(txt) >= 80 and (hit := first_sharing(bid, 2)):
                graph.add_edge(GraphEdge(
                    source=bid, target=hit[0], type=EdgeType.QUALIFIES,
                    confidence=0.7, reason=f"qualifies:{hit[1]}"))
        elif _NEGATION_RE.search(txt) and (hit := first_sharing(bid, min_shared_terms)):
            graph.add_edge(GraphEdge(
                source=bid, target=hit[0], type=EdgeType.CONTRADICTS,
                confidence=0.6, reason=f"negation_shares:{hit[1]}"))
    return graph
