"""Offline unit tests for LongHealth v2 driver and budgeted recall shim (zero model calls)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
V2_DIR = REPO / "benchmarks" / "research" / "longhealth-v2"
V1_DIR = REPO / "benchmarks" / "research" / "longhealth-v1"
for _p in (str(V2_DIR), str(V1_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import longhealth_v2 as v2  # noqa: E402
import recall_budget_shim as rbs  # noqa: E402


def test_chunk_record_window_stride_and_coverage():
    words = [f"w{i}" for i in range(420)]
    text = " ".join(words)
    wins = v2.chunk_record(
        text, patient="p1", text_id="text_0", path="records/p10/text_0.txt", file_order=0
    )
    # 0..200, 150..350, 300..420 -> 3 windows, last ends at exact text end.
    assert len(wins) == 3
    assert len(wins[0]["body"].split()) == 200
    assert len(wins[1]["body"].split()) == 200
    assert len(wins[2]["body"].split()) == 120
    assert wins[2]["char_end"] == len(text)
    assert wins[0]["header"].startswith('[records/p10/text_0.txt · "')
    assert wins[0]["header"].endswith(" · excerpt 0]")


def test_bm25_and_span_coverage():
    docs = [
        '[records/p10/text_0.txt · "open" · excerpt 0]\nPatient received metformin 500mg twice daily.',
        '[records/p10/text_1.txt · "open" · excerpt 0]\nChest X-ray normal, no acute infiltrate.',
    ]
    ranked = v2.bm25_rank(docs, ["What dose of metformin was given?"])
    assert ranked[0][0] == 0

    patient = {
        "texts": {"text_0": "A" * 1000},
        "questions": [{"answer_location": {"text_0": {"start": [0.5], "end": [0.52]}}}],
    }
    sess = {"target": "p1", "condition": "ans_early"}
    hit = v2.rag_coverage_session(
        sess, patient, [{"patient": "p1", "text_id": "text_0", "char_start": 450, "char_end": 550}]
    )
    assert hit == {"answerable": 1, "span_covered": 1, "file_covered": 1}
    miss_span = v2.rag_coverage_session(
        sess, patient, [{"patient": "p1", "text_id": "text_0", "char_start": 0, "char_end": 100}]
    )
    assert miss_span == {"answerable": 1, "span_covered": 0, "file_covered": 1}


def test_budget_math_and_clean_summary_cut():
    sess = {
        "id": "p1__ans_early",
        "blocks": [
            {
                "m": 0,
                "role": "user",
                "kind": "text",
                "tool": None,
                "id": None,
                "content": "Review records.",
            },
            {
                "m": 1,
                "role": "assistant",
                "kind": "tool_use",
                "tool": "Read",
                "id": "t1",
                "content": '{"file_path":"a"}',
            },
            {
                "m": 2,
                "role": "user",
                "kind": "tool_result",
                "tool": "Read",
                "id": "t1",
                "content": "word " * 300,
            },
            {
                "m": 3,
                "role": "assistant",
                "kind": "tool_use",
                "tool": "Read",
                "id": "t2",
                "content": '{"file_path":"b"}',
            },
            {
                "m": 4,
                "role": "user",
                "kind": "tool_result",
                "tool": "Read",
                "id": "t2",
                "content": "kept text",
            },
        ],
    }
    comp = {
        "ok": True,
        "stashed": {"t1": {"reason": "old", "sha": "0" * 64}},
        "blocks": [
            sess["blocks"][0],
            sess["blocks"][1],
            {
                **sess["blocks"][2],
                "content": '[removed: 1 line, 1.5 KB · "word" · lcc recall 000000000000]',
            },
            sess["blocks"][3],
            sess["blocks"][4],
        ],
    }
    b = v2.compute_session_budgets(sess, comp)
    assert b["T"] > 200
    assert b["P"] > 0
    assert b["h"] > 0
    assert b["by_b"]["0.32"]["N"] >= b["by_b"]["0.11"]["N"]

    long_sum = "Line one of summary.\nLine two with extra facts.\n" + (
        "Extra filler sentence. " * 40
    )
    N = b["by_b"]["0.11"]["N"]
    cut_text, was_cut = v2.cut_summary_to_budget(sess, comp, long_sum, N, b["base_tokens"])
    assert was_cut is True
    assert v2.summary_spend(sess, comp, cut_text, b["base_tokens"]) <= N


def test_recall_budget_shim_enforces_cumulative_cap(tmp_path: Path):
    from lcc.relevance.transcript_stash import put

    stash = tmp_path / "stash"
    log = tmp_path / "recall.jsonl"
    stash.mkdir()
    old = os.environ.get("LCC_STASH_DIR")
    os.environ["LCC_STASH_DIR"] = str(stash)
    try:
        s1 = "alpha beta gamma exact bytes"
        s2 = " ".join(f"item{i}" for i in range(300))
        id1 = put(s1)
        id2 = put(s2)
    finally:
        if old is None:
            os.environ.pop("LCC_STASH_DIR", None)
        else:
            os.environ["LCC_STASH_DIR"] = old

    env = dict(os.environ)
    env.update(
        LCC_STASH_DIR=str(stash),
        RECALL_LOG=str(log),
        RECALL_MAX_TOTAL_TOKENS="60",
        PYTHONPATH=str(REPO / "src"),
    )
    reqs = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "recall", "arguments": {"id": id1[:12]}},
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "recall", "arguments": {"id": id2[:12]}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "recall", "arguments": {"id": id1[:12]}},
        },
    ]
    proc = subprocess.run(
        [sys.executable, str(V2_DIR / "recall_budget_shim.py")],
        input="\n".join(json.dumps(r) for r in reqs) + "\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=True,
    )
    replies = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    assert replies[1]["result"]["content"][0]["text"] == s1
    assert replies[1]["result"]["isError"] is False
    assert replies[2]["result"]["isError"] is False
    assert len(replies[2]["result"]["content"][0]["text"]) < len(s2)
    assert replies[3]["result"]["isError"] is True
    logged = [json.loads(ln) for ln in log.read_text().splitlines() if ln.strip()]
    assert sum(r.get("tokens", 0) for r in logged if r.get("ok")) <= 60


def test_classify_verdict_two_part_readings():
    assert v2.classify_verdict({"lo": -0.04, "hi": -0.01, "clusters": 5}, -0.05) == {
        "hypothesis": "PASS",
        "direction": "difference detected (comparator higher)",
        "gates_ok": True,
        "failed_gates": [],
    }
    assert v2.classify_verdict({"lo": -0.06, "hi": -0.01, "clusters": 5}, -0.05) == {
        "hypothesis": "Inconclusive",
        "direction": "difference detected (comparator higher)",
        "gates_ok": True,
        "failed_gates": [],
    }
    assert v2.classify_verdict({"lo": 0.01, "hi": 0.05, "clusters": 5}, 0.0) == {
        "hypothesis": "PASS",
        "direction": "difference detected (treatment higher)",
        "gates_ok": True,
        "failed_gates": [],
    }
    assert v2.classify_verdict({"lo": -0.08, "hi": -0.02, "clusters": 5}, 0.0) == {
        "hypothesis": "Contrary",
        "direction": "difference detected (comparator higher)",
        "gates_ok": True,
        "failed_gates": [],
    }
    # Failed gate or zero clusters must block PASS and downgrade to descriptive.
    failed = v2.classify_verdict(
        {"lo": 0.05, "hi": 0.12, "clusters": 5}, 0.0, gates_ok=False, failed_gates=["V4"]
    )
    assert failed["hypothesis"] == "descriptive (gate failed)"
    assert failed["gates_ok"] is False
    assert failed["failed_gates"] == ["V4"]
    empty = v2.classify_verdict({"lo": None, "hi": None, "clusters": 0}, -0.05)
    assert empty["hypothesis"] == "descriptive (no paired clusters)"
    assert empty["gates_ok"] is False
    assert callable(rbs.do_recall_budgeted)


def test_bootstrap_pairs_strictly_by_patient_and_condition():
    rows = [
        # patient_1: arm A has ans_early (1/1) and ans_late (0/1); arm B only has ans_late (1/1).
        # Must pair ONLY on (patient_1, ans_late) -> diff = 0 - 1 = -1.0 (not 0.5 - 1 = -0.5).
        {"patient": "p1", "condition": "ans_early", "arm": "a", "correct": 1, "answerable": True},
        {"patient": "p1", "condition": "ans_late", "arm": "a", "correct": 0, "answerable": True},
        {"patient": "p1", "condition": "ans_late", "arm": "b", "correct": 1, "answerable": True},
        # patient_2: unpaired across arms -> excluded from clusters.
        {"patient": "p2", "condition": "ans_early", "arm": "a", "correct": 1, "answerable": True},
        {"patient": "p2", "condition": "ans_late", "arm": "b", "correct": 0, "answerable": True},
    ]
    res = v2.bootstrap_v2(rows, "a", "b", "A", n=200)
    assert res["clusters"] == 1
    assert res["paired_sessions"] == 1
    assert res["diff"] == -1.0
    assert list(res["per_patient"]) == ["p1"]

    empty = v2.bootstrap_v2(rows, "a", "missing", "A", n=50)
    assert empty["clusters"] == 0
    assert empty["diff"] is None


def test_recall_shim_per_call_notice_fits_cap_and_negative_total_is_unlimited(tmp_path: Path):
    from lcc.relevance.transcript_stash import put

    stash = tmp_path / "stash"
    log = tmp_path / "recall.jsonl"
    stash.mkdir()
    old = os.environ.get("LCC_STASH_DIR")
    os.environ["LCC_STASH_DIR"] = str(stash)
    try:
        sid = put(" ".join(f"word{i}" for i in range(400)))
    finally:
        if old is None:
            os.environ.pop("LCC_STASH_DIR", None)
        else:
            os.environ["LCC_STASH_DIR"] = old

    env = dict(os.environ)
    env.update(
        LCC_STASH_DIR=str(stash),
        RECALL_LOG=str(log),
        RECALL_MAX_TOKENS="50",
        RECALL_MAX_TOTAL_TOKENS="-1",
        PYTHONPATH=str(REPO / "src"),
    )
    reqs = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "recall", "arguments": {"id": sid[:12]}},
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "recall", "arguments": {"id": sid[:12]}},
        },
    ]
    proc = subprocess.run(
        [sys.executable, str(V2_DIR / "recall_budget_shim.py")],
        input="\n".join(json.dumps(r) for r in reqs) + "\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=True,
    )
    replies = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    assert replies[1]["result"]["isError"] is False
    assert replies[2]["result"]["isError"] is False
    logged = [json.loads(ln) for ln in log.read_text().splitlines() if ln.strip()]
    assert len(logged) == 2
    assert all(r["tokens"] <= 50 for r in logged)
    assert all(r["max_total"] is None for r in logged)


def test_rag_cache_invalidates_on_context_sha_change(tmp_path: Path):
    p = tmp_path / "ans.json"
    p.write_text(json.dumps({"ok": True, "context_sha": "aaa", "text": "old"}), encoding="utf-8")
    v2._invalidate_if_context_changed(p, "aaa")
    assert p.is_file()
    v2._invalidate_if_context_changed(p, "bbb")
    assert not p.is_file()
    # Failed attempts bound to an older context must also be invalidated on context change.
    p.write_text(json.dumps({"ok": False, "attempts": 3, "context_sha": "aaa"}), encoding="utf-8")
    v2._invalidate_if_context_changed(p, "bbb")
    assert not p.is_file()


def test_bootstrap_excludes_zero_denominator_clusters():
    rows = [
        # p1 has answerable questions -> included.
        {"patient": "p1", "condition": "ans_early", "arm": "a", "correct": 1, "answerable": True},
        {"patient": "p1", "condition": "ans_early", "arm": "b", "correct": 0, "answerable": True},
        # p2 has only unanswerable questions -> must be excluded from metric A clusters.
        {"patient": "p2", "condition": "unans", "arm": "a", "correct": 1, "answerable": False},
        {"patient": "p2", "condition": "unans", "arm": "b", "correct": 0, "answerable": False},
    ]
    res = v2.bootstrap_v2(rows, "a", "b", "A", n=200)
    assert res["clusters"] == 1
    assert list(res["per_patient"]) == ["p1"]
    assert res["diff"] == 1.0


def test_partial_summary_rejects_infeasible_overhead(tmp_path: Path):
    sess = {
        "id": "p1__ans_early",
        "blocks": [{"m": 0, "role": "user", "kind": "text", "content": "hi"}],
    }
    comp = {"ok": True, "stashed": {}, "blocks": sess["blocks"]}
    budget = {
        "T": 0,
        "base_tokens": 10,
        "P": 0,
        "h": 25,
        "by_b": {"0.32": {"N": 0, "M": 1, "W": 1, "recall_budget": 0, "overhead_exceeds_N": True}},
    }
    try:
        v2._ensure_partial_summary(sess, comp, budget, "0.32")
        raise AssertionError("expected SystemExit")
    except SystemExit as exc:
        assert "exceeds budget" in str(exc)
