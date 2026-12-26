"""Unit tests for deterministic block segmentation (ADR 0013)."""

from __future__ import annotations

from lcc.relevance import BLOCK_ID_RE, gaps_between, reconstruct, split_blocks


def test_segmentation_is_byte_exact():
    text = "First paragraph.\n\nSecond paragraph with more text.\n\n\nThird.\n"
    blocks = split_blocks(text)
    assert reconstruct(text, blocks, gaps_between(text, blocks)) == text


def test_block_ids_are_content_addressed_and_deterministic():
    text = "alpha alpha alpha alpha alpha alpha alpha alpha alpha alpha alpha alpha\n\nbeta beta beta beta beta beta beta beta beta beta beta beta\n"
    blocks = split_blocks(text)
    assert [b.index for b in blocks] == [1, 2]
    assert all(BLOCK_ID_RE.match(b.id) for b in blocks)
    assert blocks[0].id != blocks[1].id
    assert [b.id for b in split_blocks(text)] == [b.id for b in blocks]


def test_fenced_code_stays_whole():
    text = (
        "Intro paragraph that is long enough to stand as its own atomic block here.\n\n"
        "```\ncode line\n\nstill code after a blank line inside the fence\n```\n\n"
        "Outro paragraph that is long enough to be its own atomic block too, yes.\n"
    )
    blocks = split_blocks(text)
    code_blocks = [b for b in blocks if "code line" in b.text]
    assert len(code_blocks) == 1
    assert "still code after a blank line" in code_blocks[0].text
    assert reconstruct(text, blocks, gaps_between(text, blocks)) == text


def test_short_blocks_are_protected():
    text = "# Heading\n\n" + ("Long paragraph sentence. " * 6) + "\n"
    blocks = split_blocks(text)
    assert blocks[0].protected
    assert blocks[0].protected_reason == "short_block"
    assert not blocks[1].protected


def test_oversize_blocks_split_at_line_boundaries():
    line = "0123456789" * 12 + "\n"
    text = line * 120
    blocks = split_blocks(text, max_block_chars=6000)
    assert len(blocks) >= 2
    assert all(len(b.text) <= 6100 for b in blocks)
    assert reconstruct(text, blocks, gaps_between(text, blocks)) == text


def test_numbered_source_splits_at_numbered_blank_lines_and_reconstructs():
    lines = ["1|import os", "2|"]
    for i in range(4):
        base = 3 + i * 5
        lines.extend(
            [
                f"{base}|def fn_{i}(request_value):",
                f"{base + 1}|    computed_value = request_value + {i}",
                f"{base + 2}|    return computed_value",
                f"{base + 3}|",
                f"{base + 4}|",
            ]
        )
    text = "\n".join(lines) + "\n"
    blocks = split_blocks(text)
    assert len(blocks) == 5
    assert blocks[0].protected is True
    assert not any(b.protected for b in blocks[1:])
    assert reconstruct(text, blocks, gaps_between(text, blocks)) == text
    assert not "".join(gaps_between(text, blocks)).strip()

    arrow_text = text.replace("|", "→")
    arrow_blocks = split_blocks(arrow_text)
    assert len(arrow_blocks) == 5
    assert reconstruct(arrow_text, arrow_blocks, gaps_between(arrow_text, arrow_blocks)) == arrow_text


def test_section_banners_split_plain_spans_without_splitting_markdown_rules():
    text = (
        "===== test session starts =====\n"
        "collected 1 item\n"
        "_____ test_order _____\n"
        "assert 'pending' == 'paid'\n"
        "----- Captured stdout call -----\n"
        "INFO step 1\n"
    )
    blocks = split_blocks(text)
    assert len(blocks) == 3
    assert blocks[0].text.startswith("===== test session starts =====")
    assert blocks[1].text.startswith("_____ test_order _____")
    assert blocks[2].text.startswith("----- Captured stdout call -----")
    assert reconstruct(text, blocks, gaps_between(text, blocks)) == text

    md = (
        "Heading line\n---\nBody paragraph.\n\n"
        "| col a | col b |\n|---|---|\n| 1 | 2 |\n"
    )
    md_blocks = split_blocks(md)
    assert len(md_blocks) == 2


def test_dense_record_dumps_chunk_boundedly_and_fences_stay_whole():
    git_lines = "\n".join(
        f"{i:07x} 2026-08-{(i % 28) + 1:02d} fix(core): adjust worker batch {i} handling"
        for i in range(30)
    )
    npm_lines = "\n".join(
        f"{i} verbose pkg step {i} resolved /usr/local/lib/node_modules/pkg-{i}"
        for i in range(30)
    )
    info_lines = "\n".join(
        f"INFO app.worker processed job {i:03d} in region-east with payload bytes"
        for i in range(30)
    )
    for dump in (git_lines, npm_lines, info_lines):
        blocks = split_blocks(dump)
        assert len(blocks) >= 3
        assert all(len(b.text) <= 600 for b in blocks)
        assert reconstruct(dump, blocks, gaps_between(dump, blocks)) == dump

    fenced = "```log\n" + info_lines + "\n```\n"
    fenced_blocks = split_blocks(fenced)
    assert len(fenced_blocks) == 1


def test_script_aware_short_block_floor():
    cjk_sentence = "月面仓库使用备份主机 DB-ZH-42，延迟低于 90 毫秒，状态正常。"
    ar_sentence = "مضيف النسخ الاحتياطي لمستودع القمر هو DB-AR-19 بزمن استجابة منخفض."
    short_cjk = "# 概要"
    short_ar = "ملخص"
    blocks = split_blocks(f"{short_cjk}\n\n{cjk_sentence}\n\n{short_ar}\n\n{ar_sentence}")
    assert [b.protected for b in blocks] == [True, False, True, False]
