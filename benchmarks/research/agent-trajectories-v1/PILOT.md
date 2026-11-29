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
