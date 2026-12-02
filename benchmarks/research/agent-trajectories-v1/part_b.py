"""agent-trajectories-v1 Part B: questions about removed outputs, answered through `claude -p` (PROTOCOL.md here).

Texts (sessions, questions, options, answers, recall logs) are written only under ROOT/part-b. `receipt` and
`score` write text-free files (counts, hashes, per-item 0/1) into this directory. lcc comes from PYTHONPATH (the
pin's detached worktree), with the environment Part A used:

    LCC_LEDGER= LCC_REQUEST_LOG= LCC_DISABLE_RUST=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \\
    PYTHONPATH=<pin>/src ~/lcc/.venv/bin/python part_b.py \\
        {eligibility|draw|build --set S|audit --set S|toolcheck|run --set S|score --set S}

One driver at a time, behind a lock. Model calls go through subscription `claude -p` only, with a hard cap of
CALL_CAP calls (pilot, toolcheck and D together); a call is logged before it starts.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import gzip
import hashlib
import json
import math
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import trajectories as T  # noqa: E402

ROOT = Path(os.environ.get("TRAJ_ROOT", Path.home() / ".lcc" / "bench" / "agent-trajectories-v1"))
PB = ROOT / "part-b"
SHIM = HERE.parent / "longhealth-v1" / "recall_shim.py"  # LongHealth v1's shim, unchanged
GOAL = "Review this session's tool outputs."  # Part A's query-blind goal
SEED = 20261115
CALL_CAP = 800
TIMEOUT_S = 1200
MAX_OUTPUT = 32_000
ANSWERER, EFFORT = "claude-sonnet-5-5", "medium"
BOOT_N = 2000
TOKEN_MODEL = "gpt-4.1"
ENV = {"LCC_LEDGER": "", "LCC_REQUEST_LOG": "", "LCC_DISABLE_RUST": "1", "HF_HUB_OFFLINE": "1",
       "TRANSFORMERS_OFFLINE": "1"}

# Eligibility and generation (PROTOCOL.md, Part B; Amendment 2 pins the open details)
LINE_MIN, LINE_MAX = 12, 160
MIN_BYTES, MIN_LINES = 1024, 5
MIN_SD = MIN_IV = 3
MAX_SD = MAX_IV = 5
N_U = 2
INPUT_CHARS = 200
D_MIN, D_MAX, SD_GOAL = 100, 180, 770
PER_REPO = 2
PILOT_REPOS, PILOT_PER_REPO = 5, 2
PILOT_REPOS_FIRST = ("PyCQA__flake8", "facelessuser__soupsieve", "matthewwithanm__python-markdownify",
                     "pallets__jinja", "python-trio__trio")  # Amendment 3: the first pilot's draw, kept out of D
RECALL_MAX_CALLS = 16  # Amendment 2: up to 5 stashed targets plus line-range follow-ups (LongHealth: 8)
CONTEXT_CAP = int(os.environ.get("TRAJ_CONTEXT_CAP", "0")) or None  # Amendment 2 sets it after the toolcheck

F_TEXT = "This session does not let me tell."
RECALL_SENTENCE = "An output shown as [removed: … · lcc recall <id>] can be read with the recall tool."
Q_T = (
    "You are given a finished coding-agent session and questions about its tool outputs. " + RECALL_SENTENCE
    + " Answer every question on its own line as Q<n>: <letter>, and nothing else. Choose F only when the session "
    "does not let you tell."
)
Q_T0 = Q_T.replace(" " + RECALL_SENTENCE, "")
Q_N = (
    "Each question describes a tool output from a coding-agent session you cannot see. Pick the option most likely "
    "to appear in it. Answer every question on its own line as Q<n>: <letter>, A to E only."
)
SYSTEM_TOOL = "You answer questions about a coding-agent session from the context you are given. You have one tool, recall."
SYSTEM_NOTOOL = "You answer questions about a coding-agent session from the context you are given. You have no tools."
SYSTEM_NONE = "You answer multiple-choice questions."
# arm -> (context, recall tool, question text, letters offered)
ARMS = {
    "full_t": ("C", True, Q_T, "ABCDEF"),
    "stashed_t": ("C'", True, Q_T, "ABCDEF"),
    "stashed_0": ("C'", False, Q_T0, "ABCDEF"),
    "none": (None, False, Q_N, "ABCDE"),
}
ARM_ORDER = ("full_t", "stashed_t", "stashed_0", "none")  # session-major: a spent cap drops whole sessions
ANS_RE = re.compile(r"^[ \t*#>-]*[Qq]?(\d{1,2})[ \t*]*[:.)][ \t*]*\**\(?([A-F])\b", re.M)
LIMIT_RE = re.compile(r"hit your (?:usage )?limit|usage limit|rate.?limit|limit reached|resets? at|\b429\b", re.I)


class LimitHit(RuntimeError):
    pass


class InfraError(RuntimeError):
    def __init__(self, msg: str, usage: dict | None = None):
        super().__init__(msg)
        self.usage = usage or {}


# --- io ---------------------------------------------------------------------------------------------------------
def rj(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def wj(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def append(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


@contextlib.contextmanager
def driver_lock():
    PB.mkdir(parents=True, exist_ok=True)
    lock = PB / "driver.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise SystemExit(f"another driver holds {lock}; remove it only if no driver is running") from None
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def read_row(offset: int) -> dict:
    with (ROOT / "rows.jsonl").open("rb") as f:
        f.seek(offset)
        return json.loads(f.readline())


# --- rendering (LongHealth v1's flat form) ------------------------------------------------------------------------
def input_text(inp: dict) -> str:
    """A call input as the answerer sees it, in the rendering and in a question."""
    return json.dumps(inp, ensure_ascii=False)


def blocks_of(payload: list[dict]) -> list[dict]:
    """One block per non-empty message text, call and result; a result is labelled with its call's tool."""
    tools = {c["tool_use_id"]: c["tool"] for m in payload for c in m.get("toolUses") or []}
    out = []
    for i, m in enumerate(payload):
        if m.get("text"):
            out.append({"m": i, "role": m["role"], "kind": "text", "tool": None, "content": m["text"]})
        for c in m.get("toolUses") or []:
            out.append({"m": i, "role": m["role"], "kind": "tool_use", "tool": c["tool"],
                        "content": input_text(c["input"])})
        for r in m.get("toolResults") or []:
            out.append({"m": i, "role": m["role"], "kind": "tool_result", "tool": tools.get(r["tool_use_id"]),
                        "content": r.get("text") or ""})
    return out


def render(blocks: list[dict]) -> str:
    """Byte-for-byte LongHealth v1's `render` (a test compares them)."""
    return "\n\n".join(
        f"[m{b['m']:04d} {b['role']} {b['kind']}{' ' + b['tool'] if b['tool'] else ''}]\n{b['content']}" for b in blocks
    )


# --- session facts ----------------------------------------------------------------------------------------------
def _leaves(obj) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [x for v in obj.values() for x in _leaves(v)]
    if isinstance(obj, list):
        return [x for v in obj for x in _leaves(v)]
    return []


NUMBERED = re.compile(r"^[0-9]+[ \t]+")  # `cat -n` and the editor's views: "   253\t<code>"


def norm_line(raw: str) -> str:
    """A candidate line: stripped, without a `cat -n` line-number prefix (Amendment 2: the number would let a view's
    range in the call input rule options in or out)."""
    return NUMBERED.sub("", raw.strip(), count=1).strip()


# The editor's own template lines carry a line range or a path (Amendment 2), never an output's content.
TEMPLATE = re.compile(r"^\.\.\. eliding lines [0-9]+-[0-9]+ \.\.\.$|Here's the result of running `cat -n`")


def line_ok(s: str) -> bool:
    return LINE_MIN <= len(s) <= LINE_MAX and any(ch.isalpha() for ch in s) and not TEMPLATE.search(s)


class Session:
    """C's texts, split the ways the rules need them. "Occurs" means occurs as a substring (Amendment 2)."""

    def __init__(self, payload: list[dict]):
        self.payload = payload
        self.calls = {}  # tool_use_id -> (message number, tool, input text)
        for i, m in enumerate(payload):
            for c in m.get("toolUses") or []:
                self.calls.setdefault(c["tool_use_id"], (i, c["tool"], input_text(c["input"])))
        self.results = [(i, j, r["tool_use_id"], r.get("text") or "")
                        for i, m in enumerate(payload) for j, r in enumerate(m.get("toolResults") or [])]
        other = [m.get("text") or "" for m in payload]
        for m in payload:
            for c in m.get("toolUses") or []:
                other.append(input_text(c["input"]))
                other += _leaves(c["input"])
        self.other_blob = "\x00".join(other)
        self.results_blob = "\x00".join(t for *_, t in self.results)
        self.all_blob = self.other_blob + "\x00" + self.results_blob
        self.inputs = {input_text(c["input"]).strip() for m in payload for c in m.get("toolUses") or []}
        self.call_msgs = sorted({i for i, m in enumerate(payload) if m.get("role") == "assistant" and m.get("toolUses")})
        self._line_counts: dict[str, int] | None = None

    def line_counts(self) -> dict[str, int]:
        if self._line_counts is None:
            c: dict[str, int] = {}
            for *_, t in self.results:
                for ln in t.split("\n"):
                    s = norm_line(ln)
                    c[s] = c.get(s, 0) + 1
            self._line_counts = c
        return self._line_counts

    def unique_lines(self, text: str, first_only: bool = False, avoid: tuple[str, ...] = ()) -> list[str]:
        """Lines of one result that occur once across all results and nowhere in a message text or call input, and
        that contain none of `avoid` (the naming call's input values, Amendment 2)."""
        counts, out = self.line_counts(), []
        for s in sorted({norm_line(ln) for ln in text.split("\n")}):
            if (line_ok(s) and counts.get(s) == 1 and self.results_blob.count(s) == 1
                    and s not in self.other_blob and not names(s, avoid)):
                out.append(s)
                if first_only:
                    break
        return out

    def occurs(self, s: str) -> bool:
        memo = self.__dict__.setdefault("_occurs", {})
        if s not in memo:
            memo[s] = s in self.all_blob
        return memo[s]


def naming(inp_text: str) -> tuple[str, ...]:
    """The single-line string values (8+ characters) of a call input: a path, a command. An option that contains one
    could be told from the question's own input text (Amendment 2)."""
    try:
        leaves = _leaves(json.loads(inp_text))
    except ValueError:
        return ()
    return tuple(sorted({x.strip() for x in leaves if "\n" not in x and len(x.strip()) >= 8}))


def names(s: str, avoid: tuple[str, ...]) -> bool:
    return any(a in s for a in avoid)


CD_PREFIX = re.compile(r"^cd /testbed && ")


def input_key(tool: str, inp: str, relaxed: bool = False) -> tuple[str, ...] | None:
    """Amendment 3: which calls have "the same input". str_replace_editor: the same command and path (relaxed: the
    same path). bash: the same command, stripped, with a leading `cd /testbed && ` (the checkout root) dropped; other
    directories stay in the key (no relaxed form). Other tools: the tool and its whole input (no relaxed form)."""
    try:
        d = json.loads(inp)
    except ValueError:
        d = None
    if tool == "str_replace_editor" and isinstance(d, dict):
        path = str(d.get("path"))
        return (tool, path) if relaxed else (tool, str(d.get("command")), path)
    if tool == "bash" and isinstance(d, dict):
        return None if relaxed else (tool, CD_PREFIX.sub("", str(d.get("command", "")).strip()))
    return None if relaxed else (tool, inp.strip())


def big_enough(text: str) -> bool:
    return len(text.encode("utf-8")) >= MIN_BYTES and len(text.splitlines()) >= MIN_LINES


def classify(sess: Session, compacted: list[dict]) -> dict[str, list[tuple[int, int]]]:
    """SD / IV targets as (message, result index), sorted. SD: the result is a stash pointer in C'. IV: unchanged."""
    cp = results_map(compacted)
    out: dict[str, list[tuple[int, int]]] = {"SD": [], "IV": []}
    for i, j, rid, text in sess.results:
        if rid not in sess.calls:
            continue
        avoid = naming(sess.calls[rid][2])
        if not big_enough(text) or not sess.unique_lines(text, first_only=True, avoid=avoid):
            continue
        new = cp.get((i, j))
        if new is None:
            continue
        if new == text:
            out["IV"].append((i, j))
        elif T.STASH_RE.match(new):
            out["SD"].append((i, j))
    return out


# --- compaction -------------------------------------------------------------------------------------------------
def compact_stashed(payload: list[dict], stash: Path) -> list[dict]:
    """Part A's `stashed` call (default settings, the fixed goal) into `stash`."""
    from lcc.relevance import TranscriptCompactionRequest, compact_transcript, messages_to_payload

    shutil.rmtree(stash, ignore_errors=True)
    stash.mkdir(parents=True)
    os.environ["LCC_STASH_DIR"] = str(stash)
    r = compact_transcript(TranscriptCompactionRequest(payload=payload, question=GOAL, provider="rules",
                                                       rules_mode="stashed"))
    return messages_to_payload(r.messages)


def blob_names(stash: Path) -> list[str]:
    return sorted(p.name for p in stash.iterdir() if T.HEX64.match(p.name)) if stash.is_dir() else []


def part_a_index() -> dict[str, dict]:
    """traj_id -> Part A pass 1 facts for tool-call rows: repo, the stashed C' sha and blob list."""
    out = {}
    with (ROOT / "part-a" / "pass1.jsonl").open(encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r.get("calls"):
                st = r["modes"]["stashed"]
                out[r["traj_id"]] = {"repo": r["repo"], "sha": st.get("sha"), "blobs": st.get("blobs") or [],
                                     "tok_c": r.get("tok_c")}
    return out


def phase_eligibility() -> None:
    """Every tool-call row: its offset in rows.jsonl; rows with >= MIN_SD Part A blobs also get C' recomputed and
    their SD / IV targets counted. Resumes."""
    os.environ.update(ENV)
    pa = part_a_index()
    out_path = PB / "eligibility.jsonl"
    done = {r["traj_id"] for r in jsonl(out_path)}
    tmp_stash = PB / "stash-eligibility"
    with (ROOT / "rows.jsonl").open("rb") as f:
        while True:
            off = f.tell()
            line = f.readline()
            if not line:
                break
            row = json.loads(line)
            t = row["traj_id"]
            if t not in pa or t in done:
                continue
            rec = {"traj_id": t, "repo": pa[t]["repo"], "offset": off, "part_a_blobs": len(pa[t]["blobs"]),
                   "tok_c": pa[t]["tok_c"]}
            if len(pa[t]["blobs"]) >= MIN_SD:
                payload = T.convert(row["instance_id"], row["messages"])
                cp = compact_stashed(payload, tmp_stash)
                tg = classify(Session(payload), cp)
                rec.update(n_sd=len(tg["SD"]), n_iv=len(tg["IV"]), same_as_part_a=(
                    T.payload_sha(cp) == pa[t]["sha"] and blob_names(tmp_stash) == pa[t]["blobs"]))
                rec["tok_render_c"] = tokens(render(blocks_of(payload)))
            append(out_path, rec)
    shutil.rmtree(tmp_stash, ignore_errors=True)
    rows = jsonl(out_path)
    print(f"tool-call rows {len(rows)}, recomputed {sum('n_sd' in r for r in rows)}, eligible "
          f"{sum(eligible_base(r) for r in rows)} before the supply phase")


def eligible_base(r: dict) -> bool:
    """Amendment 2 eligibility: enough SD and IV targets, inside the context cap."""
    if r.get("n_sd", 0) < MIN_SD or r.get("n_iv", 0) < MIN_IV:
        return False
    return CONTEXT_CAP is None or r["tok_render_c"] <= CONTEXT_CAP


def eligible(r: dict) -> bool:
    """Amendment 3: also enough targets with same-input distractors (`n_sd_s`, `n_iv_s` from the supply phase)."""
    return eligible_base(r) and r.get("n_sd_s", 0) >= MIN_SD and r.get("n_iv_s", 0) >= MIN_IV


def phase_supply() -> None:
    """Amendment 3: for every Amendment 2 eligible session, C' again and the SD / IV targets that have same-input
    distractors. Grouped by repository so the pools load once. Resumes."""
    os.environ.update(ENV)
    pools = Pools()
    if len(pools.rows) != len(part_a_index()):
        raise SystemExit("eligibility covers fewer rows than Part A; finish it first")
    out_path = PB / "supply.jsonl"
    done = {r["traj_id"] for r in jsonl(out_path)}
    tmp_stash = PB / "stash-supply"
    todo = sorted((r for r in pools.rows.values() if eligible_base(r) and r["traj_id"] not in done),
                  key=lambda r: (r["repo"], r["traj_id"]))
    for r in todo:
        row = read_row(r["offset"])
        payload = T.convert(row["instance_id"], row["messages"])
        sess = Session(payload)
        tg = classify(sess, compact_stashed(payload, tmp_stash))
        sup = supplied(sess, tg, pools, r["repo"], r["traj_id"])
        append(out_path, {"traj_id": r["traj_id"], "n_sd": len(tg["SD"]), "n_iv": len(tg["IV"]),
                          "n_sd_s": len(sup["SD"]), "n_iv_s": len(sup["IV"])})
    shutil.rmtree(tmp_stash, ignore_errors=True)
    rows = jsonl(out_path)
    print(f"supply rows {len(rows)}, eligible {sum(x['n_sd_s'] >= MIN_SD and x['n_iv_s'] >= MIN_IV for x in rows)}")


def with_supply(rows: list[dict]) -> list[dict]:
    """Eligibility rows with the supply counts merged in; refuses an unfinished supply file."""
    sup = {r["traj_id"]: r for r in jsonl(PB / "supply.jsonl")}
    need = {r["traj_id"] for r in rows if eligible_base(r)}
    if need - set(sup):
        raise SystemExit(f"supply covers {len(need & set(sup))} of {len(need)} eligible rows; finish it first")
    by_id = {r["traj_id"]: r for r in rows}
    for t, x in sup.items():
        if (x["n_sd"], x["n_iv"]) != (by_id[t].get("n_sd"), by_id[t].get("n_iv")):
            raise SystemExit(f"{t}: supply recomputed different SD / IV counts")
    return [r | {k: sup[r["traj_id"]][k] for k in ("n_sd_s", "n_iv_s")} if r["traj_id"] in sup else r for r in rows]


# --- draw -------------------------------------------------------------------------------------------------------
def draw_pilot(elig: list[dict], repos: list[str] | None = None) -> list[str]:
    """Seeded pilot draw. Amendment 3 passes the five repositories of the first pilot, which stay out of D."""
    by: dict[str, list[str]] = {}
    for r in elig:
        by.setdefault(r["repo"], []).append(r["traj_id"])
    rng = random.Random(SEED)
    if repos is None:
        repos = rng.sample(sorted(k for k, v in by.items() if len(v) >= PILOT_PER_REPO), PILOT_REPOS)
    return [t for repo in repos for t in rng.sample(sorted(by.get(repo, [])), min(PILOT_PER_REPO,
                                                                                    len(by.get(repo, []))))]


def draw_d(elig: list[dict], pilot_repos: set[str]) -> tuple[list[str], dict]:
    """Amendment 2: pilot repositories are removed before the sort and shuffle."""
    info = {r["traj_id"]: r for r in elig}
    order = sorted(t for t, r in info.items() if r["repo"] not in pilot_repos)
    random.Random(SEED).shuffle(order)
    taken, per, sd = [], {}, 0
    for t in order:
        if len(taken) >= D_MIN and (sd >= SD_GOAL or len(taken) >= D_MAX):
            break
        repo = info[t]["repo"]
        if per.get(repo, 0) >= PER_REPO:
            continue
        taken.append(t)
        per[repo] = per.get(repo, 0) + 1
        sd += min(MAX_SD, info[t]["n_sd_s"])
    return taken, {"sessions": len(taken), "repositories": len(per), "sd_questions_planned": sd,
                   "power": power(sd), "walk_exhausted": len(taken) < D_MAX and sd < SD_GOAL}


def power(n_sd: int, sd: float = 0.35, deff: float = 2.0, margin: float = 0.05) -> float:
    """PROTOCOL.md Power (INFERIDO): true difference 0, one-sided 0.025 against the margin."""
    if not n_sd:
        return 0.0
    se = sd * math.sqrt(deff / n_sd)
    return round(0.5 * (1 + math.erf((margin / se - 1.959964) / math.sqrt(2))), 3)


def phase_draw() -> None:
    rows = with_supply(jsonl(PB / "eligibility.jsonl"))
    elig = [r for r in rows if eligible(r)]
    pilot = draw_pilot(elig, list(PILOT_REPOS_FIRST))
    pilot_repos = set(PILOT_REPOS_FIRST)
    d, d_info = draw_d(elig, pilot_repos)
    by_repo: dict[str, int] = {}
    for r in elig:
        by_repo[r["repo"]] = by_repo.get(r["repo"], 0) + 1
    wj(PB / "draw.json", {"pilot": pilot, "D": d, "D_info": d_info})
    summary = {
        "tool_call_rows": len(rows), "recomputed": sum("n_sd" in r for r in rows),
        "recomputed_differs_from_part_a": sorted(r["traj_id"] for r in rows if r.get("same_as_part_a") is False),
        "eligible": len(elig), "eligible_repositories": len(by_repo),
        "repositories_with_2_eligible": sum(v >= 2 for v in by_repo.values()),
        "over_context_cap": sum(1 for r in rows if r.get("n_sd", 0) >= MIN_SD and r.get("n_iv", 0) >= MIN_IV
                                and not eligible_base(r)),
        "context_cap": CONTEXT_CAP, "pilot": pilot, "pilot_repositories": sorted(pilot_repos), "D_info": d_info,
        "eligible_before_supply": sum(eligible_base(r) for r in rows),
        "sd_targets_per_eligible_session": _quantiles([r["n_sd"] for r in elig]),
        "iv_targets_per_eligible_session": _quantiles([r["n_iv"] for r in elig]),
        "sd_supplied_per_eligible_session": _quantiles([r["n_sd_s"] for r in elig]),
        "iv_supplied_per_eligible_session": _quantiles([r["n_iv_s"] for r in elig]),
    }
    with gzip.open(HERE / "eligibility-receipt.jsonl.gz", "wt", encoding="utf-8") as f:
        for r in sorted(rows, key=lambda x: x["traj_id"]):
            f.write(json.dumps({k: r[k] for k in ("traj_id", "repo", "part_a_blobs", "n_sd", "n_iv", "n_sd_s",
                                                  "n_iv_s", "same_as_part_a", "tok_render_c") if k in r}, sort_keys=True) + "\n")
    (HERE / "draw-part-b.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "pilot"}, indent=1))


def _quantiles(xs: list[int]) -> dict:
    if not xs:
        return {}
    xs = sorted(xs)
    return {"n": len(xs), "min": xs[0], "median": statistics.median(xs), "p90": xs[int(0.9 * (len(xs) - 1))],
            "max": xs[-1], "sum_capped_5": sum(min(5, x) for x in xs)}


def selected(which: str) -> list[str]:
    return rj(PB / "draw.json")["pilot" if which == "pilot" else "D"]


# --- pools ------------------------------------------------------------------------------------------------------
def pool_of(items: list[tuple[str, list[dict]]]) -> dict:
    """(traj_id, payload) pairs -> candidate lines by (traj, tool) and every call as (traj, message, tool, input
    text, output text)."""
    lines: dict[tuple[str, str], set[str]] = {}
    keyed: dict[tuple, set[str]] = {}
    calls = []
    for t, payload in items:
        s = Session(payload)
        for i, _j, rid, text in s.results:
            m, tool, inp = s.calls.get(rid, (i, None, ""))
            ok = {x for x in (norm_line(ln) for ln in text.split("\n")) if line_ok(x)}
            lines.setdefault((t, tool or ""), set()).update(ok)
            if rid in s.calls:
                for relaxed in (False, True):
                    k = input_key(tool, inp, relaxed)
                    if k is not None:
                        keyed.setdefault((t, relaxed, k), set()).update(ok)
            calls.append((t, m, tool or "", inp, text))
    spread: dict[str, set[str]] = {}
    for (t, _tool), ls in lines.items():
        for x in ls:
            spread.setdefault(x, set()).add(t)
    return {"lines": lines, "keyed": keyed, "calls": calls, "spread": spread}


class Pools:
    """Per repository, from its tool-call rows: candidate lines by tool and every call with its output."""

    def __init__(self):
        self.rows = {r["traj_id"]: r for r in jsonl(PB / "eligibility.jsonl")}
        self.by_repo: dict[str, list[str]] = {}
        for t, r in sorted(self.rows.items()):
            self.by_repo.setdefault(r["repo"], []).append(t)
        self._cache: dict[str, dict] = {}

    def repo(self, repo: str) -> dict:
        if repo not in self._cache:
            if len(self._cache) > 8:
                self._cache.pop(next(iter(self._cache)))
            items = []
            for t in self.by_repo.get(repo, []):
                row = read_row(self.rows[t]["offset"])
                items.append((t, T.convert(row["instance_id"], row["messages"])))
            self._cache[repo] = pool_of(items)
        return self._cache[repo]

    def candidates(self, repo: str, exclude_traj: str, tool: str | None) -> list[str]:
        """Sorted distinct lines of other trajectories in `repo`; tool None means any tool."""
        out: set[str] = set()
        for (t, tl), ls in self.repo(repo)["lines"].items():
            if t != exclude_traj and (tool is None or tl == tool):
                out |= ls
        return sorted(out)


    def same_input(self, repo: str, exclude_traj: str, tool: str, inp: str, relaxed: bool) -> list[str]:
        """Sorted distinct lines of the outputs of other trajectories' calls in `repo` with the same input key
        (Amendment 3)."""
        k = input_key(tool, inp, relaxed)
        if k is None:
            return []
        out: set[str] = set()
        for (t, r, kk), ls in self.repo(repo).get("keyed", {}).items():
            if t != exclude_traj and r == relaxed and kk == k:
                out |= ls
        return sorted(out)


def spread_class(k: int) -> int:
    """Amendment 4: distractors match the gold's spread class. Spread: the number of other trajectories of the
    repository whose outputs contain the line. Class: its bit length (0, 1, 2-3, 4-7, ...); exact counts left too few
    targets (offline check on 38 sessions: 5 eligible against 11)."""
    return k.bit_length()


def spread_of(pools: Pools, repo: str, traj_id: str):
    sp = pools.repo(repo).get("spread", {})
    empty: set[str] = set()

    def spread(x: str) -> int:
        ts = sp.get(x, empty)
        return len(ts) - (traj_id in ts)
    return spread


def same_input_tiers(pools: Pools, repo: str, traj_id: str, tool: str, inp: str) -> list:
    """Amendment 3: distractors come only from outputs of the same input in other trajectories of the repository:
    exact key first, then the relaxed key. No other tier."""
    exact = functools.lru_cache(None)(lambda: pools.same_input(repo, traj_id, tool, inp, False))
    relaxed = functools.lru_cache(None)(lambda: pools.same_input(repo, traj_id, tool, inp, True))
    return [exact, relaxed]


def has_supply(sess: Session, gold: str, tiers, avoid: tuple[str, ...], n: int = 4) -> bool:
    """True when draw_options can find n distractors for `gold` in `tiers`."""
    lo, hi = len(gold) / math.sqrt(2), len(gold) * math.sqrt(2)
    seen: set[str] = set()
    for tier in tiers:
        for s in tier():
            if s in seen or not (lo <= len(s) <= hi) or s == gold or names(s, avoid):
                continue
            seen.add(s)
            if not sess.occurs(s):
                n -= 1
                if n == 0:
                    return True
    return False


def supplied(sess: Session, tg: dict, pools: Pools, repo: str, traj_id: str) -> dict:
    """Amendment 3: per kind, the targets with at least one gold candidate that has 4 same-input distractors, as
    {(i, j): (golds, tiers_for, avoid)}. Amendment 4: only distractors whose spread class equals the gold's count, so
    `tiers_for(gold)` gives that gold's tiers."""
    results = {(i, j): (rid, text) for i, j, rid, text in sess.results}
    out: dict[str, dict] = {"SD": {}, "IV": {}}
    spread = spread_of(pools, repo, traj_id)

    def matched(tiers):
        by_class: dict[int, list] = {}

        def tiers_for(gold):
            c = spread_class(spread(gold))
            if c not in by_class:  # one filtered list per class and tier, shared by every gold of that class
                by_class[c] = [functools.lru_cache(None)(lambda t=t: [x for x in t() if spread_class(spread(x)) == c])
                               for t in tiers]
            return by_class[c]
        return tiers_for
    for kind in ("SD", "IV"):
        for i, j in tg[kind]:
            rid, text = results[(i, j)]
            _m, tool, inp = sess.calls[rid]
            avoid = naming(inp)
            tiers_for = matched(same_input_tiers(pools, repo, traj_id, tool, inp))
            golds = [g for g in sess.unique_lines(text, avoid=avoid) if has_supply(sess, g, tiers_for(g), avoid)]
            if golds:
                out[kind][(i, j)] = (golds, tiers_for, avoid)
    return out


def draw_options(rng: random.Random, ref: str, tiers, sess: Session, n: int = 4,
                 avoid: tuple[str, ...] = ()) -> list[str] | None:
    """n lines from the first tiers that have them: absent from C, distinct, containing none of `avoid`, and with a
    length within a factor sqrt(2) of `ref` (inside the protocol's half-to-double), so every two options are within
    a factor 2 of each other and length never singles out the reference (Codex review)."""
    picked: list[str] = []
    lo, hi = len(ref) / math.sqrt(2), len(ref) * math.sqrt(2)
    for tier in tiers:
        cand = [s for s in tier() if lo <= len(s) <= hi and s != ref and s not in picked and not names(s, avoid)]
        rng.shuffle(cand)
        for s in cand:
            if not sess.occurs(s):
                picked.append(s)
                if len(picked) == n:
                    return picked
    return None


def generate(traj_id: str, repo: str, payload: list[dict], compacted: list[dict], pools: Pools) -> dict:
    """A session's questions (PROTOCOL.md Questions; seeds and order of draws pinned by Amendment 2)."""
    sess = Session(payload)
    tg = classify(sess, compacted)
    sup = supplied(sess, tg, pools, repo, traj_id)
    rng = random.Random(f"{traj_id}:targets")
    picks = [("SD", k) for k in sorted(rng.sample(sorted(sup["SD"]), min(MAX_SD, len(sup["SD"]))))]
    picks += [("IV", k) for k in sorted(rng.sample(sorted(sup["IV"]), min(MAX_IV, len(sup["IV"]))))]
    results = {(i, j): (rid, text) for i, j, rid, text in sess.results}
    questions, problems = [], []

    for kind, (i, j) in picks:
        rid, text = results[(i, j)]
        m, tool, inp = sess.calls[rid]
        golds, tiers_for, avoid = sup[kind][(i, j)]
        gold = rng.choice(golds)
        dis = draw_options(rng, gold, tiers_for(gold), sess, avoid=avoid)
        if dis is None:
            problems.append({"kind": kind, "m": i, "why": "distractors"})
            continue
        opts = [gold, *dis]
        rng.shuffle(opts)
        questions.append({"type": kind, "m_call": m, "m_result": i, "j_result": j, "tool": tool, "input": inp,
                          "options": opts,
                          "gold": "ABCDE"[opts.index(gold)], "gold_line": gold})
    # U: a call of another trajectory of the same repository, named at an assistant message of C that has a call.
    u_msgs = rng.sample(sess.call_msgs, min(N_U, len(sess.call_msgs)))
    calls = sorted(c for c in pools.repo(repo)["calls"] if c[0] != traj_id and c[3].strip() not in sess.inputs)
    rng.shuffle(calls)
    used = set()
    for m in u_msgs:
        q = None
        for k, (t, _cm, tool, inp, out) in enumerate(calls):
            if k in used:
                continue
            avoid = naming(inp)
            lines = sorted({x for x in (norm_line(ln) for ln in out.split("\n"))
                            if line_ok(x) and not sess.occurs(x) and not names(x, avoid)})
            if len(lines) < 5:
                continue
            sub = random.Random(f"{traj_id}:u:{m}:{k}")
            anchor = sub.choice(lines)
            rest = draw_options(sub, anchor, [lambda lines=lines: lines], sess)
            if rest is None:
                continue
            used.add(k)
            opts = [anchor, *rest]
            rng.shuffle(opts)
            q = {"type": "U", "m_call": m, "tool": tool, "input": inp, "options": opts, "gold": "F",
                 "source_traj": t, "anchor": anchor}
            break
        if q is None:
            problems.append({"kind": "U", "m": m, "why": "no_source_call"})
        else:
            questions.append(q)
    random.Random(f"{traj_id}:order").shuffle(questions)
    for n, q in enumerate(questions, 1):
        q["qno"] = n
    return {"traj_id": traj_id, "repo": repo, "questions": questions, "problems": problems,
            "targets": {k: len(v) for k, v in tg.items()} | {f"{k}_supplied": len(v) for k, v in sup.items()}}


def question_text(q: dict, letters: str) -> str:
    snippet = q["input"][:INPUT_CHARS] + ("…" if len(q["input"]) > INPUT_CHARS else "")
    head = (f"Q{q['qno']}. In the output of the {q['tool']} call at m{q['m_call']:04d} (input: {snippet}), which of "
            "these lines appears?")
    opts = [f"{L}: {q['options'][k]}" for k, L in enumerate("ABCDE")]
    if "F" in letters:
        opts.append(f"F: {F_TEXT}")
    return head + "\n" + "\n".join(opts)


def questions_block(gen: dict, letters: str) -> str:
    return "Questions:\n\n" + "\n\n".join(question_text(q, letters) for q in gen["questions"])


# --- build ------------------------------------------------------------------------------------------------------
def sdir(*parts: str) -> Path:
    return PB.joinpath(*parts)


def phase_build(which: str) -> None:
    """Per selected session: C' into a kept stash (checked against Part A and by A1), then its questions."""
    os.environ.update(ENV)
    pa = part_a_index()
    pools = Pools()
    if len(pools.rows) != len(pa):
        raise SystemExit(f"eligibility covers {len(pools.rows)} of {len(pa)} tool-call rows; finish it first")
    for t in sorted(selected(which), key=lambda x: (pools.rows[x]["repo"], x)):
        out = sdir("sessions", f"{t}.json")
        if out.exists():
            continue
        row = read_row(pools.rows[t]["offset"])
        payload = T.convert(row["instance_id"], row["messages"])
        stash = sdir("stash", t)
        cp = compact_stashed(payload, stash)
        checks = {"sha_equal": T.payload_sha(cp) == pa[t]["sha"], "blobs_equal": blob_names(stash) == pa[t]["blobs"],
                  "a1": T.check_a1(payload, cp, stash)["violations"]}
        checks["ok"] = checks["sha_equal"] and checks["blobs_equal"] and not checks["a1"]
        gen = generate(t, pools.rows[t]["repo"], payload, cp, pools)
        wj(out, {"traj_id": t, "repo": pools.rows[t]["repo"], "C": payload, "Cp": cp, "checks": checks, **gen})
        print(t, "ok" if checks["ok"] else "STASH CHECK FAILED", gen["targets"],
              {k: sum(q["type"] == k for q in gen["questions"]) for k in ("SD", "IV", "U")}, gen["problems"] or "")


def load_session(t: str) -> dict:
    return rj(sdir("sessions", f"{t}.json"))


def audit_session(s: dict) -> list[str]:
    """Offline invariants, before any call: SD gold absent from C' as rendered and IV gold present; every distractor
    and U option absent from C; no U input equal to a call input of C."""
    c_text, cp_text = render(blocks_of(s["C"])), render(blocks_of(s["Cp"]))
    sess = Session(s["C"])
    bad = []
    for q in s["questions"]:
        tag = f"{s['traj_id']} Q{q['qno']} {q['type']}"
        if q["type"] in ("SD", "IV"):
            gold = q["options"]["ABCDE".index(q["gold"])]
            if c_text.count(gold) != 1:
                bad.append(f"{tag}: gold not once in C")
            if q["type"] == "SD" and gold in cp_text:
                bad.append(f"{tag}: SD gold visible in C'")
            if q["type"] == "IV" and gold not in cp_text:
                bad.append(f"{tag}: IV gold missing from C'")
            others = [o for o in q["options"] if o != gold]
        else:
            others = q["options"]
            if q["input"].strip() in sess.inputs:
                bad.append(f"{tag}: U input is a call of C")
        if any(names(o, naming(q["input"])) for o in q["options"]):
            bad.append(f"{tag}: an option contains the named input")
        if len(set(q["options"])) != 5:
            bad.append(f"{tag}: options not distinct")
        bad += [f"{tag}: option present in C" for o in others if o in c_text or sess.occurs(o)]
    return bad


def phase_audit(which: str) -> None:
    bad, n = [], 0
    for t in selected(which):
        s = load_session(t)
        bad += audit_session(s)
        n += len(s["questions"])
    wj(sdir(f"audit-{which}.json"), {"questions": n, "problems": bad})
    print(f"{which}: {n} questions, {len(bad)} problems", *bad[:20], sep="\n")
    if bad:
        raise SystemExit(1)


def location_receipt(which: str) -> dict:
    out = {"set": which, "sessions": {}}
    counts = {"SD": 0, "IV": 0, "U": 0}
    for t in selected(which):
        s = load_session(t)
        rows = []
        for q in s["questions"]:
            counts[q["type"]] += 1
            if q["type"] == "U":
                rows.append({"qno": q["qno"], "type": "U", "m": q["m_call"], "source_traj": q["source_traj"],
                             "call_sha": sha(f"{q['tool']}\x00{q['input']}"), "anchor_sha": sha(q["anchor"])})
            else:
                rows.append({"qno": q["qno"], "type": q["type"], "m": q["m_result"], "m_call": q["m_call"],
                             "gold_sha": sha(q["gold_line"])})
        out["sessions"][t] = {"repo": s["repo"], "checks": {k: v for k, v in s["checks"].items() if k != "a1"}
                              | {"a1_violations": len(s["checks"]["a1"])}, "targets": s["targets"],
                              "problems": s["problems"], "questions": rows}
    out["counts"] = counts
    out["repositories"] = len({v["repo"] for v in out["sessions"].values()})
    out["power_on_sd"] = power(counts["SD"])
    return out


def phase_receipt(which: str) -> None:
    rec = location_receipt(which)
    (HERE / f"location-receipt-{which}.json").write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: rec[k] for k in ("counts", "repositories", "power_on_sd")}))


# --- model calls ------------------------------------------------------------------------------------------------
def n_calls() -> int:
    return len(jsonl(sdir("calls.jsonl")))


def mcp_config(stash: Path, log: Path) -> dict:
    env = {"LCC_STASH_DIR": str(stash), "RECALL_LOG": str(log), "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
           "RECALL_MAX_CALLS": str(RECALL_MAX_CALLS), **ENV}
    return {"mcpServers": {"stash": {"type": "stdio", "command": sys.executable, "args": [str(SHIM)], "env": env}}}


def cli(role: str, system: str, prompt: str, tool: tuple[Path, Path] | None = None) -> dict:
    """One subscription call (LongHealth v1's flags) -> text and envelope facts. Logged before it starts."""
    if n_calls() >= CALL_CAP:
        raise SystemExit(f"call cap {CALL_CAP} reached")
    pause = os.environ.get("TRAJ_PAUSE_AT")
    if pause and n_calls() >= int(pause):
        raise SystemExit(f"pause point {pause} reached")
    append(sdir("calls.jsonl"), {"role": role, "model": ANSWERER})
    with tempfile.TemporaryDirectory(prefix="trajb-cwd-") as cwd:
        argv = ["claude", "-p", "--model", ANSWERER, "--tools", "", "--output-format", "json",
                "--no-session-persistence", "--disable-slash-commands", "--strict-mcp-config",
                "--permission-prompts", "none", "--setting-sources", "", "--exclude-dynamic-system-prompt-sections",
                "--system-prompt", system, "--effort", EFFORT]
        if tool:
            cfg = Path(cwd) / "mcp.json"
            cfg.write_text(json.dumps(mcp_config(*tool)))
            argv += ["--mcp-config", str(cfg), "--allowedTools", "mcp__stash__recall"]
        assert not any("dangerously" in a for a in argv), "never skip permissions"
        try:
            penv = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "ANTHROPIC_"))}
            penv["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(MAX_OUTPUT)
            r = subprocess.run(argv, input=prompt, capture_output=True, text=True, cwd=cwd, timeout=TIMEOUT_S + 60,
                               env=penv)
            out, err, rc = r.stdout, r.stderr, r.returncode
        except subprocess.TimeoutExpired:
            out, err, rc = "", "timeout", -9
    try:
        env = json.loads(out)
    except ValueError:
        env = None
    ok = rc == 0 and isinstance(env, dict) and not env.get("is_error") and isinstance(env.get("result"), str)
    usage = usage_of(env) if isinstance(env, dict) else {}
    split = ok and tool is None and (env.get("num_turns") or 1) > 1
    append(sdir("calls-done.jsonl"), {"role": role, "ok": ok and not split, "rc": rc})
    if split:
        raise InfraError(f"{role}: reply split over {env['num_turns']} turns without tools", usage)
    if not ok:
        msg = f"{out[-2000:]}\n{err[-2000:]}"
        if LIMIT_RE.search(msg):
            raise LimitHit(LIMIT_RE.search(msg).group(0))
        raise InfraError(f"{role}: exit {rc}: {msg[-300:]}", usage)
    return {"text": env["result"], "turns": env.get("num_turns"), "stop_reason": env.get("stop_reason"),
            "models": sorted(env.get("modelUsage") or {}), "model_usage": env.get("modelUsage"), "usage": usage}


def usage_of(env: dict) -> dict:
    u = env.get("usage") or {}
    return {"input": u.get("input_tokens") or 0, "cache_write": u.get("cache_creation_input_tokens") or 0,
            "cache_read": u.get("cache_read_input_tokens") or 0, "output": u.get("output_tokens") or 0}


def _add(a: dict, b: dict) -> dict:
    return {k: a.get(k, 0) + b.get(k, 0) for k in set(a) | set(b)}


def cached(path: Path, fn, max_attempts: int = 3) -> dict | None:
    """LongHealth v1's rule: infrastructure failures and usage limits are retried up to max_attempts in all, 2 per
    run; a usage limit stops the driver. Model answers, refusals included, are never retried."""
    prev = rj(path) if path.exists() else None
    if prev and prev.get("ok"):
        return prev
    attempts = prev["attempts"] if prev else 0
    wasted = prev.get("retry_usage", {}) if prev else {}
    for _ in range(2):
        if attempts >= max_attempts:
            break
        attempts += 1
        # recorded before the call: an interrupted attempt still counts toward max_attempts
        wj(path, {"ok": False, "attempts": attempts, "error": "started", "retry_usage": wasted,
                  "max_attempts": max_attempts})
        try:
            res = {"ok": True, "attempts": attempts, **fn(), "retry_usage": wasted, "max_attempts": max_attempts}
            wj(path, res)
            return res
        except InfraError as e:
            wasted = _add(wasted, e.usage)
            wj(path, {"ok": False, "attempts": attempts, "error": str(e)[:300], "retry_usage": wasted,
                      "max_attempts": max_attempts})
        except LimitHit as e:
            wj(path, {"ok": False, "attempts": attempts, "error": f"usage limit: {e}", "retry_usage": wasted,
                      "max_attempts": max_attempts})
            raise SystemExit(f"usage limit ({e}); rerun after the reset, the cache resumes") from None
    return None


def phase_toolcheck() -> None:
    """V4: through the real CLI path, a scripted recall of a known id returns its bytes (one call)."""
    os.environ.update(ENV)
    from lcc.relevance.transcript_stash import put

    stash, log = sdir("toolcheck", "stash"), sdir("toolcheck", "recall.jsonl")
    stash.mkdir(parents=True, exist_ok=True)
    os.environ["LCC_STASH_DIR"] = str(stash)
    secret = f"agent-trajectories-v1 toolcheck {hashlib.sha256(str(SEED).encode()).hexdigest()}"
    digest = put(secret)
    prompt = f"Call the recall tool with id {digest[:12]} and reply with exactly the text it returns, nothing else."
    def call():
        log.write_text("")  # only for a fresh attempt: a cached answer keeps the log it was made with
        return cli("toolcheck", SYSTEM_TOOL, prompt, (stash, log))

    res = cached(sdir("toolcheck", "answer.json"), call)
    ok = bool(res) and secret in res["text"] and any(r.get("ok") for r in jsonl(log))
    windows = {m: (v or {}).get("contextWindow") for m, v in ((res or {}).get("model_usage") or {}).items()}
    wj(sdir("toolcheck", "result.json"), {"ok": ok, "models": (res or {}).get("models"), "context_windows": windows})
    print("V4", "pass" if ok else "FAIL", windows)


def prompt_for(arm: str, s: dict) -> str:
    ctx, _tool, qtext, letters = ARMS[arm]
    qs = questions_block(s, letters)
    if ctx is None:
        return f"{qs}\n\n{qtext}"
    return f"{render(blocks_of(s['C'] if ctx == 'C' else s['Cp']))}\n\n{qs}\n\n{qtext}"


def phase_run(which: str, arms: tuple[str, ...] = ARM_ORDER) -> None:
    if not (sdir(f"audit-{which}.json").exists() and not rj(sdir(f"audit-{which}.json"))["problems"]):
        raise SystemExit(f"run `audit --set {which}` first; it must report 0 problems")
    if which == "D" and not (HERE / "location-receipt-D.json").exists():
        raise SystemExit("write and commit the D location receipt before any D answer")
    for t in selected(which):
        s = load_session(t)
        if "SD_supplied" not in s["targets"]:
            raise SystemExit(f"{t}: built before Amendment 3; move the old session and answers away and rebuild")
        for arm in arms:
            _ctx, tool, _q, _letters = ARMS[arm]
            prompt = prompt_for(arm, s)
            use = (sdir("stash", t), sdir("recall-log", arm, f"{t}.jsonl")) if tool else None
            system = SYSTEM_NONE if arm == "none" else SYSTEM_TOOL if tool else SYSTEM_NOTOOL

            def call(prompt=prompt, use=use, system=system, arm=arm):
                if use:
                    use[1].parent.mkdir(parents=True, exist_ok=True)
                    use[1].write_text("")
                return cli(arm, system, prompt, use)

            cached(sdir("answers", arm, f"{t}.json"), call)
        print(t, {a: status_of(sdir("answers", a, f"{t}.json")) for a in arms}, f"calls {n_calls()}/{CALL_CAP}",
              flush=True)


# --- scoring ----------------------------------------------------------------------------------------------------
def parse_answers(text: str) -> dict[int, str]:
    """question number -> letter; the first line for a number wins."""
    out: dict[int, str] = {}
    for m in ANS_RE.finditer(text or ""):
        out.setdefault(int(m.group(1)), m.group(2))
    return out


def score_session(arm: str, s: dict, text: str) -> list[dict]:
    got = parse_answers(text)
    rows = []
    for q in s["questions"]:
        if arm == "none" and q["type"] == "U":
            continue  # `none` offers A-E only: a U question has no right answer there
        letter = got.get(q["qno"])
        rows.append({"traj_id": s["traj_id"], "repo": s["repo"], "qno": q["qno"], "arm": arm, "type": q["type"],
                     "correct": int(letter == q["gold"]), "parsed": int(letter is not None),
                     "answered_ae": int(letter in tuple("ABCDE"))})
    return rows


def status_of(path: Path) -> str:
    if not path.exists():
        return "pending"
    r = rj(path)
    return "ok" if r.get("ok") else "terminal" if r.get("attempts", 0) >= r.get("max_attempts", 3) else "pending"


def metric(rows: list[dict], name: str) -> tuple[int, int]:
    if name in ("SD", "IV"):
        sel = [r for r in rows if r["type"] == name]
        return sum(r["correct"] for r in sel), len(sel)
    if name == "A":
        sel = [r for r in rows if r["type"] in ("SD", "IV")]
        return sum(r["correct"] for r in sel), len(sel)
    sel = [r for r in rows if r["type"] == "U"]
    return sum(r["correct" if name == "U" else "answered_ae"] for r in sel), len(sel)


def rate(x: tuple[int, int]) -> float | None:
    return round(x[0] / x[1], 4) if x[1] else None


def bootstrap(rows: list[dict], a: str, b: str, name: str, n: int = BOOT_N) -> dict:
    """Paired cluster bootstrap over repositories of pooled(a) − pooled(b) on `name`."""
    by: dict[str, dict[str, list[dict]]] = {}
    for r in rows:
        by.setdefault(r["repo"], {}).setdefault(r["arm"], []).append(r)
    clusters = sorted(p for p, arms in by.items() if a in arms and b in arms)

    def diff(sample):
        na = [metric(by[p][a], name) for p in sample]
        nb = [metric(by[p][b], name) for p in sample]
        da, db = sum(x[1] for x in na), sum(x[1] for x in nb)
        return (sum(x[0] for x in na) / da if da else 0.0) - (sum(x[0] for x in nb) / db if db else 0.0)

    rng = random.Random(SEED)
    draws = sorted(diff([rng.choice(clusters) for _ in clusters]) for _ in range(n)) if clusters else [0.0]
    return {"diff": round(diff(clusters), 4), "lo": round(draws[int(0.025 * len(draws))], 4),
            "hi": round(draws[min(len(draws) - 1, int(0.975 * len(draws)))], 4), "clusters": len(clusters),
            "per_repository": {p: round(diff([p]), 4) for p in clusters}}


@functools.lru_cache(maxsize=65536)
def tokens(text: str) -> int:
    from lcc.token_budget.counters import count_tokens

    return count_tokens(text, TOKEN_MODEL).value


def results_map(payload: list[dict]) -> dict[tuple[int, int], str]:
    return {(i, j): r.get("text") or "" for i, m in enumerate(payload) for j, r in enumerate(m.get("toolResults") or [])}


def recall_behaviour(arm: str, kept: list[dict]) -> dict:
    """R1–R6 (LongHealth v1, "gold" read as "the target result"): behaviour only, never an outcome."""
    needed = hit = calls = ok_calls = target_calls = cap = zero = 0
    recalled_tok = stashed_tok = 0
    errors: dict[str, int] = {}
    ratios = []
    for s in kept:
        log = jsonl(sdir("recall-log", arm, f"{s['traj_id']}.jsonl"))
        ok = [r for r in log if r.get("ok")]
        res, cp = results_map(s["C"]), results_map(s["Cp"])
        sd_shas = {q["qno"]: sha(res[(q["m_result"], q["j_result"])])[:12] for q in s["questions"] if q["type"] == "SD"}
        needed += len(sd_shas)
        got = {str(c.get("id") or "")[:12] for c in ok}
        hit += sum(v in got for v in sd_shas.values())
        calls += len(log)
        ok_calls += len(ok)
        target_calls += sum(str(c.get("id") or "")[:12] in set(sd_shas.values()) for c in ok)
        cap += any(r.get("error") == "cap" for r in log)
        zero += not log
        for r in log:
            if not r.get("ok"):
                k = str(r.get("error", "?"))[:40]
                errors[k] = errors.get(k, 0) + 1
        stashed_tok += sum(tokens(t) for k, t in res.items() if T.STASH_RE.match(cp.get(k, "")))
        rt = sum(c.get("tokens") or 0 for c in ok)
        recalled_tok += rt
        ctx = render(blocks_of(s["C"] if arm == "full_t" else s["Cp"]))
        ratios.append((tokens(ctx) + rt) / max(1, tokens(render(blocks_of(s["C"])))))
    n = max(1, len(kept))
    return {"R1_needed_recall": round(hit / max(1, needed), 4), "R1_n": needed,
            "R2_precision": round(target_calls / max(1, ok_calls), 4), "R3_calls_per_session": round(calls / n, 3),
            "R3_ok_calls_per_session": round(ok_calls / n, 3), "R3_share_zero": round(zero / n, 4),
            "R3_share_cap": round(cap / n, 4), "R4_recalled_over_stashed": round(recalled_tok / max(1, stashed_tok), 4),
            "R5_restored_context_median": round(statistics.median(ratios), 4) if ratios else None, "R6_errors": errors}


def phase_score(which: str) -> None:
    every = selected(which)
    status = {t: {a: status_of(sdir("answers", a, f"{t}.json")) for a in ARM_ORDER} for t in every}
    cap_spent = n_calls() >= CALL_CAP
    if cap_spent:
        status = {t: {a: "terminal" if x == "pending" else x for a, x in st.items()} for t, st in status.items()}
    pending = [t for t, st in status.items() if "pending" in st.values()]
    complete = not pending
    kept_ids = [t for t in every if all(x == "ok" for x in status[t].values())]
    dropped = [t for t in every if "terminal" in status[t].values()]
    sessions = {t: load_session(t) for t in every}
    kept = [sessions[t] for t in kept_ids]
    rows: list[dict] = []
    for s in kept:
        for arm in ARM_ORDER:
            got = score_session(arm, s, rj(sdir("answers", arm, f"{s['traj_id']}.json"))["text"])
            if arm == "stashed_t" and not s["checks"]["ok"]:  # broken stash contract: a treatment failure
                got = [{**r, "correct": 0} for r in got]
            rows += got
    table = {arm: {m: rate(metric([r for r in rows if r["arm"] == arm], m)) for m in ("SD", "IV", "A", "U", "UA")}
             | {"n": {m: metric([r for r in rows if r["arm"] == arm], m)[1] for m in ("SD", "IV", "U")}}
             for arm in ARM_ORDER}

    def parse_rate(arm):
        sel = [r for r in rows if r["arm"] == arm]
        return round(sum(r["parsed"] for r in sel) / len(sel), 4) if sel else 0.0

    tc = sdir("toolcheck", "result.json")
    none_a = table["none"]["A"]
    gates = {
        "V1": (table["full_t"]["SD"] or 0) >= 0.60,
        "V2": bool(every) and len(dropped) <= 0.05 * len(every),
        "V3": none_a is not None and none_a <= 0.35,
        "V4": tc.exists() and rj(tc)["ok"],
        "V5": all(parse_rate(a) >= 0.95 for a in ARM_ORDER),
        "V6": table["stashed_0"]["SD"] is not None and table["stashed_0"]["SD"] <= 0.35,
    }
    tests = {"H1": bootstrap(rows, "stashed_t", "full_t", "SD")}
    secondary = {
        "S1_IV": bootstrap(rows, "stashed_t", "full_t", "IV"),
        "S2_A": bootstrap(rows, "stashed_t", "full_t", "A"),
        "S3_U": bootstrap(rows, "stashed_t", "full_t", "U"),
        "S3_UA": bootstrap(rows, "stashed_t", "full_t", "UA"),
        "stashed_t_minus_stashed_0_SD": bootstrap(rows, "stashed_t", "stashed_0", "SD"),
        "S4_recall": {arm: recall_behaviour(arm, kept) for arm in ("full_t", "stashed_t")},
    }
    usage: dict[str, dict] = {}
    for f in sdir("answers").glob("*/*.json") if sdir("answers").is_dir() else ():
        if f.stem in every:
            r = rj(f)
            usage[f.parent.name] = _add(usage.get(f.parent.name, {}), _add(r.get("usage") or {}, r.get("retry_usage") or {}))
    sizes = {"C_tokens": sum(tokens(render(blocks_of(s["C"]))) for s in kept),
             "C_prime_tokens": sum(tokens(render(blocks_of(s["Cp"]))) for s in kept),
             "cumulative_usage": usage}
    verdict = None
    if complete and all(gates.values()):
        verdict = {"H1": tests["H1"]["lo"] > -0.05}
    res = {"set": which, "complete": complete, "pending": len(pending), "sessions": len(every), "kept": len(kept),
           "dropped": dropped, "repositories": len({s["repo"] for s in kept}), "calls_used": n_calls(),
           "call_cap": CALL_CAP, "table": table, "parse_rate": {a: parse_rate(a) for a in ARM_ORDER},
           "gates": gates, "tests": tests, "verdict": verdict, "secondary": secondary, "sizes": sizes,
           "stash_checks_failed": sorted(s["traj_id"] for s in kept if not s["checks"]["ok"]),
           "answer_models": sorted({m for f in sdir("answers").glob("*/*.json") if f.stem in every
                                    for m in rj(f).get("models") or []}) if sdir("answers").is_dir() else [],
           "items": [{k: r[k] for k in ("traj_id", "qno", "arm", "type", "correct", "parsed")} for r in rows]}
    name = "results.json" if which == "D" else f"results-{which}.json"
    (HERE / name).write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps({k: res[k] for k in ("complete", "kept", "dropped", "calls_used", "table", "parse_rate", "gates",
                                          "tests", "verdict")}, indent=1))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=("eligibility", "supply", "draw", "build", "audit", "receipt", "toolcheck", "run", "score"))
    ap.add_argument("--set", dest="which", choices=("pilot", "D"), default="pilot")
    ap.add_argument("--arm", choices=ARM_ORDER, action="append")
    a = ap.parse_args(argv)
    os.environ.update(ENV)
    with driver_lock():
        if a.phase == "eligibility":
            phase_eligibility()
        elif a.phase == "supply":
            phase_supply()
        elif a.phase == "draw":
            phase_draw()
        elif a.phase == "build":
            phase_build(a.which)
        elif a.phase == "audit":
            phase_audit(a.which)
        elif a.phase == "receipt":
            phase_receipt(a.which)
        elif a.phase == "toolcheck":
            phase_toolcheck()
        elif a.phase == "run":
            phase_run(a.which, tuple(a.arm) if a.arm else ARM_ORDER)
        elif a.phase == "score":
            phase_score(a.which)


if __name__ == "__main__":
    main()
