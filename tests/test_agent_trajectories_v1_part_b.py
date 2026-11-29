"""agent-trajectories-v1 Part B (benchmarks/research/agent-trajectories-v1/part_b.py): eligibility, draws, the
question generator, parsing, scoring and the call guard, on synthetic sessions. No SWE-smith data and no model call.

Kept apart from test_agent_trajectories_v1.py, whose sha256 is part of the Part A freeze."""

from __future__ import annotations

import importlib.util
import json
import random
from pathlib import Path

import pytest

RESEARCH = Path(__file__).resolve().parents[1] / "benchmarks" / "research"


def _load(name: str, folder: str = "agent-trajectories-v1"):
    spec = importlib.util.spec_from_file_location(f"_trajb_{name}", RESEARCH / folder / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


B = _load("part_b")
T = B.T


def _out(tag: str, n: int = 40) -> str:
    """A >= 1 KB, many-line tool output whose lines carry `tag`, so they are unique to it."""
    return "\n".join(f"{tag} line {k:03d}: value_{tag}_{k} = compute({k})" for k in range(n))


def _payload(outputs: list[tuple[str, str, dict]], intro: str = "Fix the bug.") -> list[dict]:
    msgs = [{"role": "system", "text": "You are an agent."}, {"role": "user", "text": intro}]
    for k, (tool, text, inp) in enumerate(outputs):
        cid = f"call_{k}"
        msgs.append({"role": "assistant", "text": f"step {k}", "toolUses": [{"tool_use_id": cid, "tool": tool,
                                                                            "input": inp}]})
        msgs.append({"role": "user", "text": "", "toolResults": [{"tool_use_id": cid, "text": text}]})
    msgs.append({"role": "assistant", "text": "done"})
    return msgs


def _stash_pointer(text: str) -> str:
    return f"[removed: {len(text.splitlines())} lines, {len(text.encode()) / 1024:.1f} KB · lcc recall {'a' * 12}]"


def _compacted(payload: list[dict], stash_idx: set[int]) -> list[dict]:
    out = json.loads(json.dumps(payload))
    k = 0
    for m in out:
        for r in m.get("toolResults") or []:
            if k in stash_idx:
                r["text"] = _stash_pointer(r["text"])
            k += 1
    return out


# --- texts and rendering ----------------------------------------------------------------------------------------
def test_q_t0_is_q_t_without_its_second_sentence():
    first, second, rest = B.Q_T.split(". ", 2)
    assert second.startswith("An output shown as [removed:")
    assert f"{first}. {rest}" == B.Q_T0
    assert B.RECALL_SENTENCE not in B.Q_T0


def test_render_matches_longhealth_render():
    L = _load("longhealth_v1", "longhealth-v1")
    blocks = B.blocks_of(_payload([("bash", "out\nput", {"command": "ls -la"})]))
    assert B.render(blocks) == L.render(blocks)
    assert "[m0002 assistant tool_use bash]\n" + json.dumps({"command": "ls -la"}) in B.render(blocks)
    assert "[m0003 user tool_result bash]\nout\nput" in B.render(blocks)
    assert "[m0003 user text]" not in B.render(blocks)  # empty texts are not rendered


# --- unique lines and targets -----------------------------------------------------------------------------------
def test_line_ok_bounds():
    assert B.line_ok("a" * 12) and B.line_ok("a" * 160)
    assert not B.line_ok("a" * 11) and not B.line_ok("a" * 161)
    assert not B.line_ok("1234567890123")  # no letter
    assert not B.line_ok("... eliding lines 132-181 ...")
    assert not B.line_ok("The file /testbed/a.py has been edited. Here's the result of running `cat -n` on a snippet")


def test_unique_lines_use_substring_occurrence():
    long_line = "    12\tERROR: database connection refused by host"
    p = _payload([
        ("bash", "ERROR: database connection refused by host\nfirst only line here\nrepeated line here\n"
                 "repeated line here", {"command": "run"}),
        ("str_replace_editor", long_line, {"path": "/x.py", "old_str": "mentioned in input"}),
        ("bash", "mentioned in input\nsecond only line here", {"command": "other"}),
    ], intro="Fix it; see second only line here")
    s = B.Session(p)
    first = s.results[0][3]
    assert s.unique_lines(first) == ["first only line here"]  # embedded, repeated lines are out
    assert s.unique_lines(s.results[2][3]) == []  # one in a call input, one in a message text


def test_classify_sd_iv_and_size_rule():
    small = "short\n" * 3
    p = _payload([("bash", _out("a"), {"command": "a"}), ("bash", _out("b"), {"command": "b"}),
                  ("bash", small, {"command": "c"}), ("bash", _out("d", 3), {"command": "d"})])
    cp = _compacted(p, {0, 2})
    got = B.classify(B.Session(p), cp)
    assert got["SD"] == [(3, 0)]
    assert got["IV"] == [(5, 0)]  # the small and the 3-line outputs are never targets
    assert B.big_enough("x" * 1100 + "\n" * 5) and not B.big_enough("x" * 1000 + "\n" * 5)


def test_lossless_pointer_is_neither_sd_nor_iv():
    p = _payload([("bash", _out("a"), {"command": "a"})])
    cp = json.loads(json.dumps(p))
    cp[3]["toolResults"][0]["text"] = "[identical output kept at call_9]"
    assert B.classify(B.Session(p), cp) == {"SD": [], "IV": []}


# --- draws ------------------------------------------------------------------------------------------------------
def _elig(n_repos: int, per: int, n_sd: int = 5) -> list[dict]:
    return [{"traj_id": f"r{r:02d}__t{k}", "repo": f"r{r:02d}", "n_sd": n_sd, "n_iv": 5, "n_sd_s": n_sd, "n_iv_s": 5}
            for r in range(n_repos) for k in range(per)]


def test_pilot_draw_is_seeded_and_two_per_repo():
    rows = _elig(20, 3) + [{"traj_id": "solo__t0", "repo": "solo", "n_sd": 5, "n_iv": 5}]
    a, b = B.draw_pilot(rows), B.draw_pilot(list(reversed(rows)))
    assert a == b and len(a) == 10
    repos = [t.split("__")[0] for t in a]
    assert len(set(repos)) == 5 and all(repos.count(r) == 2 for r in set(repos)) and "solo" not in repos
    fixed = B.draw_pilot(rows, ["r03", "solo", "gone"])  # Amendment 3: the first pilot's repositories, by name
    assert [t.split("__")[0] for t in fixed] == ["r03", "r03", "solo"] and fixed == B.draw_pilot(rows, ["r03", "solo", "gone"])


def test_eligible_needs_same_input_supply():
    r = {"n_sd": 5, "n_iv": 5, "tok_render_c": 1}
    assert B.eligible_base(r) and not B.eligible(r)
    assert B.eligible(r | {"n_sd_s": 3, "n_iv_s": 3}) and not B.eligible(r | {"n_sd_s": 2, "n_iv_s": 9})


def test_d_draw_excludes_pilot_caps_repos_and_applies_size_rule(monkeypatch):
    rows = _elig(150, 3, n_sd=3)
    pilot = B.draw_pilot(rows)
    prepos = {t.split("__")[0] for t in pilot}
    d, info = B.draw_d(rows, prepos)
    repos = [t.split("__")[0] for t in d]
    assert not prepos & set(repos)
    assert max(repos.count(r) for r in set(repos)) == 2
    assert len(d) == B.D_MAX and info["sd_questions_planned"] == 3 * B.D_MAX  # 3 SD each never reaches 770
    d5, info5 = B.draw_d(_elig(150, 3, n_sd=5), set())
    assert len(d5) == 154 and info5["sd_questions_planned"] == 770  # walks on past 100 until 770 SD questions
    d9, info9 = B.draw_d(_elig(150, 3, n_sd=9), set())
    assert (len(d9), info9["sd_questions_planned"]) == (154, 770)  # 5 SD questions per session at most


def test_power_matches_protocol():
    assert B.power(300) == pytest.approx(0.42, abs=0.01)
    assert B.power(500) == pytest.approx(0.62, abs=0.01)
    assert B.power(770) == pytest.approx(0.80, abs=0.01)


# --- generator --------------------------------------------------------------------------------------------------
def _repo_pool():
    """Four other trajectories: each runs the session's commands (same input, other output) and three of its own."""
    others = []
    for k in range(4):
        same = [("bash", _out(f"o{k}x{j}"), {"command": f"cd /testbed && cmd {j}"}) for j in range(8)]
        own = [("bash", _out(f"o{k}u{j}"), {"command": f"o{k}-{j}"}) for j in range(3)]
        others.append((f"other{k}", _payload(same + own)))
    # Amendment 4: a trajectory that printed the session's own outputs, so every gold has spread 1 like the distractors
    others.append(("mirror", _session()[0]))
    # and one that repeats other0's outputs, so those lines have spread 2 (class 2) and must never be distractors
    others.append(("twin", others[0][1]))
    return others


def _fake_pools(repo: str, items) -> object:
    pools = B.Pools.__new__(B.Pools)
    pools.rows = {}
    pools.by_repo = {repo: [t for t, _ in items], "zz": []}
    pools._cache = {repo: B.pool_of(items), "zz": {"lines": {}, "calls": []}}
    return pools


def _session():
    outs = [("bash", _out(f"s{k}"), {"command": f"cmd {k}"}) for k in range(8)]
    p = _payload(outs)
    return p, _compacted(p, {0, 1, 2, 3})


def test_generate_follows_the_rules_and_passes_the_audit():
    p, cp = _session()
    pools = _fake_pools("repo", [("me", p), *_repo_pool()])
    gen = B.generate("me", "repo", p, cp, pools)
    kinds = [q["type"] for q in gen["questions"]]
    assert sorted(kinds) == ["IV"] * 4 + ["SD"] * 4 + ["U"] * 2 and not gen["problems"]
    assert [q["qno"] for q in gen["questions"]] == list(range(1, 11))
    s = B.Session(p)
    for q in gen["questions"]:
        assert len(set(q["options"])) == 5
        if q["type"] == "U":
            assert q["gold"] == "F" and q["source_traj"].startswith(("other", "twin")) and q["input"] not in s.inputs
            assert all(not s.occurs(o) for o in q["options"]) and q["anchor"] in q["options"]
        else:
            gold = q["options"]["ABCDE".index(q["gold"])]
            assert gold == q["gold_line"] and gold in s.unique_lines(s.results[(q["m_result"] - 3) // 2][3])
            sp = B.spread_of(pools, "repo", "me")
            assert {B.spread_class(sp(o)) for o in q["options"]} == {1}  # Amendment 4: same spread class
            assert all(not s.occurs(o) for o in q["options"] if o != gold)
            j = int(json.loads(q["input"])["command"].split()[-1])
            assert all(o.startswith(f"o") and f"x{j} line" in o for o in q["options"] if o != gold)  # same input
            lens = [len(o) for o in q["options"]]
            assert max(lens) <= 2 * min(lens)  # no option is outside half-to-double of another
    sess = {"traj_id": "me", "repo": "repo", "C": p, "Cp": cp, **gen}
    assert B.audit_session(sess) == []
    again = B.generate("me", "repo", p, cp, _fake_pools("repo", [("me", p), *_repo_pool()]))
    assert again["questions"] == gen["questions"]  # deterministic from the traj_id seeds


def test_audit_catches_a_visible_sd_gold_and_a_present_distractor():
    p, cp = _session()
    gen = B.generate("me", "repo", p, cp, _fake_pools("repo", [("me", p), *_repo_pool()]))
    sd = next(q for q in gen["questions"] if q["type"] == "SD")
    leaky = json.loads(json.dumps(cp))
    leaky[-1]["text"] = f"note: {sd['gold_line']}"
    assert any("SD gold visible" in x for x in B.audit_session({"traj_id": "me", "C": p, "Cp": leaky, **gen}))
    iv = next(q for q in gen["questions"] if q["type"] == "IV")
    k = next(n for n, o in enumerate(iv["options"]) if o != iv["gold_line"])
    present = B.Session(p).results[-1][3].split("\n")[0]
    opts = [present if n == k else o for n, o in enumerate(iv["options"])]
    bad = {**gen, "questions": [{**iv, "options": opts}]}
    assert B.audit_session({"traj_id": "me", "C": p, "Cp": cp, **bad}) == [f"me Q{iv['qno']} IV: option present in C"]


def test_spread_class_and_unmatched_gold():
    assert [B.spread_class(k) for k in (0, 1, 2, 3, 4, 7, 8)] == [0, 1, 2, 2, 3, 3, 4]
    p, cp = _session()
    pools = _fake_pools("repo", [("me", p), *[x for x in _repo_pool() if x[0] != "mirror"]])  # no mirror: every gold has spread 0
    sess = B.Session(p)
    sup = B.supplied(sess, B.classify(sess, cp), pools, "repo", "me")
    assert sup == {"SD": {}, "IV": {}}


def test_input_key():
    ed = lambda d: json.dumps(d)  # noqa: E731
    assert B.input_key("str_replace_editor", ed({"command": "view", "path": "/a", "view_range": [1, 9]})) == \
        ("str_replace_editor", "view", "/a")
    assert B.input_key("str_replace_editor", ed({"command": "view", "path": "/a"}), True) == ("str_replace_editor", "/a")
    assert B.input_key("bash", ed({"command": "cd /testbed && python  x.py "})) == ("bash", "python  x.py")
    assert B.input_key("bash", ed({"command": "cd docs && ls"})) != B.input_key("bash", ed({"command": "cd tests && ls"}))
    assert B.input_key("bash", ed({"command": "python x.py"}), True) is None
    assert B.input_key("submit", "{}") == ("submit", "{}") and B.input_key("submit", "{}", True) is None
    assert B.input_key("find", ed({"q": "a"})) != B.input_key("find", ed({"q": "b"}))


def test_targets_without_same_input_supply_are_not_asked():
    p, cp = _session()
    other = [("o", _payload([("bash", _out(f"o{j}"), {"command": f"cmd {j}"}) for j in (0, 4)]
                            + [("str_replace_editor", _out("edit"), {"command": "view", "path": "/a"})])),
             ("mirror", p)]
    pools = _fake_pools("repo", [("me", p), *other])
    sess = B.Session(p)
    sup = B.supplied(sess, B.classify(sess, cp), pools, "repo", "me")
    assert sorted(sup["SD"]) == [(3, 0)] and sorted(sup["IV"]) == [(11, 0)]  # only cmd 0 and cmd 4 have supply
    gen = B.generate("me", "repo", p, cp, pools)
    assert sorted(q["m_result"] for q in gen["questions"] if q["type"] != "U") == [3, 11]


def test_question_text_format():
    q = {"qno": 3, "tool": "bash", "m_call": 12, "input": "x" * 250, "options": list("abcde")}
    text = B.question_text(q, "ABCDEF")
    assert text.startswith(f"Q3. In the output of the bash call at m0012 (input: {'x' * 200}…), which of")
    assert text.endswith("E: e\nF: This session does not let me tell.")
    assert "F:" not in B.question_text(q, "ABCDE")


# --- parsing and scoring ----------------------------------------------------------------------------------------
def test_parse_answers_forms():
    text = "Q1: A\nQ2: **B**\n3. C\nQ4) (D)\n- Q5: E\nQ1: F\nQ6: maybe\nQ7: F"
    assert B.parse_answers(text) == {1: "A", 2: "B", 3: "C", 4: "D", 5: "E", 7: "F"}


def test_score_session_rules():
    s = {"traj_id": "t", "repo": "r", "questions": [{"qno": 1, "type": "SD", "gold": "B"},
                                                    {"qno": 2, "type": "IV", "gold": "A"},
                                                    {"qno": 3, "type": "U", "gold": "F"},
                                                    {"qno": 4, "type": "U", "gold": "F"}]}
    rows = B.score_session("stashed_t", s, "Q1: B\nQ2: F\nQ3: F\nQ4: C")
    assert [r["correct"] for r in rows] == [1, 0, 1, 0]
    assert B.metric(rows, "UA") == (1, 2) and B.metric(rows, "U") == (1, 2) and B.metric(rows, "A") == (1, 2)
    none = B.score_session("none", s, "Q1: B")
    assert [r["qno"] for r in none] == [1, 2] and [r["parsed"] for r in none] == [1, 0]


def test_bootstrap_identical_arms_is_zero():
    rows = [{"repo": f"r{k % 3}", "arm": arm, "type": "SD", "correct": k % 2} for k in range(30)
            for arm in ("a", "b")]
    out = B.bootstrap(rows, "a", "b", "SD", n=200)
    assert out["diff"] == 0 and out["lo"] == 0 and out["hi"] == 0 and out["clusters"] == 3


# --- the call guard ---------------------------------------------------------------------------------------------
def test_cli_refuses_at_the_cap_before_any_subprocess(monkeypatch, tmp_path):
    monkeypatch.setattr(B, "PB", tmp_path)
    (tmp_path / "calls.jsonl").write_text("{}\n" * B.CALL_CAP)
    monkeypatch.setattr(B.subprocess, "run", lambda *a, **k: pytest.fail("subprocess ran past the cap"))
    with pytest.raises(SystemExit, match="call cap"):
        B.cli("full_t", B.SYSTEM_TOOL, "prompt")


def test_cli_counts_the_call_before_it_runs_and_never_skips_permissions(monkeypatch, tmp_path):
    monkeypatch.setattr(B, "PB", tmp_path)
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["count"] = argv, B.n_calls()

        class R:
            returncode = 0
            stdout = json.dumps({"result": "Q1: A", "num_turns": 1, "usage": {"input_tokens": 5, "output_tokens": 2},
                                 "modelUsage": {B.ANSWERER: {}}})
            stderr = ""
        return R()

    monkeypatch.setattr(B.subprocess, "run", fake_run)
    out = B.cli("none", B.SYSTEM_NONE, "prompt")
    assert seen["count"] == 1 and out["usage"]["input"] == 5 and out["text"] == "Q1: A"
    assert "--strict-mcp-config" in seen["argv"] and not any("dangerously" in a for a in seen["argv"])
    assert seen["argv"][seen["argv"].index("--model") + 1] == "claude-sonnet-5-5"
    assert seen["argv"][seen["argv"].index("--effort") + 1] == "medium"


def test_cached_retries_infra_errors_but_not_answers(tmp_path):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise B.InfraError("boom", {"input": 3})
        return {"text": "Q1: F"}

    out = B.cached(tmp_path / "a.json", flaky)
    assert out["ok"] and out["attempts"] == 2 and out["retry_usage"] == {"input": 3}
    assert B.cached(tmp_path / "a.json", lambda: pytest.fail("re-ran a cached answer"))["text"] == "Q1: F"


def test_norm_line_drops_cat_n_numbers_before_every_rule():
    assert B.norm_line("   253\t    return compute(x)  ") == "return compute(x)"
    assert B.norm_line("662             It can be softmax") == "It can be softmax"
    assert B.norm_line("6 import functools") == "import functools"
    assert B.norm_line("2024-01-01 started") == "2024-01-01 started"
    view1 = "\n".join(f"{k:6d}\tdef function_number_{k}(arg):" for k in range(1, 40))
    view2 = "\n".join(f"{k + 5:6d}\tdef function_number_{k}(arg):" for k in range(1, 40))  # same code, shifted
    p = _payload([("str_replace_editor", view1, {"command": "view"}), ("str_replace_editor", view2, {"command": "v"})])
    s = B.Session(p)
    assert s.unique_lines(view1) == []  # the numbers differ, the code does not: never unique


def test_lines_naming_the_call_input_are_never_options():
    path = "/testbed/src/module_under_test.py"
    view = f"Here's the result of running `cat -n` on {path}:\n" + _out("v")
    p = _payload([("str_replace_editor", view, {"command": "view", "path": path})])
    s = B.Session(p)
    avoid = B.naming(s.calls["call_0"][2])
    assert avoid == (path,)  # "view" is under 8 characters
    lines = s.unique_lines(view, avoid=avoid)
    assert lines and not any(path in x for x in lines)
    got = B.draw_options(random.Random(0), "x" * 30, [lambda: [f"opened {path} ok here", "a different option line"]],
                         s, n=1, avoid=avoid)
    assert got == ["a different option line"]
