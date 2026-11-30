# Agent trajectories v1: results (2026-11-30)

The study stopped after the Part B pilots, by the owner's decision. Part A ran on every row. Part B's main run (D)
did not run, so **H1 has no verdict**. Model calls used: 65 of 800 (63 in the pilots and 2 D answers made before
the stop, which are not scored). Per-item data: `results.json`, `results-part-a.json`, `results-pilot*.json`.

Labels follow `gateClaim`: **MEDIDO** passed the gate; **MEDIÇÃO PONTUAL** is one run or one pilot, not a general
behaviour; **INFERIDO** is not measured.

## Part A: byte-level checks (no model)

Source: SWE-smith trajectories, revision `08e109b4`, split `tool`; 24,100 sessions in 129 repositories, 9,116 with
tool calls. LCC pin `ff1e7d5`. The checker imports no lcc code.

| Mode | A1 reconstruction | A2 never cut | A3 determinism | A4 idempotence | Reduction, sessions with tool calls (95% CI) |
|---|---|---|---|---|---|
| lossless | 0 | 0 | 0 | 0 | 1.8% (1.6–2.0) |
| stashed | 0 | 0 | 0 | 0 | 16.4% (14.0–19.1) |
| auto | 0 | 0 | 0 | 2,009 | 0.8% (0.6–1.1) |

- **MEDIDO:** 0 violations of A1–A4 for `lossless` and `stashed` over 24,100 sessions; lcc's own verifiers agree.
- **MEDIDO:** the reduction column (pooled, cluster bootstrap over repositories). Over all 24,100 sessions,
  `stashed` reduces 5.8% (4.7–7.0): most sessions have little or no tool output.
- **MEDIÇÃO PONTUAL:** `auto` changed its own output when run again in 2,009 sessions (A4). `auto` makes no
  recovery claim; this is a finding about lcc, listed per session in `results-part-a.json`.
- **INFERIDO:** for sessions beyond this split, the 95% upper bound on the share of repositories with an A1–A4
  violation in `lossless` or `stashed` is 2.3% (129 repositories, assuming they fail independently).

## Part B: questions about removed outputs (pilots only)

Answerer: Claude Sonnet 5.5, medium effort, `claude -p`. Gates: V3 (`none`, options only, ≤ 0.35 on SD and IV),
V6 (`stashed_0`, stashed context without recall, ≤ 0.35 on SD). Chance is 0.20.

| Pilot | Distractors | `none` SD | `none` IV | V3 | `stashed_0` SD | V6 |
|---|---|---|---|---|---|---|
| 1 (Amendment 2) | other calls of the session | 0.765 (34) | 0.660 (50) | fail | 0.853 (34) | fail |
| 2 (Amendment 3) | same input, other trajectories | 0.517 (29) | 0.514 (37) | fail | not run | — |
| 3 (Amendment 4) | same input and same spread class | 0.346 (26) | 0.214 (28) | pass (0.278) | 0.654 (26) | fail |

All labels in this table are **MEDIÇÃO PONTUAL** (pilots of 7 to 10 sessions). In pilot 1, `full_t` scored 1.000 on
SD and `stashed_t` 0.882; those arms were not run in later pilots.

### What each amendment fixed

1. **Pilot 1:** without the session, the answerer picked the gold most of the time, because only the gold fitted the
   call's input. Amendment 3 drew distractors from outputs of the same input in other trajectories.
2. **Pilot 2:** the gold was a line that other trajectories also printed more often than the distractors; a rule
   with no model ("most widespread option") scored 0.569. Amendment 4 matched distractors to the gold's spread class.
3. **Pilot 3:** V3 passes, but the spread rule still scores 0.424, and V6 fails: with the stashed context and no
   recall, the answerer gets 0.654 on SD.

### Why H1 has no verdict

H1 (on SD, `stashed_t` not worse than `full_t` by more than 0.05) needs D. V6 failed in the pilot, so under the
protocol any D result would be descriptive (Amendment 5); the owner then stopped the study before D. The matched
generator also left few eligible sessions: 163 in 44 repositories, and D would have held 63 sessions with 244 SD
questions, power 0.35.

### A hypothesis from pilot 3 (INFERIDO)

In pilot 3 no gold line occurs verbatim in the stashed context (0/26), and a rule that picks the option whose
identifiers appear most in that context scores 2/26 and explains none of the 11 SD items that `stashed_0` got right
and `none` got wrong. The likely reading is that the answerer infers a stashed output from what the visible
trajectory does after the call (the files it opens, the edits and reasoning that follow). If that holds, much of what
a coding agent stashes can be reconstructed without `recall`, and a multiple-choice probe cannot isolate recall on
these trajectories. Testing it needs a different design, such as targets whose output the trajectory never acts on.

## Files

- Protocol and amendments 1–5, Part A and Part B freezes: `PROTOCOL.md`. Pilot readings: `PILOT.md`.
- Receipts: `receipt-part-a.jsonl.gz`, `eligibility-receipt.jsonl.gz`, `location-receipt-D.json` (D's planned set,
  hashes only).
- No trajectory text, question, option or answer is in the repository; they stay under
  `~/.lcc/bench/agent-trajectories-v1/`.
