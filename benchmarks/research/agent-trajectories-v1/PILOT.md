# Part B pilot (agent-trajectories-v1)

Aggregates only. Per-item 0/1 scores are in `results-pilot.json`. The questions, options and answers stay private.

- Set: 10 sessions, 5 repositories, 104 questions (34 SD, 50 IV, 20 U). Audit: 0 problems. Stash checks: 10/10 ok.
- Calls: 41 of 800 (1 toolcheck + 40 answers). No retries. Every answer line parsed (V5).

| Arm | SD | IV | U |
|---|---|---|---|
| full_t | 1.000 | 1.000 | 1.000 |
| stashed_t | 0.882 | 1.000 | 1.000 |
| stashed_0 | 0.853 | 1.000 | 1.000 |
| none (options only) | 0.765 | 0.660 | — |

Gates: V1, V2, V4 and V5 pass. **V3 fails** (`none` scores 0.765 on SD and 0.660 on IV; the limit is 0.35 and chance
is 0.20). **V6 fails** (`stashed_0` scores 0.853 on SD; the limit is 0.35).

H1 analogue, stashed_t − full_t on SD: −0.118, with a 95% interval of [−0.278, 0.000] over 5 clusters. The pilot is
not powered for this, and the failed gates would make it descriptive anyway.

`stashed_t` called recall on 71% of the SD items where it was needed, with precision 1.00 and 2.4 calls per session.
20% of sessions made no call, and none reached the cap of 16.

## Reading

Without the session, the answerer picks the gold most of the time. The question names the call's input, and only the
gold fits it: distractors come from other calls, whose outputs do not match the named command or file. The model
matches options to the input, either from what the input implies or from knowledge of the public repository. So the
questions measure "which output fits this call", not "was this output retained". The freeze is on hold until the owner
decides what to do.

## Second pilot (Amendment 3, same-input distractors), gates first

- Set: 8 sessions in 4 of the first pilot's 5 repositories (`python-markdownify` has no session left that passes
  the supply rule), 82 questions (29 SD, 37 IV, 16 U). Audit: 0 problems. Stash checks: 8/8 ok.
- Eligibility under Amendment 3: 589 of 1,170 sessions. The D draw would give 115 sessions in 63 repositories, with
  417 SD questions planned and power 0.54 (it was 0.67).
- Only the `none` arm ran (8 calls; 49 of 800 used in all). By Amendment 3 item 6, the run stops here.

| `none` (options only) | SD | IV |
|---|---|---|
| first pilot | 0.765 (34) | 0.660 (50) |
| second pilot | 0.517 (29) | 0.514 (37) |

**V3 fails again** (limit 0.35, chance 0.20). Same-input distractors removed part of the cue, not all of it.

Breakdown of the `str_replace_editor` items, with no further calls: views that carry a `view_range` score 0.57
(40 items), views without one 0.40 (15 items). In 48 of 55 items the gold line also appears in another trajectory's
output of the same input; the distractors, being absent from C, come from other parts of the file or from another
trajectory's variant of it. A model that knows the public repository can place the gold inside the shown range, or
tell the original line from an injected bug.

A mechanical check with no calls: for each option, count the other trajectories of the repository whose outputs
contain it, and pick the most widespread option. That rule scores 0.569 on the same 66 items (the `none` model:
0.515), and the gold is strictly the most widespread option in 35 of 66. The gold is a line of C that other
trajectories also printed; a distractor is absent from C by construction, so it tends to be rarer (another region of
the file, or another trajectory's injected change). That asymmetry is a measured cue. The `view_range` split above
(0.57 against 0.40, on 40 and 15 items) is a weaker hint, not an established cause.

Per-item 0/1 scores of this run: `results-pilot-2.json`.

## Third pilot (Amendment 4, spread-matched distractors), `none` arm only

- Eligibility under Amendment 4: 163 of 1,170 sessions, in 44 repositories. The D draw (cap 2 per repository,
  unchanged) gives 63 sessions in 40 repositories, 244 SD questions planned, power 0.35 (Amendment 3: 0.54).
- Set: 7 sessions in 4 of the first pilot's repositories, 68 questions (26 SD, 28 IV, 14 U). Audit: 0 problems.
  Stash checks: 7/7 ok. Calls: 7 (`none`); 56 of 800 used in all.

| `none` (options only) | SD | IV | SD + IV (V3) |
|---|---|---|---|
| first pilot | 0.765 (34) | 0.660 (50) | 0.702 |
| second pilot | 0.517 (29) | 0.514 (37) | 0.515 |
| third pilot | 0.346 (26) | 0.214 (28) | 0.278 |

**V3 passes** (pooled accuracy 0.278 ≤ 0.35; chance 0.20). SD alone sits at the limit, on 26 items. The "most
widespread option" rule now scores 0.424 on these 54 items (second pilot: 0.569); the cue left inside a spread class
is the one Amendment 4 item 3 names. Per-item scores: `results-pilot-3.json`.

### `stashed_0` (V6)

Calls: 7 (`stashed_0`); 63 of 800 used in all. Answer lines parsed: 68/68.

| Arm | SD | IV | U |
|---|---|---|---|
| stashed_0 | 0.654 (26) | 1.000 (28) | 1.000 (14) |
| none (options only) | 0.346 (26) | 0.214 (28) | — |

**V6 fails** (`stashed_0` scores 0.654 on SD; the limit is 0.35). The stashed context with its pointers lifts SD by
0.31 over the options alone; 11 SD items are right under `stashed_0` and wrong under `none`.

Diagnostics (local, aggregates only): no gold line occurs verbatim in the rendered `C'` (0/26). A rule that picks
the option whose identifiers appear most in `C'` scores 2/26, and it explains none of the 11 items above. So the lift
does not come from copied words; the answerer infers the stashed output from what the visible trajectory does next
(the files it opens, the edits and the reasoning that follow the call). Under the declared gate, H1 would be
descriptive.
