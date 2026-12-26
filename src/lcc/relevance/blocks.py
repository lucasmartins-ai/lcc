"""Deterministic block segmentation for opt-in relevance compaction (ADR 0013).

Blocks are atomic slices of the source text identified by content-addressed ids
(``blk_0001_<12 hex>``). Segmentation never rewrites source bytes: every input character
belongs either to a block or to a gap between blocks, and blocks/gaps are emitted in order,
so kept regions can be re-emitted byte-for-byte.

Segmentation is local-only and deterministic: no model calls, no network access, no
tokenizer downloads. Fenced code runs (``` / ~~~) are kept intact as single segments;
everything else splits on blank lines. Oversized segments are split further at line
boundaries so a single huge dump can still be partially pruned.

Lines end at ``\n``, ``\r\n`` or a lone ``\r`` (universal newlines, as editors and ``open()``
count them); other Unicode separators such as U+2028 or a form feed are characters inside a
line. A leading byte-order mark does not hide a code fence on the first line.
"""

from __future__ import annotations

import bisect
import hashlib
import re
from dataclasses import dataclass

#: Index is zero-padded to four digits and grows past 9999 on very large inputs.
BLOCK_ID_RE = re.compile(r"^blk_[0-9]{4,}_[0-9a-f]{12}$")
_FENCE_OPEN_RE = re.compile(r"^\ufeff?(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})")
_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")
_NUMBERED_LINE_RE = re.compile(r"^[ \t]*\d+(?:\||→)")
_NUMBERED_BLANK_RE = re.compile(r"^[ \t]*\d+(?:\||→)[ \t]*(?:\r\n|\r|\n)?$")
_SECTION_BANNER_RE = re.compile(
    r"^[ \t]*(?:={5,}|-{5,}|_{5,})[^\r\n]*(?:={5,}|-{5,}|_{5,})[ \t]*$"
)
_RECORD_CHUNK_CHARS = 500
_RECORD_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\S+:\d+:"),
    re.compile(r"^[0-9a-f]{7,40}\s+\S"),
    re.compile(
        r"^(?:\d+\s+(?:silly|verbose|info|http|warn|error|notice|timing)\b"
        r"|(?:INFO|DEBUG|WARN|WARNING|ERROR|TRACE|FATAL|CRITICAL)\b"
        r"|\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2})"
    ),
)
DEFAULT_MIN_BLOCK_CHARS = 80
DEFAULT_MAX_BLOCK_CHARS = 6000


def _effective_block_chars(text: str) -> int:
    """Information-density-adjusted length so CJK/RTL prose clears the short-block floor."""
    if text.isascii():
        return len(text)
    total = 0
    for ch in text:
        cp = ord(ch)
        if 0x3000 <= cp <= 0x9FFF or 0xAC00 <= cp <= 0xD7AF or 0xF900 <= cp <= 0xFAFF:
            total += 4
        elif (
            0x0590 <= cp <= 0x06FF
            or 0x0750 <= cp <= 0x077F
            or 0x0900 <= cp <= 0x097F
            or 0x0E00 <= cp <= 0x0E7F
        ):
            total += 2
        else:
            total += 1
    return total


@dataclass(frozen=True)
class TextBlock:
    """One atomic source slice with provenance and protection state."""

    id: str
    index: int
    text: str
    character_start: int
    character_end: int
    line_start: int
    line_end: int
    protected: bool = False
    protected_reason: str | None = None


def block_id(index: int, text: str) -> str:
    """Content-addressed block id mirroring the inspection chunk id convention."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"blk_{index:04d}_{digest}"


def _split_lines(text: str) -> list[tuple[int, int]]:
    """Return ``(start, end)`` offsets for every line, end exclusive, terminator included.

    Only ``\n``, ``\r\n`` and ``\r`` end a line (``str.splitlines`` would also split on
    U+2028, form feeds and other separators, which disagrees with every editor's line count).
    """
    return [match.span() for match in _LINE_RE.finditer(text) if match.end() > match.start()]


def _is_blank(line: str) -> bool:
    return line.strip() == ""


def _atomic_span_ranges(text: str, lines: list[tuple[int, int]]) -> list[tuple[int, int, bool]]:
    """Return ``(start_line_idx, end_line_idx, is_fenced)`` for each atomic span."""
    ranges: list[tuple[int, int, bool]] = []
    i = 0
    n = len(lines)
    while i < n:
        line_text = text[lines[i][0] : lines[i][1]]
        if _is_blank(line_text):
            i += 1
            continue
        fence = _FENCE_OPEN_RE.match(line_text.rstrip("\r\n"))
        if fence:
            fence_marker = fence.group("fence")
            fence_char = fence_marker[0]
            j = i + 1
            closed = None
            closing_re = re.compile(
                rf"^[ \t]*{re.escape(fence_char)}{{{len(fence_marker)},}}[ \t]*$"
            )
            while j < n:
                inner = text[lines[j][0] : lines[j][1]].rstrip("\r\n")
                if closing_re.match(inner):
                    closed = j
                    break
                j += 1
            end_line = closed if closed is not None else n - 1
            ranges.append((i, end_line + 1, True))
            i = end_line + 1
            continue
        # Plain paragraph: consume lines until a blank line or a fence opener.
        j = i + 1
        while j < n:
            inner = text[lines[j][0] : lines[j][1]]
            if _is_blank(inner):
                break
            if _FENCE_OPEN_RE.match(inner.rstrip("\r\n")):
                break
            j += 1
        ranges.append((i, j, False))
        i = j
    return ranges


def _atomic_spans(text: str) -> list[tuple[int, int]]:
    """Split text into atomic spans: fenced code runs stay whole, plain text splits on blanks."""
    lines = _split_lines(text)
    return [(lines[s][0], lines[e - 1][1]) for s, e, _ in _atomic_span_ranges(text, lines)]


def _split_numbered_lines(
    text: str, lines: list[tuple[int, int]], start_idx: int, end_idx: int
) -> list[tuple[int, int]] | None:
    """Split line-numbered source listings at numbered blank lines, or return ``None``."""
    n_lines = end_idx - start_idx
    if n_lines < 5:
        return None
    numbered = 0
    is_num_blank: list[bool] = []
    for k in range(start_idx, end_idx):
        line_str = text[lines[k][0] : lines[k][1]]
        if _NUMBERED_LINE_RE.match(line_str):
            numbered += 1
        is_num_blank.append(bool(_NUMBERED_BLANK_RE.match(line_str)))
    if numbered * 10 < n_lines * 8 or not any(is_num_blank):
        return None
    last_nonblank = max((i for i, blank in enumerate(is_num_blank) if not blank), default=-1)
    if last_nonblank == -1:
        return None
    sub_ranges: list[tuple[int, int]] = []
    cur_start = 0
    has_nonblank = False
    i = 0
    while i < n_lines:
        if not is_num_blank[i]:
            has_nonblank = True
            i += 1
            continue
        j = i + 1
        while j < n_lines and is_num_blank[j]:
            j += 1
        # Keep leading/trailing numbered blanks attached so no standalone blank-marker block forms.
        if has_nonblank and j <= last_nonblank:
            sub_ranges.append((start_idx + cur_start, start_idx + j))
            cur_start = j
            has_nonblank = False
        i = j
    if cur_start < n_lines:
        sub_ranges.append((start_idx + cur_start, end_idx))
    return sub_ranges


def _split_section_banners(
    text: str, lines: list[tuple[int, int]], start_idx: int, end_idx: int
) -> list[tuple[int, int]]:
    """Split plain spans right before test/build section banners."""
    sub_ranges: list[tuple[int, int]] = []
    cur_start = start_idx
    for k in range(start_idx + 1, end_idx):
        line_stripped = text[lines[k][0] : lines[k][1]].rstrip("\r\n")
        if _SECTION_BANNER_RE.match(line_stripped):
            sub_ranges.append((cur_start, k))
            cur_start = k
    sub_ranges.append((cur_start, end_idx))
    return sub_ranges


def _record_chunk_limit(
    text: str,
    lines: list[tuple[int, int]],
    start_idx: int,
    end_idx: int,
    min_block_chars: int,
    max_block_chars: int,
) -> int:
    """Use bounded chunks for dense line-oriented record dumps (logs, grep, git oneline)."""
    n_lines = end_idx - start_idx
    span_len = lines[end_idx - 1][1] - lines[start_idx][0]
    if n_lines < 15 or span_len <= max(min_block_chars * 2, 600):
        return max_block_chars
    sub_lines = [text[lines[k][0] : lines[k][1]] for k in range(start_idx, end_idx)]
    for pattern in _RECORD_PATTERNS:
        hits = sum(1 for ln in sub_lines if pattern.match(ln))
        if hits * 10 >= n_lines * 7:
            return min(max_block_chars, max(_RECORD_CHUNK_CHARS, min_block_chars * 2))
    return max_block_chars


def _split_oversized(text: str, start: int, end: int, max_chars: int) -> list[tuple[int, int]]:
    """Split ``[start, end)`` at line boundaries into pieces of at most ``max_chars``."""
    pieces: list[tuple[int, int]] = []
    cursor = start
    while cursor < end:
        window_end = min(cursor + max_chars, end)
        if window_end < end:
            floor = cursor + max_chars // 2
            newline = max(
                text.rfind("\n", floor, window_end), text.rfind("\r", floor, window_end)
            )
            if newline != -1:
                window_end = newline + 1
            if text[window_end - 1] == "\r" and window_end < end and text[window_end] == "\n":
                window_end += 1  # never separate the two halves of a CRLF
        pieces.append((cursor, window_end))
        cursor = window_end
    # Merge a tiny trailing piece back into its predecessor.
    if len(pieces) >= 2:
        last_start, last_end = pieces[-1]
        if last_end - last_start < DEFAULT_MIN_BLOCK_CHARS:
            prev_start, _ = pieces[-2]
            pieces = pieces[:-2] + [(prev_start, last_end)]
    return pieces


def _line_numbers(
    line_starts: list[int], text: str, character_start: int, character_end: int
) -> tuple[int, int]:
    """1-based first and last line of ``[start, end)``; a trailing terminator is not a line."""
    last = character_end - 1
    while last > character_start and text[last] in "\r\n":
        last -= 1
    line_start = bisect.bisect_right(line_starts, character_start)
    line_end = bisect.bisect_right(line_starts, max(character_start, last))
    return line_start, line_end


def split_blocks(
    text: str,
    *,
    min_block_chars: int = DEFAULT_MIN_BLOCK_CHARS,
    max_block_chars: int = DEFAULT_MAX_BLOCK_CHARS,
) -> list[TextBlock]:
    """Split ``text`` into deterministic, content-addressed blocks.

    Blocks shorter than ``min_block_chars`` (density-adjusted for non-Latin scripts) are
    marked protected with reason ``short_block`` (callers keep them without spending a model
    call). Fenced code runs are never split unless they exceed ``max_block_chars``, in which
    case they split at line boundaries like any other oversized segment.
    """
    lines = _split_lines(text)
    spans: list[tuple[int, int]] = []
    for start_idx, end_idx, is_fenced in _atomic_span_ranges(text, lines):
        if is_fenced:
            sub_ranges = [(start_idx, end_idx)]
        else:
            numbered = _split_numbered_lines(text, lines, start_idx, end_idx)
            sub_ranges = (
                numbered
                if numbered is not None
                else _split_section_banners(text, lines, start_idx, end_idx)
            )
        for s_idx, e_idx in sub_ranges:
            sub_start = lines[s_idx][0]
            sub_end = lines[e_idx - 1][1]
            limit = (
                max_block_chars
                if is_fenced
                else _record_chunk_limit(
                    text, lines, s_idx, e_idx, min_block_chars, max_block_chars
                )
            )
            if sub_end - sub_start <= limit:
                spans.append((sub_start, sub_end))
            else:
                spans.extend(_split_oversized(text, sub_start, sub_end, limit))

    line_starts = [line_start for line_start, _ in lines] or [0]
    blocks: list[TextBlock] = []
    for index, (start, end) in enumerate(spans, start=1):
        chunk = text[start:end]
        line_start, line_end = _line_numbers(line_starts, text, start, end)
        protected = _effective_block_chars(chunk) < min_block_chars
        blocks.append(
            TextBlock(
                id=block_id(index, chunk),
                index=index,
                text=chunk,
                character_start=start,
                character_end=end,
                line_start=line_start,
                line_end=line_end,
                protected=protected,
                protected_reason="short_block" if protected else None,
            )
        )
    return blocks


def gaps_between(text: str, blocks: list[TextBlock]) -> list[str]:
    """Return the verbatim gap before each block plus the trailing gap.

    ``gaps[i]`` is the text between block ``i-1`` (or the start of the text for ``i == 0``)
    and block ``i``. ``gaps[-1]`` is the text after the last block. Concatenating
    ``gap[i] + block[i].text`` for all blocks followed by ``gaps[-1]`` reproduces the
    original text exactly.
    """
    gaps: list[str] = []
    cursor = 0
    for block in blocks:
        gaps.append(text[cursor : block.character_start])
        cursor = block.character_end
    gaps.append(text[cursor:])
    return gaps


def reconstruct(text: str, blocks: list[TextBlock], gaps: list[str]) -> str:
    """Rebuild the exact original text from blocks and gaps (byte-for-byte)."""
    out: list[str] = []
    for block, gap in zip(blocks, gaps[:-1], strict=False):
        out.append(gap)
        out.append(block.text)
    out.append(gaps[-1])
    return "".join(out)
