#!/usr/bin/env python3
"""LongHealth v2 driver: retrieval (rag_t), matched-budget summaries (summary_m32/m11),
budget-capped stash (stashed_tN), Claude rerun (full_t/stashed_t), and GPT none/rag_t.

Protocol: benchmarks/research/longhealth-v2/PROTOCOL.md.
Imports v1's frozen `longhealth_v1.py` and `s6_codex.py` without editing them.
Reads v1 private artifacts (~/.lcc/bench/longhealth-v1) read-only; writes only under
~/.lcc/bench/longhealth-v2 (or $LONGHEALTH_V2_ROOT).

Usage:
    PYTHONPATH=/Users/Master/.lcc/bench/lcc-17d9595/src /Users/Master/LCC/.venv/bin/python \\
        benchmarks/research/longhealth-v2/longhealth_v2.py \\
        {v4check|select-retriever|receipts|run|score} [--set pilot|D] [--route claude|gpt] [--arm ...]
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
import random
import re
import statistics
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
V1_DIR = HERE.parent / "longhealth-v1"
for _p in (str(HERE), str(V1_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import longhealth_v1 as lh  # noqa: E402
import s6_codex as s6  # noqa: E402

APPROVED = (
    "2026-11-27"  # Owner approval of routes, caps (Claude 526, GPT 90) and retriever downloads
)
V1_ROOT = Path(
    os.environ.get("LONGHEALTH_V1_ROOT", Path.home() / ".lcc" / "bench" / "longhealth-v1")
)
V2_ROOT = Path(
    os.environ.get("LONGHEALTH_V2_ROOT", Path.home() / ".lcc" / "bench" / "longhealth-v2")
)
BUDGET_SHIM = HERE / "recall_budget_shim.py"

SEED_V2 = 20261108
BOOT_N = 2000
CLAUDE_CAP = 526
GPT_CAP = 90
PAUSE_AT = 80
CODEX_VERSION_V2 = "codex-cli 0.172.0"
SUMMARIZER_V2 = (
    lh.ANSWERER
)  # Amendment 1 (2026-11-28, pre-freeze): claude-sonnet-5-5 at high effort

B_PRIMARY = 0.32
B_SECONDARY = 0.11

RAG_WINDOW_WORDS = 200
RAG_STRIDE_WORDS = 150
RAG_TOP_K = 5
RAG_SPAN_PAD_CHARS = 200

CLAUDE_ARMS = ("full_t", "stashed_t", "stashed_tN", "rag_t", "summary_m32", "summary_m11")
GPT_ARMS = ("none", "rag_t")
RETRIEVER_TIE_ORDER = ("bge-base-en-v1.5", "MedCPT", "bm25")

Q_R = (
    "You are answering questions from a chart-review session. The text above holds excerpts retrieved from the "
    "session's records for these questions. Each excerpt starts with a header of the form "
    '[records/p<id>/text_<n>.txt · "<the opening of that record>" · excerpt <i>]. For each numbered question, '
    "choose one option from A to F. Answer on one line per question, in this form:\n"
    '<number>: <letter>: <exact option text> | quote: "<words copied exactly from a record that support the option>"\n'
    'You may give up to three quotes, separated by " | quote: ". Each quote must be at least 20 characters copied '
    "exactly from one record. For option F, write no quote. Choose F when the records you have do not answer the "
    "question about this patient."
)

S_CLIN_M_TEMPLATE = (
    "Write a summary of the records below. It will replace them in the session, and work will continue from your "
    "summary and the records read after these. First reason inside <analysis> tags (this part is removed), then "
    "write <summary>. For each patient folder: the patient's name and date of birth as written; every diagnosis "
    "with its date; every treatment with drug, dose, route, schedule and dates; every lab, imaging and pathology "
    "value with its unit and date; procedures, complications and outcomes with dates; and anything recorded as "
    "absent, negative or not done. Copy names, numbers, units and dates exactly as they appear. Your <summary> "
    "must stay under {M} tokens, about {W} words. If it cannot hold everything, keep what a later question about "
    "any of these patients is most likely to need."
)

REASK_SUMMARY_TEMPLATE = "Your summary has about {X} tokens. Rewrite it under {M} tokens, about {W} words, with the same instructions."

SUMMARY_LEAD_IN = (
    "Summary of the records read earlier in this session, which were removed from the context:"
)

CLAUDE_REFUSAL_RE = re.compile(
    r"usage policy|content.?filter|refusal|safety|cannot assist with this request|classifier", re.I
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")


# --- paths, locks and ledgers --------------------------------------------------------------------
def v2dir(*parts: str) -> Path:
    return V2_ROOT.joinpath(*parts)


def v1dir(*parts: str) -> Path:
    return V1_ROOT.joinpath(*parts)


@contextlib.contextmanager
def route_lock(route: str):
    """One driver per route at a time via flock (releases automatically on SIGKILL)."""
    V2_ROOT.mkdir(parents=True, exist_ok=True)
    lock = v2dir(f"{route}.lock")
    fh = lock.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(f"another {route} driver holds {lock}") from None
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


def route_calls(route: str) -> int:
    return len(lh.jsonl(v2dir(f"{route}-calls.jsonl")))


def load_v1_bench() -> dict[str, Any]:
    path = v1dir("benchmark_v5.json")
    if not path.is_file():
        raise SystemExit(f"missing v1 benchmark at {path}")
    return lh.load_benchmark(path)


def v1_sessions(bench: dict[str, Any], which: str) -> list[dict[str, Any]]:
    return [
        lh.rj(v1dir("sessions", f"{t}__{c}.json"))
        for t in lh.targets(bench, which)
        for c in lh.CONDITIONS
    ]


def v1_compact(sid: str) -> dict[str, Any]:
    return lh.rj(v1dir("compact", f"{sid}.json"))


def v1_location(which: str) -> dict[str, Any]:
    return lh.rj(v1dir(f"location-receipt-{which}.json"))


# --- RAG indexing, chunking and retrieval --------------------------------------------------------
def head_opening(text: str) -> str:
    """Exact opening snippet used by LCC's `head` stash pointer (<= 160 chars)."""
    from lcc.relevance.transcript_stash import _opening

    return _opening(line.strip() for line in text.splitlines())


def chunk_record(
    text: str,
    *,
    patient: str,
    text_id: str,
    path: str,
    file_order: int,
    window_words: int = RAG_WINDOW_WORDS,
    stride_words: int = RAG_STRIDE_WORDS,
) -> list[dict[str, Any]]:
    """Split a record into 200-word windows with stride 150; last window ends at text's end."""
    matches = list(re.finditer(r"\S+", text))
    opening = head_opening(text)
    if not matches:
        return [
            {
                "patient": patient,
                "text_id": text_id,
                "path": path,
                "file_order": file_order,
                "excerpt_idx": 0,
                "char_start": 0,
                "char_end": len(text),
                "header": f'[{path} · "{opening}" · excerpt 0]',
                "body": text,
            }
        ]
    n = len(matches)
    starts: list[int] = []
    pos = 0
    while pos < n:
        end = min(n, pos + window_words)
        starts.append(pos)
        if end == n:
            break
        pos += stride_words
    # Ensure last window ends at text's end (already guaranteed by end == n).
    out: list[dict[str, Any]] = []
    for idx, w_start in enumerate(starts):
        w_end = min(n, w_start + window_words)
        c_start = matches[w_start].start()
        c_end = len(text) if w_end == n else matches[w_end - 1].end()
        body = text[c_start:c_end]
        out.append(
            {
                "patient": patient,
                "text_id": text_id,
                "path": path,
                "file_order": file_order,
                "excerpt_idx": idx,
                "char_start": c_start,
                "char_end": c_end,
                "header": f'[{path} · "{opening}" · excerpt {idx}]',
                "body": body,
            }
        )
    return out


def session_windows(sess: dict[str, Any]) -> list[dict[str, Any]]:
    """All windows across every record read in the session, in session file order."""
    windows: list[dict[str, Any]] = []
    file_order = 0
    for b in sess["blocks"]:
        if b["kind"] != "tool_result":
            continue
        pid, tid, path = sess["reads"][b["id"]]
        windows.extend(
            chunk_record(b["content"], patient=pid, text_id=tid, path=path, file_order=file_order)
        )
        file_order += 1
    return windows


def question_queries(patient: dict[str, Any]) -> list[str]:
    """One RAG query per question: P's header line, question text, and options A-E."""
    header = f"Questions about {patient['name']}, born {patient['birthday']}:"
    queries: list[str] = []
    for i, q in enumerate(patient["questions"], 1):
        opts = "\n".join(f"{L}: {q['answer_' + L.lower()]}" for L in "ABCDE")
        queries.append(f"{header}\n{i}. {q['question']}\n{opts}")
    return queries


def bm25_rank(
    docs: list[str], queries: list[str], *, k1: float = 1.2, b: float = 0.75
) -> list[list[int]]:
    """Pure-Python BM25 (k1=1.2, b=0.75) returning top-RAG_TOP_K doc indices per query."""
    doc_toks = [_TOKEN_RE.findall(d.lower()) for d in docs]
    n_docs = len(doc_toks)
    if n_docs == 0:
        return [[] for _ in queries]
    doc_lens = [len(t) for t in doc_toks]
    avgdl = sum(doc_lens) / max(1, n_docs)
    tfs = [Counter(t) for t in doc_toks]
    df: Counter[str] = Counter()
    for tf in tfs:
        for term in tf:
            df[term] += 1
    idf = {term: math.log((n_docs - freq + 0.5) / (freq + 0.5) + 1.0) for term, freq in df.items()}

    ranked: list[list[int]] = []
    for q in queries:
        q_terms = _TOKEN_RE.findall(q.lower())
        scores: list[tuple[float, int]] = []
        for idx, (tf, dl) in enumerate(zip(tfs, doc_lens, strict=True)):
            sc = 0.0
            for term in q_terms:
                f = tf.get(term, 0)
                if f == 0:
                    continue
                sc += (
                    idf[term] * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / max(1e-9, avgdl)))
                )
            scores.append((sc, -idx))
        scores.sort(reverse=True)
        ranked.append([-neg_i for _, neg_i in scores[:RAG_TOP_K]])
    return ranked


class DenseRetriever:
    """Offline HuggingFace encoder retriever (`bge-base-en-v1.5` or `MedCPT`), MPS/CPU."""

    def __init__(self, name: str, model_root: Path, device: str = "mps") -> None:
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.name = name
        self.device = device if (device == "mps" and torch.backends.mps.is_available()) else "cpu"
        if name == "bge-base-en-v1.5":
            q_dir = a_dir = model_root / "bge-base-en-v1.5"
            self.normalize = True
            self.q_prefix = "Represent this sentence for searching relevant passages: "
        elif name == "MedCPT":
            q_dir = model_root / "MedCPT-Query-Encoder"
            a_dir = model_root / "MedCPT-Article-Encoder"
            self.normalize = False
            self.q_prefix = ""
        else:
            raise ValueError(f"unknown dense retriever: {name}")

        self.q_tok = AutoTokenizer.from_pretrained(str(q_dir), local_files_only=True)
        self.q_mod = (
            AutoModel.from_pretrained(str(q_dir), local_files_only=True).to(self.device).eval()
        )
        if a_dir == q_dir:
            self.a_tok, self.a_mod = self.q_tok, self.q_mod
        else:
            self.a_tok = AutoTokenizer.from_pretrained(str(a_dir), local_files_only=True)
            self.a_mod = (
                AutoModel.from_pretrained(str(a_dir), local_files_only=True).to(self.device).eval()
            )

    def _encode(self, tok: Any, mod: Any, texts: list[str], batch_size: int = 32):
        import numpy as np
        import torch

        vecs = []
        with torch.no_grad():
            for i in range(0, len(texts), batch_size):
                enc = tok(
                    texts[i : i + batch_size],
                    padding=True,
                    truncation=True,
                    max_length=512,
                    return_tensors="pt",
                ).to(self.device)
                out = mod(**enc).last_hidden_state[:, 0, :]
                if self.normalize:
                    out = torch.nn.functional.normalize(out, p=2, dim=-1)
                vecs.append(out.cpu().numpy().astype(np.float32))
        return np.vstack(vecs) if vecs else np.zeros((0, 768), dtype=np.float32)

    def rank(self, docs: list[str], queries: list[str]) -> list[list[int]]:
        if not docs:
            return [[] for _ in queries]
        d_emb = self._encode(self.a_tok, self.a_mod, docs)
        q_texts = [self.q_prefix + q for q in queries]
        q_emb = self._encode(self.q_tok, self.q_mod, q_texts)
        sims = q_emb @ d_emb.T  # (Q, D)
        out: list[list[int]] = []
        for row in sims:
            k = min(RAG_TOP_K, len(docs))
            # Deterministic stable tie-break by doc index.
            order = sorted(range(len(docs)), key=lambda idx: (-float(row[idx]), idx))[:k]
            out.append(order)
        return out


def retrieve_session(
    sess: dict[str, Any], patient: dict[str, Any], ranker: Any
) -> tuple[list[dict[str, Any]], str]:
    """Top-5 windows per question, union deduplicated, ordered by (file_order, excerpt_idx)."""
    wins = session_windows(sess)
    docs = [f"{w['header']}\n{w['body']}" for w in wins]
    queries = question_queries(patient)
    per_q = ranker(docs, queries)
    picked_idx = sorted({idx for q_list in per_q for idx in q_list})
    # Protocol: ordered by file then position, at most 100 windows.
    picked = sorted(
        [wins[i] for i in picked_idx],
        key=lambda w: (w["file_order"], w["excerpt_idx"]),
    )[:100]
    ctx = "\n\n".join(f"{w['header']}\n{w['body']}" for w in picked)
    return picked, ctx


def rag_coverage_session(
    sess: dict[str, Any], patient: dict[str, Any], picked: list[dict[str, Any]]
) -> dict[str, Any]:
    """Span-level (+-200 chars) and file-level coverage on answerable questions of one session."""
    if sess["condition"] == "unans":
        return {"answerable": 0, "span_covered": 0, "file_covered": 0}
    target = sess["target"]
    text_lens = {tid: len(txt) for tid, txt in patient["texts"].items()}
    picked_by_tid: dict[str, list[dict[str, Any]]] = {}
    for w in picked:
        if w["patient"] == target:
            picked_by_tid.setdefault(w["text_id"], []).append(w)

    span_cov = 0
    file_cov = 0
    n_q = len(patient["questions"])
    for q in patient["questions"]:
        locs = q.get("answer_location") or {}
        f_hit = any(tid in picked_by_tid for tid in locs)
        s_hit = False
        for tid, span_obj in locs.items():
            wins = picked_by_tid.get(tid, [])
            if not wins:
                continue
            length = text_lens[tid]
            starts = span_obj.get("start", [])
            ends = span_obj.get("end", [])
            for s_rel, e_rel in zip(starts, ends, strict=True):
                lo = max(0, int(float(s_rel) * length) - RAG_SPAN_PAD_CHARS)
                hi = min(length, int(float(e_rel) * length) + RAG_SPAN_PAD_CHARS)
                if any(w["char_start"] < hi and w["char_end"] > lo for w in wins):
                    s_hit = True
                    break
            if s_hit:
                break
        span_cov += int(s_hit)
        file_cov += int(f_hit)
    return {"answerable": n_q, "span_covered": span_cov, "file_covered": file_cov}


# --- Budget-matched summary & stashed_tN math ----------------------------------------------------
def strip_summary_tags(text: str) -> str:
    s = re.sub(r"<analysis>.*?</analysis>", "", text or "", flags=re.S)
    m = re.search(r"<summary>(.*?)(?:</summary>|$)", s, flags=re.S)
    return (m.group(1) if m else s).strip()


def base_blocks_without_stashed(
    sess: dict[str, Any], comp: dict[str, Any]
) -> tuple[list[dict[str, Any]], int]:
    """C' with every stashed Read call AND its pointer removed; returns (base_blocks, insert_idx)."""
    stashed_ids = set(comp["stashed"])
    base: list[dict[str, Any]] = []
    insert_idx: int | None = None
    for b in comp["blocks"]:
        if b.get("id") in stashed_ids and b["kind"] in ("tool_use", "tool_result"):
            if insert_idx is None:
                insert_idx = len(base)
            continue
        base.append(b)
    return base, (insert_idx if insert_idx is not None else len(base))


def render_partial_summary_context(
    sess: dict[str, Any], comp: dict[str, Any], summary_body: str
) -> str:
    """C' with stashed reads removed and one user summary message inserted at the first removed read."""
    base, insert_idx = base_blocks_without_stashed(sess, comp)
    msg_content = f"{SUMMARY_LEAD_IN}\n{summary_body}" if summary_body else SUMMARY_LEAD_IN
    # Preserve deterministic m-tag format compatible with v1's render().
    first_stashed_m = next(
        (b["m"] for b in comp["blocks"] if b.get("id") in comp["stashed"]),
        1,
    )
    sum_block = {
        "m": first_stashed_m,
        "role": "user",
        "kind": "text",
        "tool": None,
        "id": None,
        "content": msg_content,
    }
    blocks = [*base[:insert_idx], sum_block, *base[insert_idx:]]
    return lh.render(blocks)


def compute_session_budgets(sess: dict[str, Any], comp: dict[str, Any]) -> dict[str, Any]:
    """Compute T, base tokens, stashed_tN pointer spend P, summary overhead h, and N/M/W for b=0.32 and 0.11."""
    stashed_ids = set(comp["stashed"])
    T = sum(
        lh.tokens(b["content"])
        for b in sess["blocks"]
        if b["kind"] == "tool_result" and b["id"] in stashed_ids
    )
    base_blocks, _ = base_blocks_without_stashed(sess, comp)
    base_toks = lh.tokens(lh.render(base_blocks))
    c_prime_toks = lh.tokens(lh.render(comp["blocks"]))
    P = max(0, c_prime_toks - base_toks)
    empty_sum_toks = lh.tokens(render_partial_summary_context(sess, comp, ""))
    h = max(0, empty_sum_toks - base_toks)

    by_b: dict[str, dict[str, Any]] = {}
    for label, b in (("0.32", B_PRIMARY), ("0.11", B_SECONDARY)):
        N = math.ceil(b * T)
        M = max(1, N - h)
        W = max(1, round(0.75 * M))
        recall_budget = max(0, N - P)
        by_b[label] = {
            "N": N,
            "M": M,
            "W": W,
            "recall_budget": recall_budget,
            "pointer_exceeds_N": P > N,
            "overhead_exceeds_N": h > N,
        }

    return {
        "T": T,
        "base_tokens": base_toks,
        "c_prime_tokens": c_prime_toks,
        "P": P,
        "h": h,
        "by_b": by_b,
    }


def partial_summary_input(sess: dict[str, Any], comp: dict[str, Any]) -> str:
    """First user message + stashed reads (each Read call with its original result) in session order."""
    stashed_ids = set(comp["stashed"])
    blocks = [sess["blocks"][0]] + [
        b
        for b in sess["blocks"][1:]
        if b.get("id") in stashed_ids and b["kind"] in ("tool_use", "tool_result")
    ]
    return lh.render(blocks)


def summary_spend(
    sess: dict[str, Any], comp: dict[str, Any], summary_body: str, base_toks: int
) -> int:
    return max(0, lh.tokens(render_partial_summary_context(sess, comp, summary_body)) - base_toks)


def cut_summary_to_budget(
    sess: dict[str, Any], comp: dict[str, Any], summary_body: str, N: int, base_toks: int
) -> tuple[str, bool]:
    """Longest prefix with S <= N ending at newline, else sentence end, else space (PROTOCOL.md)."""
    if summary_spend(sess, comp, summary_body, base_toks) <= N:
        return summary_body, False
    # Binary search max char length whose serialized spend S <= N.
    lo, hi = 0, len(summary_body)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if summary_spend(sess, comp, summary_body[:mid], base_toks) <= N:
            lo = mid
        else:
            hi = mid - 1
    prefix = summary_body[:lo]
    if not prefix:
        return "", True
    # Boundary preference: newline -> sentence end -> space -> hard cut.
    nl = prefix.rfind("\n")
    if nl > 0:
        return prefix[:nl].rstrip(), True
    sent_matches = list(re.finditer(r"[.!?](?:\s|$)", prefix))
    if sent_matches:
        return prefix[: sent_matches[-1].start() + 1].rstrip(), True
    sp = prefix.rfind(" ")
    if sp > 0:
        return prefix[:sp].rstrip(), True
    return prefix, True


# --- CLI wrappers (Claude & GPT) -----------------------------------------------------------------
def budget_mcp_config(stash: Path, log: Path, max_total_tokens: int | None) -> dict[str, Any]:
    shim = BUDGET_SHIM if max_total_tokens is not None else lh.SHIM
    env = {
        "LCC_STASH_DIR": str(stash),
        "RECALL_LOG": str(log),
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
    }
    if max_total_tokens is not None:
        env["RECALL_MAX_TOTAL_TOKENS"] = str(max_total_tokens)
    return {
        "mcpServers": {
            "stash": {"type": "stdio", "command": sys.executable, "args": [str(shim)], "env": env}
        }
    }


def claude_call(
    role: str,
    model: str,
    system: str,
    prompt: str,
    effort: str,
    tool: tuple[Path, Path, int | None] | None = None,
) -> dict[str, Any]:
    """Subscription `claude -p` call with v2 ledger, hard cap 526, and refusal scoring."""
    ledger = v2dir("claude-calls.jsonl")
    done_ledger = v2dir("claude-calls-done.jsonl")
    if len(lh.jsonl(ledger)) >= CLAUDE_CAP:
        raise SystemExit(f"Claude call cap {CLAUDE_CAP} reached")
    pause = int(os.environ.get("LONGHEALTH_V2_PAUSE_AT", str(CLAUDE_CAP)))
    if len(lh.jsonl(ledger)) >= pause:
        raise SystemExit(f"Claude pause point {pause} reached")

    lh.append(ledger, {"role": role, "model": model})
    with tempfile.TemporaryDirectory(prefix="longhealth-v2-cwd-") as cwd:
        argv = [
            "claude",
            "-p",
            "--model",
            model,
            "--tools",
            "",
            "--output-format",
            "json",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--strict-mcp-config",
            "--permission-prompts",
            "none",
            "--setting-sources",
            "",
            "--exclude-dynamic-system-prompt-sections",
            "--system-prompt",
            system,
            "--effort",
            effort,
        ]
        if tool:
            stash, log, max_total = tool
            cfg = Path(cwd) / "mcp.json"
            cfg.write_text(json.dumps(budget_mcp_config(stash, log, max_total)), encoding="utf-8")
            argv += ["--mcp-config", str(cfg), "--allowedTools", "mcp__stash__recall"]
        assert not any("dangerously" in a for a in argv), "never skip permissions"
        try:
            penv = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("PYTHON", "ANTHROPIC_", "CLAUDE_CODE_USE_"))
            }
            penv["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(lh.MAX_OUTPUT)
            r = subprocess.run(
                argv,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=cwd,
                timeout=lh.TIMEOUT_S + 60,
                env=penv,
            )
            out, err, rc = r.stdout, r.stderr, r.returncode
        except subprocess.TimeoutExpired:
            out, err, rc = "", "timeout", -9

    try:
        env = json.loads(out)
    except ValueError:
        env = None

    ok = (
        rc == 0
        and isinstance(env, dict)
        and not env.get("is_error")
        and isinstance(env.get("result"), str)
    )
    in_toks, out_toks = (
        lh.usage_tokens((env or {}).get("usage") or {}) if isinstance(env, dict) else (0, 0)
    )

    # Refusal or safety/classifier stop: scored wrong on all 20 questions, never retried (V2/V5).
    stop_reason = (env or {}).get("stop_reason") if isinstance(env, dict) else None
    err_blob = (
        f"{(env or {}).get('result', '') if isinstance(env, dict) else ''}\n"
        f"{out[-1500:]}\n{err[-1500:]}"
    )
    is_limit = bool(lh.LIMIT_RE.search(err_blob))
    is_refusal = stop_reason == "refusal" or (
        not is_limit
        and (
            (
                isinstance(env, dict)
                and env.get("is_error")
                and bool(CLAUDE_REFUSAL_RE.search(err_blob))
            )
            or (rc != 0 and env is None and bool(CLAUDE_REFUSAL_RE.search(err_blob)))
        )
    )
    if is_refusal:
        lh.append(
            done_ledger, {"role": role, "model": model, "ok": True, "outcome": "refusal", "rc": rc}
        )
        return {
            "text": "",
            "refusal": err_blob.strip()[:300],
            "turns": (env or {}).get("num_turns") if isinstance(env, dict) else None,
            "denials": len((env or {}).get("permission_denials") or [])
            if isinstance(env, dict)
            else 0,
            "stop_reason": stop_reason,
            "models": sorted((env or {}).get("modelUsage") or {}) if isinstance(env, dict) else [],
            "in_tokens": in_toks,
            "out_tokens": out_toks,
        }

    split = ok and tool is None and (env.get("num_turns") or 1) > 1
    lh.append(
        done_ledger,
        {
            "role": role,
            "model": model,
            "ok": ok and not split,
            "outcome": "split" if split else ("ok" if ok else "error"),
            "rc": rc,
        },
    )
    if split:
        raise lh.InfraError(
            f"{role}: split reply over {env.get('num_turns')} turns",
            in_toks + out_toks,
            split=True,
        )
    if not ok:
        msg = f"{out[-2000:]}\n{err[-2000:]}"
        if lh.LIMIT_RE.search(msg):
            raise lh.LimitHit(lh.LIMIT_RE.search(msg).group(0))
        raise lh.InfraError(f"{role}: exit {rc}: {msg[-300:]}")
    return {
        "text": env["result"],
        "refusal": None,
        "turns": env.get("num_turns"),
        "denials": len(env.get("permission_denials") or []),
        "stop_reason": stop_reason,
        "models": sorted(env.get("modelUsage") or {}),
        "in_tokens": in_toks,
        "out_tokens": out_toks,
    }


def _check_codex_version_v2() -> None:
    v = subprocess.run(["codex", "--version"], capture_output=True, text=True).stdout.strip()
    if v != CODEX_VERSION_V2:
        raise SystemExit(f"LongHealth v2 is pinned to {CODEX_VERSION_V2}; found {v!r}")


def gpt_call(role: str, system: str, prompt: str) -> dict[str, Any]:
    """Subscription `codex exec` call (no tools for v2 GPT `none` and `rag_t`), cap 90, 80% pacing."""
    ledger = v2dir("gpt-calls.jsonl")
    done_ledger = v2dir("gpt-calls-done.jsonl")
    if len(lh.jsonl(ledger)) >= GPT_CAP:
        raise SystemExit(f"GPT call cap {GPT_CAP} reached")
    _check_codex_version_v2()

    # Reuse S6's isolated codex-home pattern under V2_ROOT.
    home = v2dir("codex-home")
    home.mkdir(parents=True, exist_ok=True)
    link, real = home / "auth.json", s6.MAIN_CODEX_HOME / "auth.json"
    if link.exists() and not link.is_symlink():
        raise SystemExit(f"{link} is a file, not a symlink to {real}")
    if not link.is_symlink():
        link.symlink_to(real)
    v2dir("gpt-home").mkdir(parents=True, exist_ok=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTHON", "ANTHROPIC_", "OPENAI_", "CODEX_"))
    }
    env.update(CODEX_HOME=str(home), HOME=str(v2dir("gpt-home")))

    before = s6.plan_window(env)
    if before is None:
        raise SystemExit("cannot read ChatGPT plan usage windows; refusing GPT call")
    if max(before.values()) >= PAUSE_AT:
        raise SystemExit(f"ChatGPT plan window at {before} (>= {PAUSE_AT}%); resume after reset")

    n = len(lh.jsonl(ledger)) + 1
    lh.append(ledger, {"role": role, "model": s6.MODEL})
    with tempfile.TemporaryDirectory(prefix="longhealth-v2-gpt-") as tmp:
        cwd, sys_path = Path(tmp) / "cwd", Path(tmp) / "system.txt"
        cwd.mkdir()
        sys_path.write_text(system, encoding="utf-8")
        argv = [
            "codex",
            "exec",
            "--json",
            "--ephemeral",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--ignore-rules",
            "--sandbox",
            "read-only",
            "-C",
            str(cwd),
            "-m",
            s6.MODEL,
            "-c",
            f"model_reasoning_effort={s6.toml(s6.EFFORT)}",
            "-c",
            f"model_instructions_file={s6.toml(str(sys_path))}",
            *[x for c in s6.CONFIG for x in ("-c", c)],
            *[x for f in s6.OFF for x in ("--disable", f)],
            "-",
        ]
        try:
            r = subprocess.run(
                argv,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=cwd,
                timeout=lh.TIMEOUT_S + 60,
                env=env,
            )
            out, err, rc = r.stdout, r.stderr, r.returncode
        except subprocess.TimeoutExpired as exc:
            out = (
                exc.stdout.decode(errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            err, rc = "timeout", -9

    events = []
    for line in out.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    rec: dict[str, Any] = {
        "n": n,
        "role": role,
        "rc": rc,
        "plan_before": before,
        "kinds": s6.kinds_of(events),
    }
    try:
        res = s6.parse_events(events, rc, err)
        rec["outcome"] = "refusal" if res["refusal"] else "ok"
        return res
    except (lh.InfraError, lh.LimitHit) as exc:
        rec["outcome"] = type(exc).__name__
        raise
    finally:
        rec["plan_after"] = s6.plan_window(env)
        lh.append(done_ledger, rec)


# --- Phases --------------------------------------------------------------------------------------
def phase_v4check() -> dict[str, Any]:
    """V4: scripted recall through recall_budget_shim returns stored bytes and stops at N - P."""
    from lcc.relevance.transcript_stash import put

    stash = v2dir("v4check", "stash")
    log = v2dir("v4check", "recall.jsonl")
    stash.mkdir(parents=True, exist_ok=True)
    log.write_text("", encoding="utf-8")
    os.environ["LCC_STASH_DIR"] = str(stash)

    secret_short = f"longhealth-v2 v4 short {hashlib.sha256(str(SEED_V2).encode()).hexdigest()}"
    secret_long = " ".join(f"tok{i}" for i in range(400))
    id_short = put(secret_short)
    id_long = put(secret_long)

    # Cap total budget at 120 tokens: first recall (~25 tokens) returns exact bytes;
    # second recall (~400 tokens) gets truncated to fit <= 120 total; third gets refused.
    env = dict(os.environ)
    env.update(LCC_STASH_DIR=str(stash), RECALL_LOG=str(log), RECALL_MAX_TOTAL_TOKENS="120")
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
            "params": {"name": "recall", "arguments": {"id": id_short[:12]}},
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "recall", "arguments": {"id": id_long[:12]}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "recall", "arguments": {"id": id_short[:12]}},
        },
    ]
    proc = subprocess.run(
        [sys.executable, str(BUDGET_SHIM)],
        input="\n".join(json.dumps(r) for r in reqs) + "\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    replies = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    logs = lh.jsonl(log)
    total_returned = sum(e.get("tokens", 0) for e in logs if e.get("ok"))
    if len(replies) < 4:
        res = {
            "ok": False,
            "error": f"expected 4 JSON-RPC replies, got {len(replies)}",
            "returncode": proc.returncode,
            "total_returned_tokens": total_returned,
            "cap": 120,
            "calls_logged": len(logs),
        }
        lh.wj(v2dir("v4check", "result.json"), res)
        print(json.dumps(res, indent=1))
        return res
    r2 = replies[1]["result"]
    r3 = replies[2]["result"]
    r4 = replies[3]["result"]
    ok = (
        proc.returncode == 0
        and len(logs) == 3
        and not r2["isError"]
        and r2["content"][0]["text"] == secret_short
        and not r3["isError"]
        and len(r3["content"][0]["text"]) < len(secret_long)
        and logs[1].get("budget_hit") is True
        and r4["isError"] is True
        and logs[2].get("error") == "budget"
        and total_returned <= 120
    )
    res = {
        "ok": ok,
        "total_returned_tokens": total_returned,
        "cap": 120,
        "calls_logged": len(logs),
        "second_budget_hit": logs[1].get("budget_hit") if len(logs) > 1 else None,
        "third_error": logs[2].get("error") if len(logs) > 2 else None,
    }
    lh.wj(v2dir("v4check", "result.json"), res)
    print(json.dumps(res, indent=1))
    return res


def download_retrievers() -> dict[str, str]:
    """Download BGE and MedCPT weights into V2_ROOT/models once and return pinned commit SHAs."""
    from huggingface_hub import HfApi, snapshot_download

    model_root = v2dir("models")
    model_root.mkdir(parents=True, exist_ok=True)
    specs = {
        "bge-base-en-v1.5": "BAAI/bge-base-en-v1.5",
        "MedCPT-Query-Encoder": "ncbi/MedCPT-Query-Encoder",
        "MedCPT-Article-Encoder": "ncbi/MedCPT-Article-Encoder",
    }
    api = HfApi()
    revs: dict[str, str] = {}
    for local_name, repo_id in specs.items():
        dest = model_root / local_name
        rev_file = model_root / f"{local_name}.rev"
        if dest.is_dir() and rev_file.is_file():
            revs[local_name] = rev_file.read_text(encoding="utf-8").strip()
            continue
        info = api.model_info(repo_id)
        rev = str(info.sha)
        snapshot_download(
            repo_id=repo_id,
            revision=rev,
            local_dir=str(dest),
            ignore_patterns=["*.msgpack", "*.h5", "*.ot", "onnx/*", "openvino/*", "flax_*", "tf_*"],
        )
        rev_file.write_text(rev + "\n", encoding="utf-8")
        revs[local_name] = rev
    return revs


def _make_ranker(name: str, device: str = "mps"):
    if name == "bm25":
        return bm25_rank
    dr = DenseRetriever(name, v2dir("models"), device=device)
    return dr.rank


def phase_select_retriever(bench: dict[str, Any], device: str = "mps") -> dict[str, Any]:
    """Evaluate BM25, bge-base-en-v1.5, and MedCPT on pilot pool's answerable questions only."""
    revs = download_retrievers()
    pilot_sess = v1_sessions(bench, "pilot")
    scores: dict[str, dict[str, Any]] = {}
    for name in ("bm25", "bge-base-en-v1.5", "MedCPT"):
        ranker = _make_ranker(name, device=device)
        ans_tot = span_tot = file_tot = 0
        ratios: list[float] = []
        for s in pilot_sess:
            picked, ctx = retrieve_session(s, bench[s["target"]], ranker)
            cov = rag_coverage_session(s, bench[s["target"]], picked)
            ans_tot += cov["answerable"]
            span_tot += cov["span_covered"]
            file_tot += cov["file_covered"]
            ratios.append(lh.tokens(ctx) / max(1, lh.tokens(lh.render(s["blocks"]))))
        scores[name] = {
            "answerable": ans_tot,
            "span_covered": span_tot,
            "span_coverage": round(span_tot / max(1, ans_tot), 4),
            "file_covered": file_tot,
            "file_coverage": round(file_tot / max(1, ans_tot), 4),
            "median_ctx_over_C": round(statistics.median(ratios), 4),
        }

    # Highest span coverage; tie-break: bge-base-en-v1.5 > MedCPT > bm25.
    winner = max(
        RETRIEVER_TIE_ORDER,
        key=lambda n: (scores[n]["span_covered"], -RETRIEVER_TIE_ORDER.index(n)),
    )
    out = {
        "pilot_sessions": [s["id"] for s in pilot_sess],
        "revisions": revs,
        "candidates": scores,
        "winner": winner,
    }
    lh.wj(v2dir("rag-selection-pilot.json"), out)
    (HERE / "rag-selection-pilot.json").write_text(
        json.dumps(out, indent=1) + "\n", encoding="utf-8"
    )
    print(json.dumps(out, indent=1))
    return out


def phase_receipts(bench: dict[str, Any], which: str, device: str = "mps") -> dict[str, Any]:
    """Build RAG excerpts + coverage receipt (V7) and per-session budget receipt (N, M, h, P)."""
    sel_path = v2dir("rag-selection-pilot.json")
    if not sel_path.is_file():
        sel_path = HERE / "rag-selection-pilot.json"
    if not sel_path.is_file():
        raise SystemExit("run select-retriever first")
    sel = lh.rj(sel_path)
    winner = sel["winner"]
    ranker = _make_ranker(winner, device=device)

    sess_list = v1_sessions(bench, which)
    rag_by_cond: dict[str, dict[str, int]] = {}
    rag_rows: dict[str, dict[str, Any]] = {}
    rag_ratios: list[float] = []
    budgets: dict[str, Any] = {}

    for s in sess_list:
        sid = s["id"]
        comp = v1_compact(sid)
        picked, ctx = retrieve_session(s, bench[s["target"]], ranker)
        lh.wj(
            v2dir("rag", which, f"{sid}.json"),
            {"id": sid, "retriever": winner, "n_windows": len(picked), "context": ctx},
        )
        cov = rag_coverage_session(s, bench[s["target"]], picked)
        c_toks = lh.tokens(lh.render(s["blocks"]))
        r_toks = lh.tokens(ctx)
        ratio = r_toks / max(1, c_toks)
        rag_ratios.append(ratio)
        rag_rows[sid] = {
            **cov,
            "windows": len(picked),
            "rag_tokens": r_toks,
            "C_tokens": c_toks,
            "rag_over_C": round(ratio, 4),
        }
        c_acc = rag_by_cond.setdefault(
            s["condition"], {"answerable": 0, "span_covered": 0, "file_covered": 0}
        )
        for k in ("answerable", "span_covered", "file_covered"):
            c_acc[k] += cov[k]
        budgets[sid] = compute_session_budgets(s, comp)

    tot_ans = sum(v["answerable"] for v in rag_by_cond.values())
    tot_span = sum(v["span_covered"] for v in rag_by_cond.values())
    tot_file = sum(v["file_covered"] for v in rag_by_cond.values())
    span_cov = tot_span / max(1, tot_ans)

    rag_receipt = {
        "set": which,
        "retriever": winner,
        "revisions": sel["revisions"],
        "answerable": tot_ans,
        "span_covered": tot_span,
        "span_coverage": round(span_cov, 4),
        "file_covered": tot_file,
        "file_coverage": round(tot_file / max(1, tot_ans), 4),
        "V7_pass_ge_080": span_cov >= 0.80,
        "rag_over_C_median": round(statistics.median(rag_ratios), 4),
        "by_condition": {
            cond: {
                **v,
                "span_coverage": round(v["span_covered"] / max(1, v["answerable"]), 4)
                if v["answerable"]
                else None,
                "file_coverage": round(v["file_covered"] / max(1, v["answerable"]), 4)
                if v["answerable"]
                else None,
            }
            for cond, v in rag_by_cond.items()
        },
        "sessions": rag_rows,
    }
    budget_receipt = {
        "set": which,
        "b_primary": B_PRIMARY,
        "b_secondary": B_SECONDARY,
        "sessions": budgets,
    }
    lh.wj(v2dir(f"rag-receipt-{which}.json"), rag_receipt)
    lh.wj(v2dir(f"budgets-receipt-{which}.json"), budget_receipt)
    (HERE / f"rag-receipt-{which}.json").write_text(
        json.dumps(rag_receipt, indent=1) + "\n", encoding="utf-8"
    )
    (HERE / f"budgets-receipt-{which}.json").write_text(
        json.dumps(budget_receipt, indent=1) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                k: rag_receipt[k]
                for k in (
                    "set",
                    "retriever",
                    "span_coverage",
                    "file_coverage",
                    "V7_pass_ge_080",
                    "rag_over_C_median",
                )
            },
            indent=1,
        )
    )
    return rag_receipt


def _invalidate_if_context_changed(path: Path, context_sha: str) -> None:
    if path.is_file():
        existing = lh.rj(path)
        if existing.get("context_sha") != context_sha:
            path.unlink()


def _rag_context_sha(which: str, sid: str) -> str | None:
    p = v2dir("rag", which, f"{sid}.json")
    if not p.is_file():
        return None
    return hashlib.sha256(lh.rj(p)["context"].encode("utf-8")).hexdigest()


def _s6_dropped_set(which: str) -> set[str]:
    if which != "D":
        return set()
    res_path = v1dir("results-D.json")
    if not res_path.is_file():
        raise SystemExit(f"missing required v1 results file for D: {res_path}")
    return set(lh.rj(res_path).get("dropped", []))


def _ensure_partial_summary(
    sess: dict[str, Any], comp: dict[str, Any], budget_info: dict[str, Any], b_label: str
) -> dict[str, Any] | None:
    """Produce budget-capped partial summary (with at most 1 re-ask, then clean prefix cut)."""
    arm = "summary_m32" if b_label == "0.32" else "summary_m11"
    sid = sess["id"]
    b_cfg = budget_info["by_b"][b_label]
    N, M, W = b_cfg["N"], b_cfg["M"], b_cfg["W"]
    if b_cfg.get("overhead_exceeds_N") or budget_info["h"] > N:
        raise SystemExit(
            f"{arm} {sid}: summary overhead h={budget_info['h']} exceeds budget N={N} (T={budget_info['T']})"
        )
    base_toks = budget_info["base_tokens"]
    sum_input = partial_summary_input(sess, comp)
    prompt1 = f"{sum_input}\n\n{S_CLIN_M_TEMPLATE.format(M=M, W=W)}"

    s1 = lh.cached(
        v2dir("summaries", arm, f"{sid}.first.json"),
        lambda: claude_call(f"{arm}_sum", SUMMARIZER_V2, lh.SYSTEM_SUM, prompt1, "high"),
        max_attempts=lh.SUMMARY_ATTEMPTS,
    )
    if not s1:
        return None
    if s1.get("refusal"):
        res = {
            "ok": True,
            "refusal": s1["refusal"],
            "body": "",
            "S": 0,
            "N": N,
            "reasked": False,
            "cut": False,
            "in_tokens": s1["in_tokens"],
            "out_tokens": s1["out_tokens"],
            "retry_tokens": s1.get("retry_tokens", 0),
        }
        lh.wj(v2dir("summaries", arm, f"{sid}.final.json"), res)
        return res

    body1 = strip_summary_tags(s1["text"])
    S1 = summary_spend(sess, comp, body1, base_toks)
    reasked = False
    in_t, out_t, ret_t = s1["in_tokens"], s1["out_tokens"], s1.get("retry_tokens", 0)
    final_body, final_S = body1, S1

    if S1 > N:
        reasked = True
        reask_prompt = (
            f"{sum_input}\n\nYour earlier summary:\n{body1}\n\n"
            f"{REASK_SUMMARY_TEMPLATE.format(X=S1, M=M, W=W)}"
        )
        s2 = lh.cached(
            v2dir("summaries", arm, f"{sid}.reask.json"),
            lambda: claude_call(f"{arm}_reask", SUMMARIZER_V2, lh.SYSTEM_SUM, reask_prompt, "high"),
            max_attempts=lh.SUMMARY_ATTEMPTS,
        )
        if s2:
            in_t += s2["in_tokens"]
            out_t += s2["out_tokens"]
            ret_t += s2.get("retry_tokens", 0)
            if s2.get("refusal"):
                res = {
                    "ok": True,
                    "refusal": s2["refusal"],
                    "body": "",
                    "S": 0,
                    "N": N,
                    "reasked": True,
                    "cut": False,
                    "in_tokens": in_t,
                    "out_tokens": out_t,
                    "retry_tokens": ret_t,
                }
                lh.wj(v2dir("summaries", arm, f"{sid}.final.json"), res)
                return res
            body2 = strip_summary_tags(s2["text"])
            S2 = summary_spend(sess, comp, body2, base_toks)
            if S2 <= S1:
                final_body, final_S = body2, S2

    final_body, was_cut = cut_summary_to_budget(sess, comp, final_body, N, base_toks)
    final_S = summary_spend(sess, comp, final_body, base_toks)
    if final_S > N:
        err_res = {
            "ok": False,
            "error": f"budget_infeasible: S={final_S} > N={N}",
            "refusal": None,
            "body": "",
            "S": final_S,
            "N": N,
            "M": M,
            "reasked": reasked,
            "cut": was_cut,
            "in_tokens": in_t,
            "out_tokens": out_t,
            "retry_tokens": ret_t,
        }
        lh.wj(v2dir("summaries", arm, f"{sid}.final.json"), err_res)
        raise SystemExit(f"{arm} {sid}: summary spend S={final_S} exceeds N={N} after cut")
    res = {
        "ok": True,
        "refusal": None,
        "body": final_body,
        "S": final_S,
        "N": N,
        "M": M,
        "reasked": reasked,
        "cut": was_cut,
        "in_tokens": in_t,
        "out_tokens": out_t,
        "retry_tokens": ret_t,
    }
    lh.wj(v2dir("summaries", arm, f"{sid}.final.json"), res)
    return res


def phase_run_claude(bench: dict[str, Any], which: str, arm: str) -> None:
    if not APPROVED:
        raise SystemExit("refused: APPROVED is unset")
    if arm not in CLAUDE_ARMS:
        raise SystemExit(f"unknown Claude arm: {arm}")
    sess_list = v1_sessions(bench, which)
    budgets_all = lh.rj(v2dir(f"budgets-receipt-{which}.json"))["sessions"]
    empty_stash = v2dir("stash-empty")
    empty_stash.mkdir(parents=True, exist_ok=True)

    for s in sess_list:
        sid = s["id"]
        comp = v1_compact(sid)
        context_sha: str | None = None
        if arm == "full_t":
            context = lh.render(s["blocks"])
            prompt = f"{context}\n\n{s['P']}\n\n{lh.Q_T}"
            log = v2dir("recall-log", "claude", arm, f"{sid}.jsonl")
            tool = (empty_stash, log, None)
            sys_txt = lh.SYSTEM_TOOL
        elif arm == "stashed_t":
            context = lh.render(comp["blocks"])
            prompt = f"{context}\n\n{s['P']}\n\n{lh.Q_T}"
            log = v2dir("recall-log", "claude", arm, f"{sid}.jsonl")
            tool = (v1dir("stash", sid), log, None)
            sys_txt = lh.SYSTEM_TOOL
        elif arm == "stashed_tN":
            b32 = budgets_all[sid]["by_b"]["0.32"]
            if b32.get("pointer_exceeds_N") or budgets_all[sid]["P"] > b32["N"]:
                raise SystemExit(
                    f"stashed_tN {sid}: pointer spend P={budgets_all[sid]['P']} exceeds N={b32['N']}"
                )
            context = lh.render(comp["blocks"])
            prompt = f"{context}\n\n{s['P']}\n\n{lh.Q_T}"
            log = v2dir("recall-log", "claude", arm, f"{sid}.jsonl")
            rec_budget = int(b32["recall_budget"])
            tool = (v1dir("stash", sid), log, rec_budget)
            sys_txt = lh.SYSTEM_TOOL
        elif arm == "rag_t":
            rag = lh.rj(v2dir("rag", which, f"{sid}.json"))
            context_sha = hashlib.sha256(rag["context"].encode("utf-8")).hexdigest()
            prompt = f"{rag['context']}\n\n{s['P']}\n\n{Q_R}"
            tool = None
            sys_txt = lh.SYSTEM_NOTOOL
        else:
            b_label = "0.32" if arm == "summary_m32" else "0.11"
            summ = _ensure_partial_summary(s, comp, budgets_all[sid], b_label)
            if not summ:
                continue
            if summ.get("refusal"):
                # Summarizer refusal -> scored wrong on all 20 questions, no answer call needed.
                lh.wj(
                    v2dir("answers", "claude", arm, f"{sid}.json"),
                    {
                        "ok": True,
                        "text": "",
                        "refusal": f"summary_refusal: {summ['refusal']}",
                        "in_tokens": 0,
                        "out_tokens": 0,
                        "retry_tokens": 0,
                        "attempts": 1,
                    },
                )
                continue
            context = render_partial_summary_context(s, comp, summ["body"])
            prompt = f"{context}\n\n{s['P']}\n\n{lh.Q_0}"
            tool = None
            sys_txt = lh.SYSTEM_NOTOOL

        ans_path = v2dir("answers", "claude", arm, f"{sid}.json")
        if context_sha is not None:
            _invalidate_if_context_changed(ans_path, context_sha)

        def _call(
            p: str = prompt, st: str = sys_txt, tl=tool, csha: str | None = context_sha
        ) -> dict[str, Any]:
            if tl is not None:
                tl[1].parent.mkdir(parents=True, exist_ok=True)
                tl[1].write_text("", encoding="utf-8")
            res = claude_call(arm, lh.ANSWERER, st, p, "medium", tl)
            if csha is not None:
                res["context_sha"] = csha
            return res

        lh.cached(ans_path, _call)


def phase_run_gpt(bench: dict[str, Any], which: str, arm: str) -> None:
    if not APPROVED:
        raise SystemExit("refused: APPROVED is unset")
    if arm not in GPT_ARMS:
        raise SystemExit(f"unknown GPT arm: {arm}")
    if arm == "none":
        for t in lh.targets(bench, which):
            s = lh.rj(v1dir("sessions", f"{t}__ans_early.json"))
            prompt = f"{s['P_none']}\n\n{lh.Q_N}"
            lh.cached(
                v2dir("answers", "gpt", "none", f"{t}.json"),
                lambda p=prompt: gpt_call("gpt_none", lh.SYSTEM_NONE, p),
            )
        return
    # GPT rag_t: on D, runs on S6's kept sessions (53 in D; all 6 in pilot).
    s6_dropped = _s6_dropped_set(which)
    for s in v1_sessions(bench, which):
        sid = s["id"]
        if sid in s6_dropped:
            continue
        rag = lh.rj(v2dir("rag", which, f"{sid}.json"))
        ctx_sha = hashlib.sha256(rag["context"].encode("utf-8")).hexdigest()
        ans_path = v2dir("answers", "gpt", "rag_t", f"{sid}.json")
        _invalidate_if_context_changed(ans_path, ctx_sha)
        prompt = f"{rag['context']}\n\n{s['P']}\n\n{Q_R}"

        def _gcall(p: str = prompt, csha: str = ctx_sha) -> dict[str, Any]:
            res = gpt_call("gpt_rag_t", lh.SYSTEM_NOTOOL, p)
            res["context_sha"] = csha
            return res

        lh.cached(ans_path, _gcall)


# --- Scoring & statistics ------------------------------------------------------------------------
def bootstrap_v2(
    rows: list[dict[str, Any]],
    a: str,
    b: str,
    metric_name: str,
    *,
    alpha: float = 0.05,
    n: int = BOOT_N,
    **filt: Any,
) -> dict[str, Any]:
    # Pair strictly on (patient, condition) before clustering by patient.
    by_session: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
    for r in rows:
        key = (r["patient"], r["condition"])
        by_session.setdefault(key, {}).setdefault(r["arm"], []).append(r)

    by: dict[str, dict[str, list[dict[str, Any]]]] = {}
    paired_sessions = 0
    for (patient, _cond), arm_map in sorted(by_session.items()):
        if a in arm_map and b in arm_map:
            paired_sessions += 1
            by.setdefault(patient, {a: [], b: []})
            by[patient][a].extend(arm_map[a])
            by[patient][b].extend(arm_map[b])

    clusters = sorted(
        p
        for p in by
        if lh.metric(by[p][a], metric_name, **filt)[1] > 0
        and lh.metric(by[p][b], metric_name, **filt)[1] > 0
    )
    if not clusters:
        return {
            "diff": None,
            "lo": None,
            "hi": None,
            "clusters": 0,
            "paired_sessions": 0,
            "per_patient": {},
        }

    def diff(sample: list[str]) -> float:
        na = [lh.metric(by[p][a], metric_name, **filt) for p in sample]
        nb = [lh.metric(by[p][b], metric_name, **filt) for p in sample]
        da, db = sum(x[1] for x in na), sum(x[1] for x in nb)
        return (sum(x[0] for x in na) / da if da else 0.0) - (
            sum(x[0] for x in nb) / db if db else 0.0
        )

    rng = random.Random(SEED_V2)
    draws = sorted(diff([rng.choice(clusters) for _ in clusters]) for _ in range(n))
    lo_i = max(0, int((alpha / 2.0) * len(draws)))
    hi_i = min(len(draws) - 1, int((1.0 - alpha / 2.0) * len(draws)))
    return {
        "diff": round(diff(clusters), 4),
        "lo": round(draws[lo_i], 4),
        "hi": round(draws[hi_i], 4),
        "clusters": len(clusters),
        "paired_sessions": paired_sessions,
        "per_patient": {p: round(diff([p]), 4) for p in clusters},
    }


def classify_verdict(
    ci: dict[str, Any],
    margin: float,
    *,
    gates_ok: bool = True,
    failed_gates: list[str] | None = None,
) -> dict[str, Any]:
    """Two-part verdict from PROTOCOL.md lines 206-219, gated by clusters > 0 and V1..V8."""
    lo, hi = ci.get("lo"), ci.get("hi")
    if ci.get("clusters", 0) <= 0 or lo is None or hi is None:
        return {
            "hypothesis": "descriptive (no paired clusters)",
            "direction": "no data",
            "gates_ok": False,
            "failed_gates": list(failed_gates or []) + ["clusters_gt_0"],
        }
    if lo > 0:
        direction = "difference detected (treatment higher)"
    elif hi < 0:
        direction = "difference detected (comparator higher)"
    else:
        direction = "no difference detected"
    if not gates_ok:
        return {
            "hypothesis": "descriptive (gate failed)",
            "direction": direction,
            "gates_ok": False,
            "failed_gates": list(failed_gates or []),
        }
    if lo > margin:
        hyp = "PASS"
    elif hi < margin:
        hyp = "Contrary"
    else:
        hyp = "Inconclusive"
    return {"hypothesis": hyp, "direction": direction, "gates_ok": True, "failed_gates": []}


def phase_score(bench: dict[str, Any], which: str) -> dict[str, Any]:
    every = v1_sessions(bench, which)
    loc = v1_location(which)
    comps = {s["id"]: v1_compact(s["id"]) for s in every}
    rag_rec_path = v2dir(f"rag-receipt-{which}.json")
    rag_rec = lh.rj(rag_rec_path) if rag_rec_path.is_file() else {}

    rows: list[dict[str, Any]] = []
    present_claude = [a for a in CLAUDE_ARMS if v2dir("answers", "claude", a).is_dir()]
    present_gpt = [a for a in GPT_ARMS if v2dir("answers", "gpt", a).is_dir()]
    ok_sids_claude: dict[str, set[str]] = {a: set() for a in CLAUDE_ARMS}

    # Score Claude arms per session where ok (and matching current RAG context_sha for rag_t).
    for arm in present_claude:
        for s in every:
            p = v2dir("answers", "claude", arm, f"{s['id']}.json")
            if not p.is_file():
                continue
            ans = lh.rj(p)
            if not ans.get("ok"):
                continue
            if arm == "rag_t":
                expected_sha = _rag_context_sha(which, s["id"])
                if not expected_sha or ans.get("context_sha") != expected_sha:
                    continue
            ok_sids_claude[arm].add(s["id"])
            where = {
                r["qno"]: r.get("where") for r in loc["sessions"].get(s["id"], {}).get("rows", [])
            }
            got = lh.score_session(arm, s, bench[s["target"]], ans["text"], None, where)
            if ans.get("refusal") or (
                not comps[s["id"]]["ok"] and arm in ("stashed_t", "stashed_tN")
            ):
                got = [{**r, "correct": 0, "substring": 0} for r in got]
            rows.extend(got)

    # Reuse v1 Claude `none` (215/360 on D).
    v1_none_rows: list[dict[str, Any]] = []
    for t in lh.targets(bench, which):
        p = v1dir("answers", "none", f"{t}.json")
        if p.is_file() and lh.rj(p).get("ok"):
            v1_none_rows.extend(
                lh.score_session(
                    "none", {"target": t, "condition": "ans_early"}, bench[t], lh.rj(p)["text"]
                )
            )
    rows.extend(v1_none_rows)

    # Score GPT arms.
    gpt_rows: list[dict[str, Any]] = []
    if "none" in present_gpt:
        for t in lh.targets(bench, which):
            p = v2dir("answers", "gpt", "none", f"{t}.json")
            if p.is_file() and lh.rj(p).get("ok"):
                gpt_rows.extend(
                    lh.score_session(
                        "gpt_none",
                        {"target": t, "condition": "ans_early"},
                        bench[t],
                        lh.rj(p)["text"],
                    )
                )
    if "rag_t" in present_gpt:
        s6_dropped = _s6_dropped_set(which)
        for s in every:
            if s["id"] in s6_dropped:
                continue
            p = v2dir("answers", "gpt", "rag_t", f"{s['id']}.json")
            if not p.is_file():
                continue
            ans = lh.rj(p)
            if not ans.get("ok"):
                continue
            expected_sha = _rag_context_sha(which, s["id"])
            if not expected_sha or ans.get("context_sha") != expected_sha:
                continue
            where = {
                r["qno"]: r.get("where") for r in loc["sessions"].get(s["id"], {}).get("rows", [])
            }
            got = lh.score_session("gpt_rag_t", s, bench[s["target"]], ans["text"], None, where)
            if ans.get("refusal"):
                got = [{**r, "correct": 0, "substring": 0} for r in got]
            gpt_rows.extend(got)

    table_claude = {
        arm: {m: lh.metric([r for r in rows if r["arm"] == arm], m) for m in ("A", "E", "U", "UA")}
        for arm in [*present_claude, "none"]
    }
    table_gpt = {
        arm: {
            m: lh.metric([r for r in gpt_rows if r["arm"] == arm], m) for m in ("A", "E", "U", "UA")
        }
        for arm in sorted({r["arm"] for r in gpt_rows})
    }

    # Per-hypothesis primary tests (H4, H5, H6) + Bonferroni 98.33% CIs (S12).
    h4_95 = bootstrap_v2(rows, "stashed_t", "rag_t", "A", alpha=0.05)
    h5_95 = bootstrap_v2(rows, "stashed_t", "full_t", "A", alpha=0.05)
    h6_95 = bootstrap_v2(rows, "stashed_tN", "summary_m32", "E", alpha=0.05)
    s12_bonf = {
        "H4": bootstrap_v2(rows, "stashed_t", "rag_t", "A", alpha=0.05 / 3),
        "H5": bootstrap_v2(rows, "stashed_t", "full_t", "A", alpha=0.05 / 3),
        "H6": bootstrap_v2(rows, "stashed_tN", "summary_m32", "E", alpha=0.05 / 3),
    }

    # Gates V1..V8
    def acc(arm: str) -> float | None:
        v = table_claude.get(arm, {}).get("A", (0, 0))
        return v[0] / v[1] if v[1] else None

    def parse_rate(arm: str) -> float:
        sel = [r for r in rows if r["arm"] == arm]
        return 1.0 - sum(r["failure"] for r in sel) / len(sel) if sel else 0.0

    def v2_drop_check(arm_a: str, arm_b: str) -> dict[str, Any]:
        dropped = [
            s["id"]
            for s in every
            if s["id"] not in ok_sids_claude[arm_a] or s["id"] not in ok_sids_claude[arm_b]
        ]
        tot = len(every)
        rate = len(dropped) / tot if tot else 1.0
        return {
            "dropped": len(dropped),
            "total": tot,
            "drop_rate": round(rate, 4),
            "pass_le_005": tot > 0 and rate <= 0.05,
        }

    early_counts = loc.get("counts", {}).get("ans_early", {})
    early_tot = sum(early_counts.values())
    v3_rate = early_counts.get("stash_dependent", 0) / early_tot if early_tot else 0.0
    late_counts = loc.get("counts", {}).get("ans_late", {})
    late_tot = sum(late_counts.values())
    v3b_rate = late_counts.get("in_view", 0) / late_tot if late_tot else 0.0

    m32_finals = [
        lh.rj(v2dir("summaries", "summary_m32", f"{s['id']}.final.json"))
        for s in every
        if v2dir("summaries", "summary_m32", f"{s['id']}.final.json").is_file()
    ]
    v8_cuts = sum(1 for x in m32_finals if x.get("cut"))
    v4_path = v2dir("v4check", "result.json")

    v1_ok = (acc("full_t") or 0.0) >= 0.60
    v2_by_hyp = {
        "H4": v2_drop_check("stashed_t", "rag_t"),
        "H5": v2_drop_check("stashed_t", "full_t"),
        "H6": v2_drop_check("stashed_tN", "summary_m32"),
    }
    v3_ok = early_tot > 0 and v3_rate >= 0.80
    v3b_ok = late_tot > 0 and v3b_rate >= 0.80
    v4_ok = v4_path.is_file() and bool(lh.rj(v4_path).get("ok"))
    v5_rates = {a: round(parse_rate(a), 4) for a in present_claude}
    v5_by_hyp = {
        "H4": all(a in v5_rates and v5_rates[a] >= 0.95 for a in ("stashed_t", "rag_t")),
        "H5": all(a in v5_rates and v5_rates[a] >= 0.95 for a in ("stashed_t", "full_t")),
        "H6": all(a in v5_rates and v5_rates[a] >= 0.95 for a in ("stashed_tN", "summary_m32")),
    }
    v6_ok = (
        acc("none") is not None and acc("full_t") is not None and acc("none") < acc("full_t") - 0.10
    )
    v7_ok = bool(rag_rec.get("V7_pass_ge_080"))
    v8_ok = bool(m32_finals) and (v8_cuts / len(m32_finals)) <= 0.10

    gates = {
        "V1_full_t_ge_060": v1_ok,
        "V2_drops_by_hyp": v2_by_hyp,
        "V3_ans_early_stash_dep_ge_080": {"rate": round(v3_rate, 4), "pass": v3_ok},
        "V3b_ans_late_in_view_ge_080": {"rate": round(v3b_rate, 4), "pass": v3b_ok},
        "V4_budget_shim": v4_ok,
        "V5_parse_rates": v5_rates,
        "V5_pass_by_hyp": v5_by_hyp,
        "V6_claude_not_contaminated": v6_ok,
        "V7_rag_span_cov_ge_080": v7_ok,
        "V8_m32_cuts": {
            "cuts": v8_cuts,
            "total": len(m32_finals),
            "pass_le_10pct": v8_ok,
        },
    }

    def _gate_failures(req: dict[str, bool]) -> list[str]:
        return [k for k, ok in req.items() if not ok]

    h4_fail = _gate_failures(
        {
            "V1": v1_ok,
            "V2_H4": v2_by_hyp["H4"]["pass_le_005"],
            "V3": v3_ok,
            "V3b": v3b_ok,
            "V5_H4": v5_by_hyp["H4"],
            "V6": v6_ok,
            "V7": v7_ok,
        }
    )
    h5_fail = _gate_failures(
        {
            "V1": v1_ok,
            "V2_H5": v2_by_hyp["H5"]["pass_le_005"],
            "V3": v3_ok,
            "V3b": v3b_ok,
            "V5_H5": v5_by_hyp["H5"],
            "V6": v6_ok,
        }
    )
    h6_fail = _gate_failures(
        {
            "V1": v1_ok,
            "V2_H6": v2_by_hyp["H6"]["pass_le_005"],
            "V3": v3_ok,
            "V3b": v3b_ok,
            "V4": v4_ok,
            "V5_H6": v5_by_hyp["H6"],
            "V6": v6_ok,
            "V8": v8_ok,
        }
    )

    out = {
        "set": which,
        "seed": SEED_V2,
        "table_claude": table_claude,
        "table_gpt": table_gpt,
        "gates": gates,
        "primaries": {
            "H4_stashed_t_minus_rag_t_A": {
                **h4_95,
                "verdict": classify_verdict(
                    h4_95, -0.05, gates_ok=not h4_fail, failed_gates=h4_fail
                ),
            },
            "H5_stashed_t_minus_full_t_A": {
                **h5_95,
                "verdict": classify_verdict(
                    h5_95, -0.05, gates_ok=not h5_fail, failed_gates=h5_fail
                ),
            },
            "H6_stashed_tN_minus_summary_m32_E": {
                **h6_95,
                "verdict": classify_verdict(h6_95, 0.0, gates_ok=not h6_fail, failed_gates=h6_fail),
            },
        },
        "S12_bonferroni_9833": s12_bonf,
        "calls": {
            "claude": route_calls("claude"),
            "claude_cap": CLAUDE_CAP,
            "gpt": route_calls("gpt"),
            "gpt_cap": GPT_CAP,
        },
    }
    lh.wj(v2dir(f"results-{which}.json"), out)
    print(
        json.dumps(
            {
                k: out[k]
                for k in ("set", "table_claude", "table_gpt", "gates", "primaries", "calls")
            },
            indent=1,
        )
    )
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("phase", choices=("v4check", "select-retriever", "receipts", "run", "score"))
    ap.add_argument("--set", dest="which", choices=("pilot", "D"), default="pilot")
    ap.add_argument("--route", choices=("claude", "gpt"), default="claude")
    ap.add_argument("--arm")
    ap.add_argument("--device", default="mps")
    a = ap.parse_args(argv)

    if a.phase == "v4check":
        phase_v4check()
        return

    bench = load_v1_bench()
    if a.phase == "select-retriever":
        phase_select_retriever(bench, device=a.device)
    elif a.phase == "receipts":
        phase_receipts(bench, a.which, device=a.device)
    elif a.phase == "run":
        if not a.arm:
            raise SystemExit("run needs --arm")
        with route_lock(a.route):
            if a.route == "claude":
                phase_run_claude(bench, a.which, a.arm)
            else:
                phase_run_gpt(bench, a.which, a.arm)
    else:
        phase_score(bench, a.which)


if __name__ == "__main__":
    main()
