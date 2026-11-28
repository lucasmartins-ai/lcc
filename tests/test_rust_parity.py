"""Exact parity tests between the Rust `lcc-rs` accelerator/CLI and pure Python LCC."""

from __future__ import annotations

import json
import random
import subprocess
import unicodedata
from pathlib import Path

import pytest

from edge_corpus import SPECIAL_INPUTS, edge_documents
from lcc import __version__, _rust_accel
from lcc.cleaning import deduplicate as dedup_mod
from lcc.cleaning.deduplicate import deduplicate_paragraphs
from lcc.pipeline import OptimizationRequest, optimize
from lcc.relevance import specialist as sp
from lcc.relevance.blocks import split_blocks
from lcc.relevance.transcript import parse_transcript
from specialist_synthetic import GOAL, synthetic_payload

ROOT = Path(__file__).resolve().parents[1]
BENCH_CASES_DIR = ROOT / "benchmarks" / "cases"
V3_FIXTURE = ROOT / "tests" / "fixtures" / "specialist" / "v3_parity.json"

pytestmark = pytest.mark.skipif(
    not _rust_accel.is_available(),
    reason="Rust release library liblcc_rs is not built",
)


def _run_py_and_rs(monkeypatch: pytest.MonkeyPatch, fn):
    monkeypatch.setenv("LCC_DISABLE_RUST", "1")
    py_res = fn()
    monkeypatch.delenv("LCC_DISABLE_RUST", raising=False)
    assert _rust_accel.is_available()
    rs_res = fn()
    return py_res, rs_res


# --- availability & kill-switch ---------------------------------------------------------


def test_kill_switch_disables_rust_dynamically(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _rust_accel.is_available() is True
    monkeypatch.setenv("LCC_DISABLE_RUST", "1")
    assert _rust_accel.is_available() is False
    assert _rust_accel.deduplicate_paragraphs("a\n\na", True, 0.95, 40, 12_000_000) is None
    assert _rust_accel.specialist_raw([[0.0] * 50], expected_sha256=sp.MODEL_SHA256) is None
    monkeypatch.delenv("LCC_DISABLE_RUST", raising=False)
    assert _rust_accel.is_available() is True


def test_model_sha256_verification_and_mutated_judge_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _rust_accel.embedded_model_sha256() == sp.MODEL_SHA256
    # Wrong SHA-256 must refuse Rust model acceleration cleanly
    assert _rust_accel.specialist_raw([[0.0] * 50], expected_sha256="0" * 64) is None
    assert (
        _rust_accel.specialist_score_and_floor(
            GOAL, ["hello"], [sp.BlockMeta()], expected_sha256="0" * 64
        )
        is None
    )

    # Mutating alpha / k_goal / k_err / bonus on a loaded judge must not be silently ignored
    sp.load_judge.cache_clear()
    try:
        texts, meta = _rendered_blocks(synthetic_payload(seed=5, turns=4))
        judge = sp.load_judge()
        for attr, new_val in (("alpha", 0.0), ("k_goal", 0), ("k_err", 0), ("bonus", 10.0)):
            monkeypatch.setattr(judge, attr, new_val)
            monkeypatch.setenv("LCC_DISABLE_RUST", "1")
            py_scores, py_floor = judge.score_and_floor(GOAL, texts, meta)
            monkeypatch.delenv("LCC_DISABLE_RUST", raising=False)
            rs_scores, rs_floor = judge.score_and_floor(GOAL, texts, meta)
            assert rs_floor == py_floor, f"floor mismatch after mutating {attr}"
            assert max(abs(a - b) for a, b in zip(py_scores, rs_scores, strict=True)) <= 1e-9
    finally:
        sp.load_judge.cache_clear()


def test_malformed_wire_payload_rejected_without_oom() -> None:
    import ctypes
    import struct

    lib = _rust_accel._get_lib()
    assert lib is not None
    # 8-byte buffer: goal_len=0, n_blocks=0xFFFFFFFF
    malformed = struct.pack("<II", 0, 0xFFFF_FFFF)
    out_scores = (ctypes.c_double * 1)()
    out_floor = (ctypes.c_uint8 * 1)()
    rc1 = lib.lcc_rs_specialist_score_and_floor(
        malformed, len(malformed), out_scores, out_floor, 1
    )
    assert rc1 != 0
    rc2 = lib.lcc_rs_specialist_score_and_floor(
        malformed, len(malformed), out_scores, out_floor, 0xFFFF_FFFF
    )
    assert rc2 != 0


def test_dedup_extreme_budget_and_min_chars_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    text = (
        "The quick brown fox jumps over the lazy dog near the river bank.\n\n"
        "The quick brown fox jumps over the lazy dog near the river banks."
    )
    # Negative / i64::MIN / out-of-range budgets must never wrap positive
    for budget in (-(1 << 63), -1, -(1 << 100), 1 << 100):
        monkeypatch.setattr(dedup_mod, "NEAR_DUP_CHAR_BUDGET", budget)
        py_res, rs_res = _run_py_and_rs(monkeypatch, lambda: deduplicate_paragraphs(text))
        assert rs_res == py_res, f"mismatch for budget={budget}"

    # min_near_dup_chars >= 2**64 must not wrap in c_size_t; falls back cleanly to Python
    huge_min = 1 << 64
    assert _rust_accel.deduplicate_paragraphs(text, True, 0.95, huge_min, 12_000_000) is None
    py_res, rs_res = _run_py_and_rs(
        monkeypatch, lambda: deduplicate_paragraphs(text, min_near_dup_chars=huge_min)
    )
    assert rs_res == py_res
    assert rs_res.metrics.near_duplicates_removed == 0
    assert rs_res.metrics.paragraphs_after == 2


# --- deduplicate_paragraphs parity ------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "text", "near", "threshold", "min_chars"),
    [
        ("empty", "", True, 0.95, 40),
        ("whitespace_only", "   \n\t\n\u3000\n", True, 0.95, 40),
        ("exact_simple", "Alpha.\n\nBeta.\n\nAlpha.", False, 0.95, 40),
        ("crlf_and_cr", "Para A.\r\n\r\nPara A.\r\rPara B.\r\n", True, 0.95, 40),
        (
            "nfc_vs_nfd",
            f"{unicodedata.normalize('NFD', 'O relatório de exportação está pronto para revisão.')}\n\n"
            "O relatório de exportação está pronto para revisão.",
            True,
            0.95,
            40,
        ),
        (
            "unicode_whitespace_collapse",
            "Hello\u00a0\u3000world\x1cnow.\n\nHello world now.",
            False,
            0.95,
            40,
        ),
        (
            "fenced_code_and_tables",
            "Intro paragraph.\n\n"
            "```python\ndef f():\n    return 1\n\n    # same\n\ndef g():\n    return 1\n```\n\n"
            "| col a | col b |\n|---|---|\n| 1 | 2 |\n\n"
            "Intro   paragraph.",
            True,
            0.95,
            40,
        ),
        (
            "nested_tilde_fence",
            "~~~~markdown\n```py\nx = 1\n\nx = 1\n```\n~~~~\n\nEnd.",
            True,
            0.95,
            40,
        ),
        (
            "autojunk_long_near_dups",
            ("a" * 210 + " quarterly report version one alpha.\n\n")
            + ("a" * 210 + " quarterly report version one alphb.\n\n")
            + ("a" * 210 + " completely distinct ending sentence!"),
            True,
            0.95,
            40,
        ),
        (
            "leading_indent_preserved",
            "items:\n  - a\n\n    nested: true\n    deeper:\n      - b",
            True,
            0.95,
            40,
        ),
        (
            "near_dup_unicode_case",
            "Café résumé naïve details across the entire regional report alpha.\n\n"
            "CAFÉ RÉSUMÉ NAÏVE details across the entire regional report alpha!\n\n"
            "Unrelated short line.",
            True,
            0.90,
            40,
        ),
    ],
)
def test_dedup_edge_cases_parity(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    text: str,
    near: bool,
    threshold: float,
    min_chars: int,
) -> None:
    py_res, rs_res = _run_py_and_rs(
        monkeypatch,
        lambda: deduplicate_paragraphs(
            text,
            remove_near_duplicates=near,
            similarity_threshold=threshold,
            min_near_dup_chars=min_chars,
        ),
    )
    assert rs_res == py_res, f"mismatch on {name}"


def test_dedup_budget_exhaustion_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(42)
    paras = [
        f"Region {i:03d}: " + "".join(rng.choice("abcdef ") for _ in range(55)) for i in range(60)
    ]
    text = "\n\n".join(paras)

    for budget in (0, 500, 5_000, 50_000):
        monkeypatch.setattr(dedup_mod, "NEAR_DUP_CHAR_BUDGET", budget)
        py_res, rs_res = _run_py_and_rs(monkeypatch, lambda: deduplicate_paragraphs(text))
        assert rs_res == py_res, f"budget={budget} mismatch"


def test_dedup_edge_corpus_and_bench_cases_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    docs = [(f"special_{i}", t) for i, t in enumerate(SPECIAL_INPUTS)] + [
        (f"seed_{s}", t) for s, t in edge_documents(30)
    ]
    for case_dir in sorted(BENCH_CASES_DIR.iterdir()):
        inp = case_dir / "input.txt"
        if inp.is_file():
            docs.append((f"bench_{case_dir.name}", inp.read_text(encoding="utf-8")))

    for name, doc in docs:
        py_res, rs_res = _run_py_and_rs(monkeypatch, lambda d=doc: deduplicate_paragraphs(d))
        assert rs_res == py_res, f"dedup parity mismatch on {name}"


def test_dedup_lone_surrogate_falls_back_cleanly() -> None:
    surrogate = json.loads('"para one \\ud800\\n\\npara one \\ud800"')
    res = deduplicate_paragraphs(surrogate, remove_near_duplicates=False)
    assert res.metrics.duplicates_removed == 1


# --- specialist-v3 parity ---------------------------------------------------------------


def _rendered_blocks(payload):
    text, segs = sp.render_transcript(parse_transcript(payload))
    blocks = split_blocks(text)
    meta = sp.meta_for_blocks([(b.character_start, b.character_end) for b in blocks], segs)
    return [b.text for b in blocks], meta


@pytest.mark.parametrize(("seed", "turns"), [(5, 15), (5, 56)])
def test_specialist_synthetic_transcripts_parity(
    monkeypatch: pytest.MonkeyPatch, seed: int, turns: int
) -> None:
    texts, meta = _rendered_blocks(synthetic_payload(seed=seed, turns=turns))
    judge = sp.load_judge()

    py_rows, rs_rows = _run_py_and_rs(monkeypatch, lambda: sp.featurize(GOAL, texts, meta))
    assert len(rs_rows) == len(py_rows)
    max_feat_delta = max(
        abs(a - b) for r_py, r_rs in zip(py_rows, rs_rows, strict=True) for a, b in zip(r_py, r_rs, strict=True)
    )
    assert max_feat_delta <= 1e-6, f"max feature delta {max_feat_delta}"

    py_raw, rs_raw = _run_py_and_rs(monkeypatch, lambda: judge.raw(py_rows))
    max_raw_delta = max(abs(a - b) for a, b in zip(py_raw, rs_raw, strict=True))
    assert max_raw_delta <= 1e-9, f"max raw delta {max_raw_delta}"

    (py_scores, py_floor), (rs_scores, rs_floor) = _run_py_and_rs(
        monkeypatch, lambda: judge.score_and_floor(GOAL, texts, meta)
    )
    assert rs_floor == py_floor
    max_score_delta = max(abs(a - b) for a, b in zip(py_scores, rs_scores, strict=True))
    assert max_score_delta <= 1e-9, f"max score delta {max_score_delta}"

    py_rank = sorted(range(len(texts)), key=lambda i: (py_scores[i], i))
    rs_rank = sorted(range(len(texts)), key=lambda i: (rs_scores[i], i))
    assert rs_rank == py_rank


def test_specialist_v3_fixture_and_judge_bench_cases_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = json.loads(V3_FIXTURE.read_text(encoding="utf-8"))
    judge = sp.load_judge()
    for case in fixture["cases"]:
        texts, meta = _rendered_blocks(synthetic_payload(seed=case["seed"], turns=case["turns"]))
        (py_scores, py_floor), (rs_scores, rs_floor) = _run_py_and_rs(
            monkeypatch, lambda g=case["goal"], t=texts, m=meta: judge.score_and_floor(g, t, m)
        )
        assert rs_floor == py_floor
        assert max(abs(a - b) for a, b in zip(py_scores, rs_scores, strict=True)) <= 1e-9

    # Also test all 9 edge_cases + 5 extra_edge_cases from benchmarks/run_judge_bench.py
    from benchmarks.run_judge_bench import edge_cases, extra_edge_cases

    for case in edge_cases() + extra_edge_cases():
        texts, meta = _rendered_blocks(case["payload"])
        (py_scores, py_floor), (rs_scores, rs_floor) = _run_py_and_rs(
            monkeypatch, lambda g=case["goal"], t=texts, m=meta: judge.score_and_floor(g, t, m)
        )
        assert rs_floor == py_floor, f"floor mismatch on {case['id']}"
        max_delta = max(abs(a - b) for a, b in zip(py_scores, rs_scores, strict=True))
        assert max_delta <= 1e-9, f"score delta {max_delta} on {case['id']}"
        py_rank = sorted(range(len(texts)), key=lambda i: (py_scores[i], i))
        rs_rank = sorted(range(len(texts)), key=lambda i: (rs_scores[i], i))
        assert rs_rank == py_rank, f"rank mismatch on {case['id']}"


def test_specialist_edge_inputs_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    judge = sp.load_judge()
    # Empty
    assert judge.score_and_floor(GOAL, [], []) == ([], [])
    # Single block with default (None) metadata & non-ASCII text
    texts = ["O limite de upload é 25 MB por arquivo, exceto contas gratuitas (10 MB)."]
    meta = [sp.BlockMeta()]
    (py_s, py_f), (rs_s, rs_f) = _run_py_and_rs(
        monkeypatch, lambda: judge.score_and_floor("qual é o limite?", texts, meta)
    )
    assert rs_f == py_f
    assert abs(rs_s[0] - py_s[0]) <= 1e-9

    # Mismatched meta length still raises ValueError
    with pytest.raises(ValueError, match="one BlockMeta per block"):
        judge.score_and_floor(GOAL, texts, [])


# --- standalone lcc-rs CLI binary parity ------------------------------------------------


def test_cli_version() -> None:
    bin_path = _rust_accel.binary_path()
    assert bin_path is not None
    proc = subprocess.run([str(bin_path), "--version"], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == f"lcc-rs {__version__}"


def test_cli_dedupe_json_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    bin_path = _rust_accel.binary_path()
    assert bin_path is not None
    text = (
        "The quick brown fox jumps over the lazy dog near the river bank.\n\n"
        "The quick brown fox jumps over the lazy dog near the river banks.\n\n"
        "Distinct paragraph."
    )
    monkeypatch.setenv("LCC_DISABLE_RUST", "1")
    expected = deduplicate_paragraphs(text)
    proc = subprocess.run(
        [str(bin_path), "dedupe"],
        input=json.dumps({"text": text}),
        capture_output=True,
        text=True,
        check=True,
    )
    got = json.loads(proc.stdout)
    assert got["text"] == expected.text
    assert got["metrics"]["paragraphs_before"] == expected.metrics.paragraphs_before
    assert got["metrics"]["paragraphs_after"] == expected.metrics.paragraphs_after
    assert got["metrics"]["duplicates_removed"] == expected.metrics.duplicates_removed
    assert got["metrics"]["near_duplicates_removed"] == expected.metrics.near_duplicates_removed
    assert got["near_duplicate_budget_exhausted"] == expected.near_duplicate_budget_exhausted


def test_cli_score_specialist_json_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    bin_path = _rust_accel.binary_path()
    assert bin_path is not None
    texts, meta = _rendered_blocks(synthetic_payload(seed=5, turns=4))
    monkeypatch.setenv("LCC_DISABLE_RUST", "1")
    judge = sp.load_judge()
    py_rows = sp.featurize(GOAL, texts, meta)
    py_scores, py_floor = judge.score_and_floor(GOAL, texts, meta)

    # Full mode
    payload = {
        "goal": GOAL,
        "texts": texts,
        "meta": [
            {
                "message_index": m.message_index,
                "role": m.role,
                "kind": m.kind,
                "tool": m.tool,
                "starts_part": m.starts_part,
            }
            for m in meta
        ],
    }
    proc = subprocess.run(
        [str(bin_path), "score-specialist"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    )
    got = json.loads(proc.stdout)
    assert got["floor"] == py_floor
    assert max(abs(a - b) for a, b in zip(got["scores"], py_scores, strict=True)) <= 1e-9

    # Raw rows mode
    proc_raw = subprocess.run(
        [str(bin_path), "score-specialist"],
        input=json.dumps({"rows": py_rows}),
        capture_output=True,
        text=True,
        check=True,
    )
    got_raw = json.loads(proc_raw.stdout)
    assert got_raw["floor"] == py_floor
    assert max(abs(a - b) for a, b in zip(got_raw["scores"], py_scores, strict=True)) <= 1e-9


def test_cli_optimize_parity_on_all_benchmark_cases_and_speech(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bin_path = _rust_accel.binary_path()
    assert bin_path is not None
    monkeypatch.setenv("LCC_DISABLE_RUST", "1")

    # Every benchmarks/cases/*/input.txt
    for case_dir in sorted(BENCH_CASES_DIR.iterdir()):
        inp = case_dir / "input.txt"
        if not inp.is_file():
            continue
        raw = inp.read_text(encoding="utf-8")
        py_opt = optimize(OptimizationRequest(raw_text=raw, question="q"))
        proc = subprocess.run(
            [str(bin_path), "optimize", str(inp)],
            capture_output=True,
            text=True,
            check=True,
        )
        got = json.loads(proc.stdout)
        assert got["cleaned_context"] == py_opt.cleaned_context, f"case {case_dir.name}"
        assert got["dedup_metrics"]["paragraphs_before"] == py_opt.report.dedup_metrics.paragraphs_before
        assert got["dedup_metrics"]["paragraphs_after"] == py_opt.report.dedup_metrics.paragraphs_after

    # Speech transcript + fenced code + boilerplate
    speech_raw = (
        "1\n00:00:01,000 --> 00:00:03,000\n[Music]\n"
        "Speaker 1: Um, okay so, we need to refactor the cache.\n"
        "Speaker 2: Right, I mean, let's check the code:\n\n"
        "```python\nx   =  1\n```\n\n"
        "Thank you for watching!\nSent from my iPhone\n"
    )
    py_speech = optimize(OptimizationRequest(raw_text=speech_raw, question="q"))
    proc_speech = subprocess.run(
        [str(bin_path), "optimize", "--text-only"],
        input=speech_raw,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc_speech.stdout == py_speech.cleaned_context
