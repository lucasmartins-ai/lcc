"""agent-trajectories-v1 Part A: byte-level checks on every row, no model call (protocol: PROTOCOL.md here).

Reads rows.jsonl (export_rows.py) and writes only under the private root, except `summarize`, which writes the
text-free receipt and results into this directory. lcc comes from PYTHONPATH (the pin's detached worktree):

    cd <empty dir 1> && PYTHONHASHSEED=1 PYTHONPATH=<pin>/src ~/lcc/.venv/bin/python <here>/part_a.py run --pass 1
    cd <empty dir 2> && PYTHONHASHSEED=2 PYTHONPATH=<pin>/src ~/lcc/.venv/bin/python <here>/part_a.py run --pass 2
    PYTHONPATH=<pin>/src ~/lcc/.venv/bin/python <here>/part_a.py summarize

Pass 1 compacts each row in every mode and runs A1, A2, A4 and A5; pass 2 only compacts, for A3. Both resume.
"""

from __future__ import annotations

import argparse
import functools
import gzip
import hashlib
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import trajectories as T  # noqa: E402

ROOT = Path(os.environ.get("TRAJ_ROOT", Path.home() / ".lcc" / "bench" / "agent-trajectories-v1"))
GOAL = "Review this session's tool outputs."
MODES = {"lossless": ("rules", "lossless"), "stashed": ("rules", "stashed"), "auto": ("auto", "lossless")}
TOKEN_MODEL = "gpt-4.1"  # TranscriptCompactionRequest's default model; LongHealth v1 counted with it too
SEED = 20261115
BOOT_N = 2000
# Same environment for every pass: no ledger or request log, no network, the pure-Python specialist (Amendment 1).
ENV = {"LCC_LEDGER": "", "LCC_REQUEST_LOG": "", "LCC_DISABLE_RUST": "1", "HF_HUB_OFFLINE": "1",
       "TRANSFORMERS_OFFLINE": "1"}


def pin_info() -> dict:
    import lcc

    src = Path(lcc.__file__).resolve().parents[1]
    tree = src.parent
    commit = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "-C", str(tree), "status", "--porcelain"], capture_output=True, text=True).stdout
    return {"commit": commit, "clean": not dirty.strip(), "src": str(src)}


@functools.lru_cache(maxsize=65536)
def _tok(text: str) -> int:
    from lcc.token_budget.counters import count_tokens

    c = count_tokens(text, TOKEN_MODEL)
    if c.method.value != "exact":
        raise SystemExit(f"token count not exact ({c.method}); refusing to report A5")
    return c.value


def tokens(payload: list[dict]) -> int:
    """A5's measure: every message text, call input (canonical JSON) and result text, tokenized one by one."""
    n = 0
    for _role, text, calls, results in T.canon(payload):
        n += _tok(text) if text else 0
        n += sum(_tok(inp) for _, _, inp in calls) + sum(_tok(t) for _, t in results if t)
    return n


def compact(payload: list[dict], mode: str, stash: Path) -> list[dict]:
    from lcc.relevance import TranscriptCompactionRequest, compact_transcript, messages_to_payload

    provider, rules_mode = MODES[mode]
    os.environ["LCC_STASH_DIR"] = str(stash)
    r = compact_transcript(TranscriptCompactionRequest(payload=payload, question=GOAL, provider=provider,
                                                       rules_mode=rules_mode))
    return messages_to_payload(r.messages)


def blobs(stash: Path) -> list[str]:
    return sorted(p.name for p in stash.iterdir() if T.HEX64.match(p.name)) if stash.is_dir() else []


def blob_set_sha(names: list[str]) -> str:
    return hashlib.sha256("\n".join(names).encode()).hexdigest()


def lcc_verdict(mode: str, original: list[dict], compacted: list[dict]) -> int:
    from lcc.relevance.transcript_lossless import verify_lossless
    from lcc.relevance.transcript_stash import verify_stashed

    return len((verify_stashed if mode == "stashed" else verify_lossless)(original, compacted))


def run_mode(payload: list[dict], mode: str, stash: Path, full: bool) -> dict:
    shutil.rmtree(stash, ignore_errors=True)
    stash.mkdir(parents=True)
    try:
        out = compact(payload, mode, stash)
        rec = {"sha": T.payload_sha(out), "blobs": blobs(stash), "changed": T.changed_results(payload, out)}
        if not full:
            return rec
        if mode == "auto":
            rec["a2"] = T.check_a2_kept(payload, out)
        else:
            rec["a1"] = T.check_a1(payload, out, stash if mode == "stashed" else None)
            rec["a2"] = T.check_a2(payload, out)
            rec["lcc_violations"] = lcc_verdict(mode, payload, out)
        again = compact(out, mode, stash)
        rec["a4"] = T.payload_sha(again) == rec["sha"]
        rec["blobs_after_a4"] = blobs(stash) == rec["blobs"]
        rec["tok"] = tokens(out)
        return rec
    except Exception as e:  # a compaction that raises is a finding, recorded per row and mode
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    finally:
        shutil.rmtree(stash, ignore_errors=True)


def run_pass(n: int, limit: int | None, tool_rows_only: bool) -> None:
    os.environ.update(ENV)
    pin = pin_info()
    if not pin["clean"]:
        raise SystemExit(f"lcc pin {pin['src']} has a dirty tree; refusing to run")
    rows_path = ROOT / "rows.jsonl"
    out_path = ROOT / "part-a" / (f"pass{n}.jsonl" if not tool_rows_only else f"pass{n}-timing.jsonl")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out_path.exists():  # resume; an interrupted last write leaves one partial line, which is dropped
        lines = out_path.read_text(encoding="utf-8").splitlines(keepends=True)
        if lines and not lines[-1].endswith("\n"):
            lines.pop()
            out_path.write_text("".join(lines), encoding="utf-8")
        done = {json.loads(x)["traj_id"] for x in lines}
    stash_root = ROOT / "stash" / f"pass{n}"
    env = {"hashseed": os.environ.get("PYTHONHASHSEED"), "cwd": os.getcwd(), "pin": pin["commit"]}
    t0, k = time.time(), 0
    with rows_path.open(encoding="utf-8") as rows, out_path.open("a", encoding="utf-8") as out:
        for line in rows:
            row = json.loads(line)
            if row["traj_id"] in done:
                continue
            rec = {"traj_id": row["traj_id"], "repo": T.repository(row["instance_id"]), "model": row["model"], **env}
            try:
                payload = T.convert(row["instance_id"], row["messages"])
                from lcc.relevance.transcript import TranscriptError, parse_transcript

                try:
                    parse_transcript(payload)
                except TranscriptError:
                    raise T.Unconvertible("parse_transcript") from None
            except T.Unconvertible as e:
                rec["unconvertible"] = str(e)
                payload = None
            if payload is not None:
                calls = sum(len(m.get("toolUses") or []) for m in payload)
                if tool_rows_only and not calls:
                    continue
                rec["calls"] = calls
                rec["results"] = sum(len(m.get("toolResults") or []) for m in payload)
                rec["sha_c"] = T.payload_sha(payload)
                if n == 1:
                    rec["tok_c"] = tokens(payload)
                rec["modes"] = {m: run_mode(payload, m, stash_root / m, full=n == 1) for m in MODES}
            out.write(json.dumps(rec) + "\n")
            out.flush()
            k += 1
            if k % 200 == 0:
                print(f"pass {n}: {k} rows, {time.time() - t0:.0f}s", flush=True)
            if limit and k >= limit:
                break
    print(f"pass {n}: {k} rows in {time.time() - t0:.1f}s", flush=True)


# --- summary ----------------------------------------------------------------------------------------------------
def load(path: Path) -> dict[str, dict]:
    return {r["traj_id"]: r for r in map(json.loads, path.read_text().splitlines())}


def pooled_ci(rows: list[tuple[str, int, int]]) -> dict:
    """1 - sum C'/sum C, with a 95% cluster bootstrap over repositories."""
    if not rows:
        return {"pooled": None, "ci95": None, "median": None, "p10": None, "p90": None, "sessions": 0,
                "repositories": 0}
    by_repo: dict[str, list[int]] = {}
    for repo, c, cp in rows:
        acc = by_repo.setdefault(repo, [0, 0])
        acc[0] += c
        acc[1] += cp
    repos = sorted(by_repo)
    total_c = sum(v[0] for v in by_repo.values())
    point = 1 - sum(v[1] for v in by_repo.values()) / total_c if total_c else 0.0
    rng, boots = random.Random(SEED), []
    for _ in range(BOOT_N):
        pick = [by_repo[rng.choice(repos)] for _ in repos]
        c = sum(v[0] for v in pick)
        boots.append(1 - sum(v[1] for v in pick) / c if c else 0.0)
    boots.sort()
    per = sorted(1 - cp / c for _, c, cp in rows if c)
    q = lambda p: round(per[min(len(per) - 1, int(p * len(per)))], 4) if per else None  # noqa: E731
    return {"pooled": round(point, 4), "ci95": [round(boots[int(0.025 * BOOT_N)], 4),
            round(boots[int(0.975 * BOOT_N) - 1], 4)], "median": round(statistics.median(per), 4) if per else None,
            "p10": q(0.1), "p90": q(0.9), "sessions": len(rows), "repositories": len(repos)}


def summarize() -> None:
    p1, p2 = load(ROOT / "part-a" / "pass1.jsonl"), load(ROOT / "part-a" / "pass2.jsonl")
    if set(p1) != set(p2):
        raise SystemExit(f"passes cover different rows: {len(p1)} vs {len(p2)}")
    seeds = {(r["hashseed"], r["cwd"]) for r in p1.values()} | {(r["hashseed"], r["cwd"]) for r in p2.values()}
    h1 = {r["hashseed"] for r in p1.values()}
    h2 = {r["hashseed"] for r in p2.values()}
    c1 = {r["cwd"] for r in p1.values()}
    c2 = {r["cwd"] for r in p2.values()}
    if h1 & h2 or c1 & c2 or None in h1 | h2:
        raise SystemExit(f"A3 needs different PYTHONHASHSEED and cwd per pass: {sorted(map(str, seeds))}")
    moved = [t for t, r in p1.items() if r.get("sha_c") != p2[t].get("sha_c")]
    if moved:
        raise SystemExit(f"{len(moved)} rows converted differently between passes (input changed), e.g. {moved[0]}")
    pins = {r["pin"] for r in p1.values()} | {r["pin"] for r in p2.values()}
    if len(pins) != 1:
        raise SystemExit(f"passes ran on different pins: {pins}")
    unconv: dict[str, int] = {}
    conv = [r for r in p1.values() if "unconvertible" not in r]
    for r in p1.values():
        if "unconvertible" in r:
            unconv[r["unconvertible"]] = unconv.get(r["unconvertible"], 0) + 1
    strata = {"all": conv, "tool_calls": [r for r in conv if r["calls"]]}
    res: dict = {"pin": pins.pop(), "rows": len(p1), "unconvertible": unconv, "convertible": len(conv),
                 "with_tool_calls": len(strata["tool_calls"]),
                 "models": _count(r["model"] for r in p1.values()),
                 "models_with_tool_calls": _count(r["model"] for r in strata["tool_calls"]),
                 "modes": {}, "violations": []}
    for mode in MODES:
        out = {}
        for name, rows in strata.items():
            s = {"sessions": len(rows), "errors": 0, "a1": 0, "a1_normalized_results": 0, "a2": 0, "a3": 0,
                 "a4": 0, "lcc_verify": 0, "changed_any": 0, "changed_results": 0, "dropped_calls": 0,
                 "dropped_messages": 0}
            tok = []
            for r in rows:
                m1, m2 = r["modes"][mode], p2[r["traj_id"]]["modes"][mode]
                if "error" in m1 or "error" in m2:
                    s["errors"] += 1
                    _viol(res, name, mode, r, "error", -1)
                    continue
                s["changed_any"] += m1["changed"] > 0
                s["changed_results"] += m1["changed"]
                if mode == "auto":
                    s["dropped_calls"] += m1["a2"]["dropped_calls"]
                    s["dropped_messages"] += m1["a2"]["dropped_messages"]
                    a2 = m1["a2"]["violations"]
                else:
                    a2 = m1["a2"]
                    s["a1"] += bool(m1["a1"]["violations"])
                    s["a1_normalized_results"] += m1["a1"]["normalized"]
                    s["lcc_verify"] += bool(m1["lcc_violations"])
                    for v in m1["a1"]["violations"]:
                        _viol(res, name, mode, r, f"A1:{v['why']}", v["m"])
                s["a2"] += bool(a2)
                for v in a2:
                    _viol(res, name, mode, r, f"A2:{v['why']}", v["m"])
                a3 = m1["sha"] != m2["sha"] or (mode == "stashed" and m1["blobs"] != m2["blobs"])
                s["a3"] += a3
                if a3:
                    _viol(res, name, mode, r, "A3", -1)
                a4 = not (m1["a4"] and m1["blobs_after_a4"])
                s["a4"] += a4
                if a4:
                    _viol(res, name, mode, r, "A4", -1)
                tok.append((r["repo"], r["tok_c"], m1["tok"]))
            s["a5"] = pooled_ci(tok)
            repos = len({r["repo"] for r in rows})
            s["bound_if_zero"] = {"sessions": round(T.upper_bound(len(rows)), 6),
                                  "repositories": round(T.upper_bound(repos), 6), "R": repos}
            out[name] = s
        res["modes"][mode] = out
    res["violations"] = [v for v in res["violations"] if v["stratum"] == "all"]
    (HERE / "results-part-a.json").write_text(json.dumps(res, indent=1) + "\n")
    with gzip.open(HERE / "receipt-part-a.jsonl.gz", "wt", encoding="utf-8") as f:
        for r in sorted(p1.values(), key=lambda x: x["traj_id"]):
            keep = {k: r[k] for k in ("traj_id", "repo", "model", "unconvertible", "calls", "results", "sha_c",
                                      "tok_c") if k in r}
            if "modes" in r:
                keep["modes"] = {m: {"sha": v.get("sha"), "blob_set": blob_set_sha(v.get("blobs") or []),
                                     "blobs": len(v.get("blobs") or []), "changed": v.get("changed"),
                                     "tok": v.get("tok"), "error": v.get("error")} for m, v in r["modes"].items()}
            f.write(json.dumps(keep, sort_keys=True) + "\n")
    print(json.dumps({m: {k: v["tool_calls"][k] for k in ("sessions", "errors", "a1", "a2", "a3", "a4", "lcc_verify",
                                                          "changed_any", "a5")} for m, v in res["modes"].items()},
                     indent=1))


def _count(it) -> dict:
    out: dict = {}
    for x in it:
        out[x] = out.get(x, 0) + 1
    return out


def _viol(res: dict, stratum: str, mode: str, r: dict, check: str, m: int) -> None:
    res["violations"].append({"stratum": stratum, "mode": mode, "traj_id": r["traj_id"], "check": check, "m": m})


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--pass", dest="n", type=int, choices=(1, 2), required=True)
    r.add_argument("--limit", type=int)
    r.add_argument("--timing", action="store_true", help="tool-call rows only, to a separate file (not the run)")
    sub.add_parser("summarize")
    a = ap.parse_args()
    if a.cmd == "run":
        run_pass(a.n, a.limit, a.timing)
    else:
        summarize()


if __name__ == "__main__":
    main()
