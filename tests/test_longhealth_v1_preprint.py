"""PREPRINT.md (benchmarks/research/longhealth-v1) quotes only numbers the studies' files hold.

The result tables are checked cell by cell against results.json (v1) and ../longhealth-v2/results.json (Study 2).
Every other number in the prose must be derivable from those files, the receipts, the two negative studies' JSON
(intake-distill-v1/stats.json, encoder-ceiling-2026-11-05/results.json), or appear in the studies' own reports.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parents[1] / "benchmarks" / "research" / "longhealth-v1"
DOC = (HERE / "PREPRINT.md").read_text(encoding="utf-8")
RES = json.loads((HERE / "results.json").read_text(encoding="utf-8"))
REC = json.loads((HERE / "location-receipt-D.json").read_text(encoding="utf-8"))
RESEARCH = HERE.parent
V2_DIR = RESEARCH / "longhealth-v2"
INTAKE_DIR = RESEARCH / "intake-distill-v1"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


V2 = _load(V2_DIR / "results.json")
V2_RAG = _load(V2_DIR / "rag-receipt-D.json")
V2_SEL = _load(V2_DIR / "rag-selection-pilot.json")
INTAKE = _load(INTAKE_DIR / "stats.json")
ENC = _load(RESEARCH / "encoder-ceiling-2026-11-05" / "results.json")
ARMS = ("none", "full_t", "stashed_t", "stashed_0", "summary_s", "summary_clin", "stashed_v")
MINUS = "−"
# A number token: optional sign, thousands commas, decimals, an optional "/n". Not part of a word, id or hash.
NUM = re.compile(r"(?<![\w.,/-])[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:/\d+)?(?![\w/])")


def nums(text: str) -> list[str]:
    """Number tokens of `text`, an ASCII minus sign read as the Unicode one."""
    return [MINUS + t[1:] if t.startswith("-") else t for t in NUM.findall(text)]


def frac(kn: list[int]) -> str:
    k, n = kn
    return f"{k}/{n} = {k / n:.3f}" if n else "n/a"


def pp(x: float, sign: bool = True) -> set[str]:
    """Percentage points as RESULTS.md writes them: one decimal, Unicode minus, zero unsigned.

    results.json keeps 4 decimals, so a value such as -0.0045 sits on a half and RESULTS.md may show either -0.4 or
    -0.5 (it rounded the unrounded value). Both roundings are accepted, nothing else.
    """
    d = Decimal(str(x)) * 100
    out = set()
    for v in (float(d), float(d.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))):
        s = f"{v:{'+' if sign else ''}.1f}".replace("-", MINUS)
        out.add("0.0" if s.lstrip("+" + MINUS) == "0.0" else s)
    return out


def pp2(x: float) -> set[str]:
    """Percentage points with two decimals, as Study 2 writes them (results.json keeps 4 decimals, so exact)."""
    s = f"{float(Decimal(str(x)) * 100):+.2f}".replace("-", MINUS)
    return {s, s.lstrip("+")}


def raw4(x: float) -> set[str]:
    """A 4-decimal AUC difference, signed, as the encoder study writes it."""
    s = f"{x:+.4f}".replace("-", MINUS)
    return {s, s.lstrip("+")}


def same2(text: str, *values: float) -> bool:
    got = nums(text)
    return len(got) == len(values) and all(g in pp2(v) for g, v in zip(got, values, strict=True))


def same(text: str, *values: float) -> bool:
    """The numbers in `text` are `values` in points, in order (a positive value may drop its plus sign)."""
    got = nums(text)
    return len(got) == len(values) and all(
        g in pp(v) | pp(v, sign=False) for g, v in zip(got, values, strict=True)
    )


def table(caption: str) -> dict[str, list[str]]:
    """Body rows of the pipe table under `Table: <caption>`, keyed by the first cell without backticks."""
    lines = DOC.splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith(f"Table: {caption}"))
    while not lines[i].startswith("|"):
        i += 1
    rows = []
    while i < len(lines) and lines[i].startswith("|"):
        rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
        i += 1
    return {r[0].strip("`"): r[1:] for r in rows[2:]}  # header and separator dropped


def by_condition() -> dict[tuple[str, str], list[int]]:
    correct, n = Counter(), Counter()
    for it in RES["items"]:
        correct[it["arm"], it["condition"]] += it["correct"]
        n[it["arm"], it["condition"]] += 1
    return {k: [correct[k], n[k]] for k in n}


def test_accuracy_table():
    rows = table("Accuracy by arm")
    assert set(rows) == set(ARMS)
    for arm, cells in rows.items():
        t = RES["table"][arm]
        assert cells == [
            frac(t["A"]),
            frac(t["E"]),
            *(f"{k}/{n}" if n else "n/a" for k, n in (t["U"], t["UA"])),
        ], arm


def test_condition_table():
    got = by_condition()
    rows = table("Accuracy (A) by condition")
    assert set(rows) == set(ARMS) - {"none"}
    for arm, cells in rows.items():
        early, late = got[arm, "ans_early"], got[arm, "ans_late"]
        assert [early[0] + late[0], early[1] + late[1]] == RES["table"][arm]["A"], arm
        assert cells == [frac(early), frac(late)], arm


def test_primary_contrasts_and_verdicts():
    rows = table("Primary contrasts")
    tests, verdict = RES["tests"], RES["verdict"]
    for label, key in {
        "H1": "H1",
        "H2, generic": "H2_s",
        "H2, clinical": "H2_clin",
        "H3, UA": "H3_UA",
        "H3, A": "H3_A",
    }.items():
        t = tests[key]
        assert same(rows[label][2], t["diff"]) and same(rows[label][3], t["lo"], t["hi"]), label
    lo = {k: tests[k]["lo"] for k in tests}
    assert verdict == {"H1": lo["H1"] > -0.05, "H2": lo["H2_s"] > 0 and lo["H2_clin"] > 0}
    assert rows["H1"][-1] == ("**PASS**" if verdict["H1"] else "**FAIL**")
    assert rows["H2"][-1] == ("**PASS**" if verdict["H2"] else "**FAIL**")
    assert rows["H2, generic"][-1] == ("met" if lo["H2_s"] > 0 else "not met")
    assert rows["H2, clinical"][-1] == ("met" if lo["H2_clin"] > 0 else "not met")


def test_secondary_table():
    sec = RES["secondary"]
    s2, s3, s4 = sec["S2_by_condition"], sec["S3_full_vs_summaries"], sec["S4_substring_rule"]
    assert s3["summary_s_U"] == s3["summary_clin_U"]  # one row covers both
    rows = [sec["S1_tool_effect_stash_dependent"]]
    rows += [s2[c][k] for c in ("ans_early", "ans_late") for k in ("H1", "H2_s", "H2_clin", "H3_A")]
    rows += [(s3[f"{s}_A"], s3[f"{s}_E"]) for s in ("summary_s", "summary_clin")]
    rows += [s3["summary_s_U"]] + [s4[k] for k in ("H1", "H2_s", "H2_clin", "H3_A")]
    cells = [c[0] for c in table("Secondary contrasts").values()]
    assert len(cells) == len(rows)
    for cell, row in zip(cells, rows, strict=True):
        ts = row if isinstance(row, tuple) else (row,)
        assert same(cell, *(v for t in ts for v in (t["diff"], t["lo"], t["hi"]))), cell


def test_gates_table():
    rows = table("Validity gates")
    assert all(RES["gates"].values()) and len(rows) == len(RES["gates"])
    assert all(cells[-1].startswith("pass") for cells in rows.values())
    full_a, none_a = RES["table"]["full_t"]["A"], RES["table"]["none"]["A"]
    assert frac(full_a) in rows["V1"][-1]
    assert f"{frac(none_a)} against {full_a[0] / full_a[1] - 0.10:.3f}" in rows["V6"][-1]
    assert f"{len(RES['dropped'])} of {len(REC['sessions'])}" in rows["V2"][-1]


def test_recall_table():
    r = RES["secondary"]["S1_recall_behaviour"]["stashed_t"]
    assert list(r["R6_errors"]) == ["cap"]
    want = [
        f"{r['R1_needed_recall']:.3f}",
        f"{r['R2_precision']:.3f}",
        f"{r['R3_calls_per_session']:.2f} / {r['R3_ok_calls_per_session']:.2f}",
        f"{r['R3_share_zero']:.2f} / {r['R3_share_cap']:.2f}",
        f"{r['R4_recalled_over_stashed']:.3f}",
        f"{r['R5_restored_context_median']:.3f}",
        f"{r['R6_errors']['cap']}, all of type `cap`",
    ]
    assert [cells[0] for cells in table("Recall behaviour").values()] == want


def test_verifier_table_against_results():
    rows = table("The verifier loop")
    final = by_condition()
    s5 = RES["secondary"]["S5_first_pass_catches"]
    conds = ("ans_early", "ans_late", "unans")
    assert rows["First-pass catches"] == [str(sum(s5[c]["catches"].values())) for c in conds]
    assert [c.split(" to ")[1] for c in rows["Correct lines, first pass to final"]] == [
        str(final["stashed_v", c][0]) for c in conds
    ]


def test_headline_claims_in_context():
    """The numbers in the abstract's and the results' key sentences are the right ones, not just numbers that exist."""
    tests, sec = RES["tests"], RES["secondary"]
    s1, s3 = sec["S1_tool_effect_stash_dependent"], sec["S3_full_vs_summaries"]

    def trio(t: dict) -> tuple[float, float, float]:
        return t["diff"], t["lo"], t["hi"]

    def check(pattern: str, *values: float) -> None:
        hits = re.findall(pattern.replace(" ", r"\s+"), DOC)
        assert hits, pattern
        for hit in hits:
            assert same(" ".join(hit) if isinstance(hit, tuple) else hit, *values), (pattern, hit)

    a = {arm: RES["table"][arm]["A"] for arm in ("stashed_t", "full_t")}
    short = (
        "With recall over its stash, the stashed context answered as well as the full context: "
        f"{a['stashed_t'][0] / a['stashed_t'][1]:.3f} against {a['full_t'][0] / a['full_t'][1]:.3f}, "
        "CI well inside the 5-point margin."
    )  # the H1 wording gateClaim passed, in the abstract and in the results
    assert len(re.findall(re.escape(short).replace(r"\ ", r"\s+"), DOC)) == 2
    check(r"generic summary by (\S+) points \(95% CI (\S+) to (\S+)\)", *trio(tests["H2_s"]))
    check(r"clinical summary by (\S+) points \(95% CI (\S+) to (\S+)\)", *trio(tests["H2_clin"]))
    check(r"scored (\S+) points higher on exact values", tests["H2_s"]["diff"])
    check(r"difference was (\S+) points with a CI from (\S+) to (\S+),", *trio(tests["H2_clin"]))
    check(r"led it by (\S+) points", tests["H2_clin"]["diff"])
    check(r"cost (\S+) points of (?:accuracy|A)", -tests["H3_A"]["diff"])
    check(r"stash-dependent questions at (\S+) points \((\S+) to (\S+)\)", *trio(s1))
    check(
        r"`full_t − summary_clin` at (\S+) points on A \((\S+) to (\S+)\) and (\S+) on E \((\S+) to (\S+)\)",
        *trio(s3["summary_clin_A"]),
        *trio(s3["summary_clin_E"]),
    )
    check(r"trailed the full context by (\S+) points", s3["summary_clin_E"]["diff"])
    stashed_0_early = by_condition()["stashed_0", "ans_early"]
    assert f"fell to {stashed_0_early[0]}/{stashed_0_early[1]}" in DOC


def test_result_prose_in_context():
    """Each result number in the prose is tied to its own field, so a number moved to the wrong metric fails."""
    res = (HERE / "RESULTS.md").read_text(encoding="utf-8")
    sizes, sec = RES["sizes"], RES["secondary"]
    recall = sec["S1_recall_behaviour"]["stashed_t"]
    cond = by_condition()
    kept = len({(i["patient"], i["condition"]) for i in RES["items"] if i["arm"] == "stashed_t"})
    built = len(REC["sessions"])
    ratio = f"{sizes['C_prime_tokens'] / sizes['C_tokens']:.3f}"
    restored = f"{recall['R5_restored_context_median']:.3f}"
    cohort = sizes["cumulative_usage_cohort_tokens"]

    def found(pattern: str, text: str = DOC) -> list[tuple[str, ...]]:
        hits = re.findall(pattern.replace(" ", r"\s+"), text)
        assert hits, pattern
        return [h if isinstance(h, tuple) else (h,) for h in hits]

    def exact(pattern: str, *want: object) -> None:
        for hit in found(pattern):
            assert list(hit) == [str(w) for w in want], (pattern, hit)

    exact(
        r"(\d+) target patients in three conditions, (\d+) sessions, (\d+) of them scored",
        len(RES["tests"]["H1"]["per_patient"]),
        built,
        kept,
    )
    exact(r"built and compacted all (\d+) D sessions", built)
    stashed = sum(n for s in REC["sessions"].values() for n in s["stash_reasons"].values())
    exact(r"lcc stashed (\S+) record reads", f"{stashed:,}")
    exact(
        r"and all (\d+) sessions passed both stash checks",
        sum(s["ok"] for s in REC["sessions"].values()),
    )
    ((calls, sub, api),) = found(
        r"(\d+) calls of the 650 cap\. Calls 1–(\d+) ran on the subscription, and calls from (\d+) on",
        res,
    )
    exact(r"counted (\d+) CLI calls against the 650-call cap", calls)
    exact(r"Calls 1–(\d+) ran on the subscription and calls from (\d+) on", sub, api)
    exact(r"Line (\d+) logged the start of a call", int(sub) + 1)
    exact(
        r"When the target sat in view, `stashed_0` reached (\d+/\d+)",
        "/".join(map(str, cond["stashed_0", "ans_late"])),
    )
    early, late = (sec["S2_by_condition"][c]["H2_s"]["diff"] for c in ("ans_early", "ans_late"))
    hits = found(r"with the target stashed \((\S+)\) than with the target in view \((\S+)\)")
    assert all(same(" ".join(h), early, late) for h in hits), hits
    exact(r"The (\d+) sessions without a recall", round(recall["R3_share_zero"] * kept))
    s5 = sec["S5_first_pass_catches"]
    exact(
        r"\"quote not found\" and \"number not in quote\": (\d+) and (\d+) in `ans_early`, (\d+) and (\d+) in `ans_late`",
        *(
            s5[c]["catches"][k]
            for c in ("ans_early", "ans_late")
            for k in ("quote not found", "number not in quote")
        ),
    )
    forced = found(r"(\d+) of its (\d+) forced lines had been correct", res)[0]
    exact(r"(\d+) of its (\d+) forced lines had been correct", *forced)
    exact(r"(\d+) of the (\d+) lines the loop forced to F had been correct", *forced)
    exact(
        r"full contexts `C` held (\S+) tokens and the stashed contexts `C'` held (\S+), which is (\S+) of",
        f"{sizes['C_tokens']:,}",
        f"{sizes['C_prime_tokens']:,}",
        ratio,
    )
    summ = sizes["summary_context_tokens"]
    exact(
        r"summary contexts held (\S+) tokens \(`summary_s`\) and (\S+) \(`summary_clin`\)",
        f"{summ['summary_s']:,}",
        f"{summ['summary_clin']:,}",
    )
    exact(r"restored context had a median ratio to `C` of (\S+)\.", restored)
    exact(
        r"held (\S+) of the full tokens before recall and a median (\S+) after it", ratio, restored
    )
    split = sizes["split_replies"]
    exact(
        r"infrastructure failures: (\d+) in `summary_clin` and (\d+) in `summary_s`",
        split["summary_clin"],
        split["summary_s"],
    )
    exact(
        r"recalled the answer text for (\S+) of stash-dependent questions",
        f"{recall['R1_needed_recall']:.3f}",
    )
    exact(
        r"without the tool it got (\d+) of those (\d+) questions right",
        *cond["stashed_0", "ans_early"],
    )
    assert recall["R1_n"] == cond["stashed_0", "ans_early"][1]
    exact(
        r"its arm used (\S+) times the cumulative tokens of `full_t`, against (\S+) for `stashed_t`",
        *(f"{cohort[a] / cohort['full_t']:.2f}" for a in ("summary_clin", "stashed_t")),
    )
    none_a = RES["table"]["none"]["A"]
    exact(r"`none` scored (\S+) with no records", f"{none_a[0] / none_a[1]:.3f}")
    exact(r"aggregates and (\S+) per-item 0/1 scores", f"{len(RES['items']):,}")
    rescore = found(
        r"- H1 (\S+) \((\S+) to (\S+)\);\s*- H2 vs `summary_s` (\S+) \((\S+) to (\S+)\);"
        r"\s*- H2 vs `summary_clin` (\S+) \((\S+) to (\S+)\)",
        res,
    )[0]
    exact(
        r"H1 (\S+) \((\S+) to (\S+)\); H2 against `summary_s` (\S+) \((\S+) to (\S+)\); "
        r"H2 against `summary_clin` (\S+) \((\S+) to (\S+)\)",
        *rescore,
    )


def test_token_table():
    use = RES["sizes"]["cumulative_usage_cohort_tokens"]
    rows = table("Cumulative token use")
    assert set(rows) == set(use)
    for arm, (tokens, ratio) in rows.items():
        assert tokens == f"{use[arm]:,}", arm
        assert ratio == ("n/a" if arm == "none" else f"{use[arm] / use['full_t']:.2f}"), arm


def test_per_patient_table():
    rows = table("Per-patient differences")
    tests = RES["tests"]
    assert list(rows) == sorted(tests["H1"]["per_patient"])
    for patient, cells in rows.items():
        assert same(
            " ".join(cells),
            *(tests[k]["per_patient"][patient] for k in ("H1", "H2_s", "H2_clin", "H3_A")),
        ), patient


def tables_after(text: str, marker: str) -> list[dict[str, list[str]]]:
    """The pipe tables after the first line that starts with `marker`, each keyed as `table` keys its rows."""
    lines = text.splitlines()
    start = next(n for n, line in enumerate(lines) if line.startswith(marker))
    out, rows = [], []
    for line in [*lines[start:], ""]:
        if line.startswith("|"):
            rows.append([c.strip() for c in line.strip().strip("|").split("|")])
        elif rows:
            keyed = {r[0].strip("`"): r[1:] for r in rows[2:]}
            assert len(keyed) == len(rows) - 2, f"repeated row label after {marker}"
            out.append(keyed)
            rows = []
    return out


def test_s6_tables():
    """S6's accuracy and contrast tables, in RESULTS and in the paper, and its per-patient rows, match results-s6.json."""
    s6 = json.loads((HERE / "results-s6.json").read_text(encoding="utf-8"))
    res = (HERE / "RESULTS.md").read_text(encoding="utf-8")
    correct, n = Counter(), Counter()
    for it in s6["items"]:
        correct[it["arm"], it["condition"]] += it["correct"]
        n[it["arm"], it["condition"]] += 1
    con = s6["contrast_stashed_t_minus_full_t"]
    want = {
        "A": con["A"],
        "A on ans_early": con["A_by_condition"]["ans_early"],
        "A on ans_late": con["A_by_condition"]["ans_late"],
        "E": con["E"],
        "A, substring rule": con["A_substring_rule"],
    }
    assert s6["complete"] and s6["valid"] and not s6["dropped"]
    for text, marker in ((res, "S6 accuracy"), (DOC, "Table: S6 accuracy")):
        acc, contrasts = tables_after(text, marker)[:2]
        assert set(acc) == {"full_t", "stashed_t"}, marker
        for arm, cells in acc.items():
            t = s6["table"][arm]
            assert cells == [
                frac(t["A"]),
                frac(t["E"]),
                *(f"{k}/{m}" for k, m in (t["U"], t["UA"])),
                *(frac([correct[arm, c], n[arm, c]]) for c in ("ans_early", "ans_late")),
            ], (marker, arm)
        assert set(contrasts) == set(want), marker
        for label, (diff, ci) in contrasts.items():
            t = want[label]
            assert same(diff, t["diff"]) and same(ci, t["lo"], t["hi"]), (marker, label)
    per_patient = tables_after(res, "S6 accuracy")[2]
    assert set(per_patient) == set(want)
    for label, t in want.items():
        pp_ = t["per_patient"]
        assert same(per_patient[label][0], *(pp_[p] for p in sorted(pp_))), label


def _tokens(text: str) -> set[str]:
    return set(nums(text))


def _derived() -> set[str]:
    """Every number results.json and the location receipt can print, in the formats the paper uses."""
    out: set[str] = set()

    def add(v) -> None:
        if isinstance(v, bool):
            return
        if isinstance(v, int):
            out.update({str(v), f"{v:,}"})
        elif isinstance(v, float):
            out.update(
                {f"{v:.3f}", f"{v:.2f}", *pp(v), *pp(v, sign=False), *pp(abs(v), sign=False)}
            )
            out.update({*pp2(v), *pp2(abs(v)), *raw4(v), f"{v:.4f}"})

    def walk(node) -> None:
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            if len(node) == 2 and all(type(x) is int for x in node) and node[1]:
                out.update({f"{node[0]}/{node[1]}", f"{node[0] / node[1]:.3f}"})
            for v in node:
                walk(v)
        else:
            add(node)

    walk({k: v for k, v in RES.items() if k != "items"})
    for doc in (
        {k: v for k, v in V2.items() if k != "per_item_scores"},
        {k: v for k, v in V2_RAG.items() if k != "sessions"},
        V2_SEL,
        INTAKE,
        ENC,
    ):
        walk(doc)
    add(len(V2["per_item_scores"]))
    out.add(f"{(INTAKE['all']['tokens']['brief_over_raw_median'] - 1) * 100:.1f}")
    walk(list(by_condition().values()))
    sizes, recall = RES["sizes"], RES["secondary"]["S1_recall_behaviour"]["stashed_t"]
    kept = len({(i["patient"], i["condition"]) for i in RES["items"] if i["arm"] == "stashed_t"})
    built = len(REC["sessions"])
    stashed = sum(n for s in REC["sessions"].values() for n in s["stash_reasons"].values())
    for v in (
        len(RES["items"]),
        kept,
        built,
        sum(s["ok"] for s in REC["sessions"].values()),
        stashed,
        round(recall["R3_share_zero"] * kept),
        round(recall["R3_share_cap"] * kept),
        len(RES["tests"]["H1"]["per_patient"]),
    ):
        add(v)
    out.update(
        {
            f"{sizes['C_prime_tokens'] / sizes['C_tokens']:.3f}",
            f"{len(RES['dropped']) / built * 100:.1f}",
        }
    )
    return out


def _prose_numbers() -> set[str]:
    """Number tokens in the paper outside code, comments, dates and the reference list."""
    text = re.sub(r"```.*?```|`[^`]*`|<!--.*?-->", " ", DOC, flags=re.S)
    text = re.sub(r"\n# References\n.*?\n# Appendix", "\n", text, flags=re.S)
    return _tokens(re.sub(r"\d{4}-\d{2}-\d{2}", " ", text))


def test_every_number_in_the_prose_has_a_source():
    """Backstop: no number may lack any source. Membership only; the tests above tie results to their fields.
    Method constants copied from PROTOCOL.md (caps, seeds, limits) are checked only here."""
    found = _prose_numbers()
    assert {
        "0.889",
        "0.887",
        "+10.8",
        f"{MINUS}1.2",
    } <= found  # the sweep sees the headline numbers
    reports = set().union(
        *(
            _tokens((HERE / f).read_text(encoding="utf-8"))
            for f in ("RESULTS.md", "PROTOCOL.md", "PILOT.md")
        ),
        *(
            _tokens((d / f).read_text(encoding="utf-8"))
            for d in (V2_DIR, INTAKE_DIR)
            for f in ("RESULTS.md", "PROTOCOL.md")
        ),
    )
    assert sorted(found - _derived() - reports) == []


# Study 2 (LongHealth v2) and the negative results


def test_v2_accuracy_table():
    rows = table("Study 2 accuracy by arm")
    claude = {k: v for k, v in V2["table_claude"].items() if k != "none"}
    assert set(rows) == set(claude)
    for arm, cells in rows.items():
        t = claude[arm]
        assert cells == [frac(t["A"]), frac(t["E"]), *(f"{k}/{n}" for k, n in (t["U"], t["UA"]))], (
            arm
        )


def test_v2_primary_table():
    rows = table("Study 2 primary contrasts")
    head = DOC[DOC.index("Table: Study 2 primary contrasts") :].split("\n|", 1)[1].split("\n", 1)[0]
    assert [c.strip() for c in head.split("|")][4:6] == ["95% CI", "98.33% CI"]
    prim, s12 = V2["primaries"], V2["S12_bonferroni_9833"]
    keys = {
        "H4": "H4_stashed_t_minus_rag_t_A",
        "H5": "H5_stashed_t_minus_full_t_A",
        "H6": "H6_stashed_tN_minus_summary_m32_E",
    }
    assert set(rows) == set(keys)
    for label, key in keys.items():
        t, b = prim[key], s12[label]
        cells = rows[label]
        assert same2(cells[2], t["diff"]) and same2(cells[3], t["lo"], t["hi"]), label
        assert same2(cells[4], b["lo"], b["hi"]) and b["diff"] == t["diff"], label
        assert cells[-1] == f"**{t['verdict']['hypothesis']}**", label
    assert prim["H4_stashed_t_minus_rag_t_A"]["lo"] > -0.05
    assert prim["H5_stashed_t_minus_full_t_A"]["lo"] > -0.05
    assert not prim["H6_stashed_tN_minus_summary_m32_E"]["lo"] > 0


def test_v2_secondary_table():
    c = V2["secondaries"]["contrasts"]
    labels = {
        "S9: `stashed_t − summary_m32`, A": "S9_stashed_t_vs_summary_m32_A",
        "S9: `stashed_t − summary_m32`, E": "S9_stashed_t_vs_summary_m32_E",
        "S9: `stashed_t − summary_m11`, A": "S9_stashed_t_vs_summary_m11_A",
        "S9: `stashed_t − summary_m11`, E": "S9_stashed_t_vs_summary_m11_E",
        "S11, GPT: `stashed_t − rag_t`, A": "S11_GPT_stashed_t_vs_rag_t_A",
        "S11, GPT: `stashed_t − rag_t`, E": "S11_GPT_stashed_t_vs_rag_t_E",
        "S11, GPT: `full_t − rag_t`, A": "S11_GPT_full_t_vs_rag_t_A",
    }
    rows = table("Study 2 secondary contrasts")
    assert list(rows) == list(labels)
    for label, key in labels.items():
        t = c[key]
        assert same2(rows[label][0], t["diff"], t["lo"], t["hi"]), label


def test_v2_gpt_table():
    rows = table("Study 2 GPT accuracy")
    gpt = V2["table_gpt_combined_s6_v2"]
    assert set(rows) == {"full_t", "stashed_t", "rag_t"}
    for arm, cells in rows.items():
        t = gpt[f"gpt_{arm}"]
        assert cells == [frac(t["A"]), frac(t["E"])], arm
    # S6's stashed_t and full_t are the v1 S6 runs, unchanged
    s6 = _load(HERE / "results-s6.json")["table"]
    assert all(gpt[f"gpt_{a}"][m] == s6[a][m] for a in ("full_t", "stashed_t") for m in ("A", "E"))


def test_v2_token_table():
    use = V2["usage_tokens_claude"]
    rows = table("Study 2 cumulative Claude token use")
    assert {f"claude_{a}" for a in rows} == set(use)
    full = use["claude_full_t"]["total"]
    for arm, (tokens, ratio) in rows.items():
        total = use[f"claude_{arm}"]["total"]
        assert tokens == f"{total:,}" and ratio == f"{total / full:.2f}", arm


def test_v2_per_patient_table():
    rows = table("Study 2 per-patient differences")
    prim = V2["primaries"]
    keys = (
        "H4_stashed_t_minus_rag_t_A",
        "H5_stashed_t_minus_full_t_A",
        "H6_stashed_tN_minus_summary_m32_E",
    )
    assert list(rows) == sorted(prim[keys[0]]["per_patient"])
    for patient, cells in rows.items():
        assert len(cells) == len(keys), patient
        for cell, k in zip(cells, keys, strict=True):
            assert same(cell, prim[k]["per_patient"][patient]), (patient, k)


def _hits(pattern: str) -> list[tuple[str, ...]]:
    hits = re.findall(pattern.replace(" ", r"\s+"), DOC)
    assert hits, pattern
    return [h if isinstance(h, tuple) else (h,) for h in hits]


def test_v2_prose_in_context():
    """Each Study 2 number in the prose is tied to its own field."""
    gated = "“`stashed_t` beat `MedCPT rag_t` on A by `+3.61 pp` on Claude and `+5.57 pp` on GPT”"
    v2_results = (V2_DIR / "RESULTS.md").read_text(encoding="utf-8")
    assert gated.strip("“”") in v2_results  # the wording gateClaim passed on 2026-11-28
    assert re.sub(r"\s+", " ", DOC).count(gated) == 2  # evidence labels and Results
    prim, c = V2["primaries"], V2["secondaries"]["contrasts"]
    h4, h5, h6 = (
        prim[k]
        for k in (
            "H4_stashed_t_minus_rag_t_A",
            "H5_stashed_t_minus_full_t_A",
            "H6_stashed_tN_minus_summary_m32_E",
        )
    )
    gpt = c["S11_GPT_stashed_t_vs_rag_t_A"]

    def check(pattern: str, *values: float) -> None:
        for hit in _hits(pattern):
            assert same2(" ".join(hit), *values), (pattern, hit)

    def exact(pattern: str, *want: object) -> None:
        for hit in _hits(pattern):
            assert list(hit) == [str(w) for w in want], (pattern, hit)

    trio = lambda t: (t["diff"], t["lo"], t["hi"])  # noqa: E731
    check(
        r"scored (\S+) points higher on answerable questions \(95% CI (\S+) to (\S+)\)", *trio(h4)
    )
    abstract = DOC[: DOC.index("# Introduction")]
    h4_abstract = r"stashed arm with recall scored (\S+) points higher on answerable questions \(95% CI (\S+) to (\S+)\)"
    hit = re.search(h4_abstract.replace(" ", r"\s+"), abstract)
    assert hit and same2(" ".join(hit.groups()), *trio(h4))
    s9s = V2["secondaries"]["S9_summaries"]
    exact(
        r"over the (\d+) sessions \(`summary_m11` (\d+)\)",
        s9s["summary_m32"]["n_finals"],
        s9s["summary_m11"]["n_finals"],
    )
    check(r"the same contrast was (\S+) points \(95% CI (\S+) to (\S+)\)", *trio(gpt))
    check(r"also passed \(H5\): (\S+) points \(95% CI (\S+) to (\S+)\)", *trio(h5))
    check(r"was ahead by (\S+) points \(95% CI (\S+) to (\S+)\)", *trio(h6))
    check(
        r"\(S7: (\S+) points with the target stashed, (\S+) with it in view\)",
        c["S7_H4_ans_early_A"]["diff"],
        c["S7_H4_ans_late_A"]["diff"],
    )
    check(
        r"under the substring rule \((\S+)\)", V2["substring_sensitivity"]["H4_substring"]["diff"]
    )
    budget = c["S9_stashed_tN_vs_stashed_t_E"]
    check(
        r"scored (\S+) points below uncapped `stashed_t` on E, with a CI that includes 0 \(S9, (\S+) to (\S+)\)",
        -budget["diff"],
        budget["lo"],
        budget["hi"],
    )
    lead = c["S9_stashed_t_vs_summary_m32_E"]["diff"]
    check(
        r"The capped stash\s+was (\S+) points below the uncapped one on E, and the uncapped one was (\S+) points above the same summary",
        -budget["diff"],
        lead,
    )
    agree = V2["secondaries"]["S8_S10"]["agreement"]
    st = agree["stashed_t"]
    exact(
        r"agreed with v1 on (\S+) of (\S+) shared items \((\S+)%\) for `stashed_t` and on (\S+)% for `full_t`",
        f"{st['agree']:,}",
        f"{st['shared_items']:,}",
        f"{st['agreement_rate'] * 100:.2f}",
        f"{agree['full_t']['agreement_rate'] * 100:.2f}",
    )
    rb = V2["recall_behaviour"]
    early = V2["gates"]["V2_drops_by_hyp"]["H6"]["total"] // 3
    exact(
        r"(\d+) of the (\d+) `ans_early` sessions",
        rb["stashed_tN"]["R3_budget_hit_sessions"],
        early,
    )
    exact(
        r"R1 fell from (\S+) in `stashed_t` to (\S+)\.",
        f"{rb['stashed_t']['R1_gold_recalled_rate']:.3f}",
        f"{rb['stashed_tN']['R1_gold_recalled_rate']:.3f}",
    )
    exact(
        r"covered the answer span for (\S+)% of answerable\s+questions and the answer's file for (\S+)%",
        f"{V2_RAG['span_coverage'] * 100:.2f}",
        f"{V2_RAG['file_coverage'] * 100:.2f}",
    )
    cand = V2_SEL["candidates"]
    exact(
        r"MedCPT covered (\d+) of (\d+) pilot questions,\s+`bge-base-en-v1.5` and BM25 (\d+) each",
        cand["MedCPT"]["span_covered"],
        cand["MedCPT"]["answerable"],
        cand["bm25"]["span_covered"],
    )
    assert V2_SEL["winner"] == "MedCPT" == V2_RAG["retriever"]
    assert cand["bm25"]["span_covered"] == cand["bge-base-en-v1.5"]["span_covered"]
    calls = V2["calls"]
    exact(
        r"used (\d+) of\s+its (\d+)-call cap and the GPT route (\d+) of (\d+)",
        calls["claude"],
        calls["claude_cap"],
        calls["gpt"],
        calls["gpt_cap"],
    )
    exact(r"`full_t` reached (\S+ = \S+) on A \(V1\)", frac(V2["table_claude"]["full_t"]["A"]))
    exact(
        r"GPT's `none` reached (\S+ = \S+) with no records", frac(V2["table_gpt"]["gpt_none"]["A"])
    )
    gpt_none = V2["table_gpt"]["gpt_none"]["A"]
    exact(r"Without records, GPT's `none` arm got (\S+) right", f"{gpt_none[0] / gpt_none[1]:.3f}")
    exact(
        r"a median\s+(\S+) of `C` against (\S+) for `stashed_t`",
        f"{V2_RAG['rag_over_C_median']:.2f}",
        f"{rb['stashed_t']['R5_restored_over_C_median']:.2f}",
    )
    use = {k.removeprefix("claude_"): v["total"] for k, v in V2["usage_tokens_claude"].items()}
    fewer = {
        a: f"{(1 - use['stashed_t'] / use[a]) * 100:.0f}" for a in ("summary_m32", "summary_m11")
    }
    assert fewer["summary_m32"] == fewer["summary_m11"]  # "than either" holds for both summaries
    exact(r"`stashed_t` used (\d+)% fewer tokens than `summary_m32`", fewer["summary_m32"])
    exact(r"used about (\d+)% fewer tokens than either", fewer["summary_m32"])
    assert V2["drops_and_refusals"]["claude_refusals"]["summary_m32"] == ["patient_19__ans_early"]
    assert V2["drops_and_refusals"]["claude_dropped"]["summary_m11"] == ["patient_19__ans_late"]
    s9 = V2["secondaries"]["S9_summaries"]["summary_m32"]
    assert s9["reasked"] == s9["cut"] == 0 and s9["all_S_le_N"] and s9["n_finals"] == 54


def test_negative_results_in_context():
    """The encoder and intake numbers come from their own JSON fields."""
    boot, pop = ENC["bootstrap"], ENC["population"]
    assert ENC["hypotheses_passed"] == {"H1": False, "H2": False, "H3": False}
    assert set(ENC["verdict"].values()) == {"no gain shown"}

    def enc(pattern: str, *values: float) -> None:
        for hit in _hits(pattern):
            got = nums(" ".join(hit))
            assert len(got) == len(values) and all(
                g in raw4(v) for g, v in zip(got, values, strict=True)
            ), (pattern, hit)

    for hit in _hits(r"held-out set of\s+(\S+) items from (\d+) session groups"):
        assert list(hit) == [f"{pop['items']:,}", str(pop["groups"])]
    h2 = boot["H2"]["recall"]
    enc(r"vectors added (\S+) recall AUC \(95% CI (\S+) to (\S+)\)", h2["mean"], *h2["ci95"])
    h1, h3 = boot["H1"]["all_kept"], boot["H3"]["all_kept"]
    enc(
        r"(\S+) \((\S+) to (\S+)\) with the encoder, (\S+) \((\S+) to (\S+)\) without it",
        h1["mean"],
        *h1["ci95"],
        h3["mean"],
        *h3["ci95"],
    )

    a = INTAKE["all"]
    h2g, h1i, better = a["H2_filing_guard"], a["H1_invented"], a["better"]
    for hit in _hits(r"(\d+) of (\d+) did \((\S+)%, Wilson 95% CI (\S+)% to (\S+)%\)"):
        assert list(hit) == [
            str(h2g["misfiled_count"]),
            str(INTAKE["n"]),
            f"{h2g['misfiled_rate'] * 100:.1f}",
            f"{h2g['wilson_95_lo'] * 100:.1f}",
            f"{h2g['wilson_95_hi'] * 100:.1f}",
        ]
    assert not INTAKE["verdict"]["H2_guard_passes"] and not INTAKE["verdict"]["H1_primary_passes"]
    for hit in _hits(
        r"requirement in (\d+) of (\d+) cases against (\d+) of (\d+) with the raw prompt"
    ):
        assert list(hit) == [
            str(h1i["brief_count"]),
            str(INTAKE["n"]),
            str(h1i["raw_count"]),
            str(INTAKE["n"]),
        ]
    for hit in _hits(r"\(McNemar\s+p = (\S+)\)"):
        assert list(hit) == [f"{h1i['exact_mcnemar_p']:.4f}"]
    for hit in _hits(r"preferred the raw prompt (\d+) to (\d+) \(sign\s+test p = (\S+)\)"):
        assert list(hit) == [str(better["raw"]), str(better["brief"]), f"{better['sign_p']:.4f}"]
    for hit in _hits(r"cost a median (\S+)% more tokens"):
        assert list(hit) == [f"{(a['tokens']['brief_over_raw_median'] - 1) * 100:.1f}"]


def test_evidence_page_sections_4_and_5_have_sources():
    """docs/EVIDENCE.md's public-data and negative-result sections quote only numbers these files hold."""
    page = (RESEARCH.parents[1] / "docs" / "EVIDENCE.md").read_text(encoding="utf-8")
    part = page[page.index("## 4. Public data") : page.index("## Limits")]
    text = re.sub(r"`[^`]*`|\(\.\./[^)]*\)", " ", part)
    millions = {
        f"{v['total'] / 1e6:.2f}" for v in V2["usage_tokens_claude"].values()
    }  # "4.84 M" style
    reports = set().union(
        *(
            _tokens((d / "RESULTS.md").read_text(encoding="utf-8"))
            for d in (HERE, V2_DIR, INTAKE_DIR)
        )
    )
    assert {"+3.61", "+5.57", "94.31", "+0.0023"} <= _tokens(text)
    h4, gpt = (
        V2["primaries"]["H4_stashed_t_minus_rag_t_A"],
        V2["secondaries"]["contrasts"]["S11_GPT_stashed_t_vs_rag_t_A"],
    )
    row = re.search(
        r"\| v2 H4: vs MedCPT retrieval[^|]*\| \*\*(\S+)\*\* \| (\S+) to (\S+) \|", part
    )
    assert row and same2(" ".join(row.groups()), h4["diff"], h4["lo"], h4["hi"])
    g = re.search(r"GPT-6\.1-sol as\s+the answerer: (\S+) \((\S+) to (\S+)\)", part)
    assert g and same2(" ".join(g.groups()), gpt["diff"], gpt["lo"], gpt["hi"])
    assert sorted(_tokens(text) - _derived() - reports - millions) == []
