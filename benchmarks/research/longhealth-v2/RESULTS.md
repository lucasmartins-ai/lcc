# LongHealth v2 results: set D (2026-11-28)

This is the run pre-registered in [PROTOCOL.md](PROTOCOL.md): amended before freeze by Amendment 1 (`claude-sonnet-5-5` high effort as partial summarizer after `claude-opus-5-5` triggered false-positive AUP safeguard stops on 5/12 pilot summaries) and frozen by Amendment 2 (`7f84d2c`) before any set D model call. Every number below comes from [`results.json`](results.json), [`rag-receipt-D.json`](rag-receipt-D.json), and [`budgets-receipt-D.json`](budgets-receipt-D.json), which hold aggregates, receipts, and per-item 0/1 scores keyed by `(patient_id, question_no, condition, arm, answerer)`. No clinical record text, question, option, excerpt, summary, or raw answer appears in this repository (Data use).

**Primary verdicts (all gates V1–V8 passed on every primary hypothesis, 0/54 sessions dropped):**

- **H4 (`stashed_t − rag_t`, Claude, A): PASS — difference detected (treatment higher).** `+3.61 pp`, 95% CI `[+1.39, +6.11]` (`641/720 = 89.03%` vs `615/720 = 85.42%`); 98.33% Bonferroni CI `[+0.97, +6.67]`. Replicated on GPT-6.1-sol in Tier 2 (S11): `+5.57 pp`, 95% CI `[+3.47, +7.64]`.
- **H5 (`stashed_t − full_t`, Claude rerun, A): PASS — no difference detected** *(INFERIDO per `gateClaim`)*. `−0.14 pp`, 95% CI `[−1.81, +1.39]` (`641/720 = 89.03%` vs `642/720 = 89.17%`); 98.33% Bonferroni CI `[−2.08, +1.67]`; test-retest item agreement vs v1 is `98.58%` (`1,045/1,060`) on `stashed_t` and `98.02%` (`1,039/1,060`) on `full_t`.
- **H6 (`stashed_tN − summary_m32`, same budget `b = 0.32`, Claude, E): Inconclusive — no difference detected** *(INFERIDO per `gateClaim`)*. `+1.06 pp`, 95% CI `[−4.71, +8.57]` (`242/282 = 85.82%` vs `239/282 = 84.75%`); 98.33% Bonferroni CI `[−5.56, +10.32]`.

**Evidence gate (`gateClaim`, 2026-11-28):**
- **H4** (`stashed_t` beat `MedCPT rag_t` on A by `+3.61 pp` on Claude and `+5.57 pp` on GPT): **PASS** (`claimSupported = 0.89`, `evidenceStrength = 2.87`, `--validated local`). Stands as measured.
- **H5** (`claimSupported = 0.74`, `evidenceStrength = 2.86`), **H6** (`claimSupported = 0.78`, `evidenceStrength = 2.39`), and token/secondary findings: returned `BLOCK`, so those claims carry the label **INFERIDO** here.

## Setup

- Frozen LCC pin `17d9595` (1.3.0), reading v1's frozen sessions, compacted sessions, stashes, and location receipts read-only.
- Frozen driver & shim (Amendment 2, commit `7f84d2c`):
  - `longhealth_v2.py`: sha256 `21e5cb454517691c17443469baa4a34db8386a10e85ade263ae9e27fc18f487d`
  - `recall_budget_shim.py`: sha256 `8c87d06327ea12922fbc839dd1b087dab6ce956350dac2359cbe8826f4024026`
- Answerers & summarizer:
  - Claude route (`claude 2.1.332`, subscription): `claude-sonnet-5-5` medium effort (answerer), `claude-sonnet-5-5` high effort (partial summarizer, Amendment 1).
  - GPT route (`codex-cli 0.172.0`, ChatGPT Plus via S6 isolation): `gpt-6.1-sol` medium effort.
- Retriever chosen on pilot pool (`rag-selection-pilot.json`): **`MedCPT`** (`79/80 = 98.75%` span coverage vs `bge-base-en-v1.5` `78/80` and `bm25` `78/80`). Pinned revisions: `ncbi/MedCPT-Query-Encoder` `d83a36cc6b8e3a5c5e9d9d6ba156808c1643dcbc`, `ncbi/MedCPT-Article-Encoder` `d05a736da4bb84ee4057b7f7999485be6ed85465`.
- Sessions: 54 D sessions (18 target patients × `ans_early`, `ans_late`, `unans`); GPT `rag_t` ran on the 53 sessions kept in v1 S6 (`patient_12__ans_early` excluded per protocol).
- Call budgets: Claude `516 / 526` total calls across pilot (including pre-Amendment-1 pilot) and D; GPT `79 / 90` total calls across pilot, D Tier 1 (`none`), and D Tier 2 (`rag_t`). Both routes finished within cap.

## Gates

| Gate | Criterion | Result |
|---|---|---|
| V1 | `full_t` A ≥ 0.60 | **pass** (`642/720 = 0.8917`) |
| V2 (H4, H5, H6) | drops ≤ 5% per hypothesis | **pass** (`0/54 = 0.0%` on H4, H5, and H6; secondary `summary_m11` had 1 dropped session) |
| V3 | `ans_early` stash-dependent ≥ 80% | **pass** (`360/360 = 1.0000`) |
| V3b | `ans_late` in-view ≥ 80% | **pass** (`360/360 = 1.0000`; `unans` `360/360` absent) |
| V4 | `recall_budget_shim.py` exact bytes + cumulative cap `N − P` | **pass** (`120/120`, `second_budget_hit: true`, `third_error: "budget"`) |
| V5 | parse rate ≥ 95% on every arm of each hypothesis | **pass** (`full_t` `1.0000`, `stashed_t` `1.0000`, `stashed_tN` `0.9815`, `rag_t` `1.0000`, `summary_m32` `0.9815`, `summary_m11` `1.0000`) |
| V6 | `none` A < `full_t` A − 0.10 | **pass** — Claude: `0.5972` vs `0.7917` (`full_t − 0.10`); GPT: `0.6556` vs `0.7729` (S6 `full_t − 0.10`) |
| V7 | `rag_t` span coverage ≥ 0.80 on D | **pass** (`679/720 = 0.9431` span coverage; `716/720 = 0.9944` file coverage) |
| V8 | ≤ 10% of `summary_m32` summaries cut after re-ask | **pass** (`0/54 = 0.0%` cuts; `0/54` re-asks) |

## Accuracy

### Claude (`claude-sonnet-5-5`, 54 sessions; `summary_m11` 53 sessions; `none` reused from v1)

| Arm | A (answerable) | E (exact-value) | U (`unans` = F) | UA (`unans` = A–E) | A (substring) |
|---|---:|---:|---:|---:|---:|
| `none` (v1, Q-N) | 215/360 = 0.597 | 66/141 = 0.468 | n/a | n/a | — |
| `full_t` | **642/720 = 0.892** | **252/282 = 0.894** | 360/360 | 0/360 | 647/720 = 0.899 |
| `stashed_t` | **641/720 = 0.890** | **249/282 = 0.883** | 360/360 | 0/360 | 647/720 = 0.899 |
| `stashed_tN` (`b = 0.32`) | 626/720 = 0.869 | 242/282 = 0.858 | 340/360 | 0/360 | 631/720 = 0.876 |
| `rag_t` (`MedCPT`) | 615/720 = 0.854 | 238/282 = 0.844 | 360/360 | 0/360 | 620/720 = 0.861 |
| `summary_m32` (`b = 0.32`) | 610/720 = 0.847 | 239/282 = 0.848 | 360/360 | 0/360 | 616/720 = 0.856 |
| `summary_m11` (`b = 0.11`, 53 sess.) | 587/700 = 0.839 | 233/273 = 0.853 | 360/360 | 0/360 | 592/700 = 0.846 |

By condition (Claude):

| Arm | `ans_early` A | `ans_late` A | `ans_early` E | `ans_late` E |
|---|---:|---:|---:|---:|
| `full_t` | 325/360 = 0.903 | 317/360 = 0.881 | 128/141 = 0.908 | 124/141 = 0.879 |
| `stashed_t` | 317/360 = 0.881 | 324/360 = 0.900 | 124/141 = 0.879 | 125/141 = 0.887 |
| `stashed_tN` | 300/360 = 0.833 | 326/360 = 0.906 | 116/141 = 0.823 | 126/141 = 0.894 |
| `rag_t` | 305/360 = 0.847 | 310/360 = 0.861 | 118/141 = 0.837 | 120/141 = 0.851 |
| `summary_m32` | 290/360 = 0.806 | 320/360 = 0.889 | 114/141 = 0.809 | 125/141 = 0.887 |
| `summary_m11` | 281/360 = 0.781 | 306/340 = 0.900 | 115/141 = 0.816 | 118/132 = 0.894 |

### GPT (`gpt-6.1-sol`, 53 sessions shared with v1 S6; `none` 18 targets)

| Arm | A | E | `ans_early` A | `ans_late` A | U | UA | Parse |
|---|---:|---:|---:|---:|---:|---:|---:|
| `gpt_none` (v2, Q-N) | 236/360 = 0.656 | 73/141 = 0.518 | — | — | n/a | n/a | 1.000 |
| `gpt_full_t` (v1 S6) | 611/700 = 0.873 | 239/278 = 0.860 | 295/340 = 0.868 | 316/360 = 0.878 | 360/360 | 0/360 | 1.000 |
| `gpt_stashed_t` (v1 S6) | **608/700 = 0.869** | **237/278 = 0.853** | 293/340 = 0.862 | 315/360 = 0.875 | 360/360 | 0/360 | 1.000 |
| `gpt_rag_t` (v2 `MedCPT`) | 569/700 = 0.813 | 226/278 = 0.813 | 276/340 = 0.812 | 293/360 = 0.814 | 360/360 | 0/360 | 1.000 |

## Primary contrasts

Paired cluster bootstrap over 18 target patients (sessions strictly paired on `(patient, condition)`), 2,000 resamples, seed `20261108`. Differences in percentage points.

| Contrast | Metric | Diff | 95% CI | S12 98.33% CI | Substring 95% CI | Criterion | Hypothesis | Direction |
|---|---|---:|---:|---:|---:|---|---|---|
| **H4** `stashed_t − rag_t` | A | **+3.61** | **[+1.39, +6.11]** | **[+0.97, +6.67]** | [+1.67, +6.11] (+3.75) | `lo > −5` | **PASS** | difference detected (treatment higher) |
| **H5** `stashed_t − full_t` | A | **−0.14** | **[−1.81, +1.39]** | **[−2.08, +1.67]** | [−1.53, +1.39] (0.00) | `lo > −5` | **PASS** *(INFERIDO)* | no difference detected |
| **H6** `stashed_tN − summary_m32` | E | **+1.06** | **[−4.71, +8.57]** | **[−5.56, +10.32]** | [−4.89, +8.74] (+1.06) | `lo > 0` | **Inconclusive** *(INFERIDO)* | no difference detected |

Per-patient differences (patients `01, 02, 04, 06–20` in order, percentage points):

| Contrast | 18 per-patient differences |
|---|---|
| H4 (`stashed_t − rag_t`, A) | 10.0, 0.0, 0.0, 15.0, 2.5, −5.0, −2.5, 0.0, 2.5, 5.0, 7.5, 10.0, 5.0, 0.0, 0.0, 2.5, 10.0, 2.5 |
| H5 (`stashed_t − full_t`, A) | 2.5, 0.0, −5.0, 2.5, 0.0, −2.5, 0.0, 0.0, 2.5, 0.0, −2.5, 5.0, 0.0, 0.0, 5.0, −10.0, −2.5, 2.5 |
| H6 (`stashed_tN − summary_m32`, E) | 13.6, −13.6, −8.3, −9.1, 0.0, −5.0, −5.6, 0.0, 0.0, 0.0, 0.0, −5.6, 0.0, −7.1, 0.0, 9.1, 44.4, 0.0 |

Reading of the three primaries:

- **H4 (against retrieval).** Even with a domain-tuned clinical dense retriever (`MedCPT`, `94.31%` span coverage and `99.44%` file coverage on D, top-5 windows per question), `stashed_t` outperformed `rag_t` by `+3.61 pp` (`[+1.39, +6.11]`), holding under Bonferroni 98.33% CIs (`[+0.97, +6.67]`), substring scoring (`+3.75 pp`), both `ans_early` (`+3.33 pp`) and `ans_late` (`+3.89 pp`), and replicating with an even larger margin in GPT-6.1-sol (`+5.57 pp`, `[+3.47, +7.64]`).
- **H5 (H1 replicated, INFERIDO).** On the same-day Claude rerun, `stashed_t` (`641/720`) and `full_t` (`642/720`) differed by 1 question (`−0.14 pp`, `[−1.81, +1.39]`), well inside the `−5 pp` non-inferiority margin.
- **H6 (matched-budget exact values, INFERIDO).** Capping `stashed_tN` to `N − P` at `b = 0.32` caused `16/18` `ans_early` sessions to hit the recall budget (`R1` dropped from `96.7%` in `stashed_t` to `91.7%` in `stashed_tN`), costing `stashed_tN` `−2.48 pp` on E relative to uncapped `stashed_t`. Against `summary_m32` (which had 1 refusal on `patient_19__ans_early`, explaining the `+44.4 pp` swing on `patient_19`), `stashed_tN − summary_m32` landed at `+1.06 pp` (`[−4.71, +8.57]`): inconclusive, no difference detected.

## Secondary results (S7–S13, CIs, no pass claim; INFERIDO except where covered by H4)

| Secondary | Contrast / metric | Diff (pp) | 95% CI | Notes |
|---|---|---:|---:|---|
| **S7** | `stashed_t − rag_t` on E | +3.90 | [0.00, +8.63] | U diff `0.00 [0.00, 0.00]` |
| **S7** | `stashed_t − rag_t` on `ans_early` / `ans_late` A | +3.33 / +3.89 | [+0.56, +6.39] / [+1.67, +6.39] | `rag_t` span cov: `ans_early` `93.06%`, `ans_late` `95.56%` |
| **S7** | `stashed_t − full_t` on E | −1.06 | [−3.06, +0.77] | `ans_early` A `−2.22 [−5.28, +0.28]`; `ans_late` A `+1.94 [+0.56, +3.61]` |
| **S8** | `v2 − v1` on `full_t` / `stashed_t` A (53 sessions) | +0.43 / +0.14 | [−0.86, +1.57] / [−0.83, +1.14] | Per-item agreement (1,060 items): `full_t` `98.02%`, `stashed_t` `98.58%` |
| **S9** | `stashed_t − summary_m11` on E / A (53 sessions) | **+2.93 / +5.29** | **[+0.32, +6.03] / [+2.43, +8.18]** | Uncapped stash vs `b = 0.11` pooled-share summary |
| **S9** | `stashed_t − summary_m32` on E / A (54 sessions) | +3.55 / **+4.31** | [−0.72, +10.13] / **[+0.83, +9.44]** | Uncapped stash vs `b = 0.32` summary |
| **S9** | `stashed_tN − stashed_t` on E / A (54 sessions) | −2.48 / −2.08 | [−6.42, +1.66] / [−4.44, +0.28] | Cost of imposing `N − P` budget cap on recall |
| **S10** | `v2 summary_m32 − v1 summary_clin` on E / A (53 sessions) | −2.52 / −2.86 | [−10.98, +2.65] / [−8.71, +0.86] | Different dates, budget cap, and summarizer model (Amendment 1) |
| **S11** | GPT `stashed_t (S6) − rag_t (v2)` on A / E (53 sessions) | **+5.57 / +3.96** | **[+3.47, +7.64] / [+0.70, +7.27]** | `ans_early` A `+5.00 [+2.65, +7.06]`; `ans_late` A `+6.11 [+3.61, +8.61]` |
| **S11** | GPT `full_t (S6) − rag_t (v2)` on A (53 sessions) | +6.00 | [+4.00, +8.06] | Second model family confirms RAG loses to full and stashed contexts |
| **S12** | Bonferroni 98.33% CIs (H4 / H5 / H6) | +3.61 / −0.14 / +1.06 | [+0.97, +6.67] / [−2.08, +1.67] / [−5.56, +10.32] | H4 and H5 criteria still met at 98.33% |
| **S13** | `none` vs chance (`0.20`) | Claude `0.597`, GPT `0.656` | — | Both > 20 pp below their `full_t` baselines (V6 pass) |

## Recall behaviour and budget compliance (R1–R6, S9)

| Metric | `stashed_t` | `stashed_tN` (`b = 0.32`) |
|---|---:|---:|
| R1 stash-dependent questions whose answer text was recalled | 348/360 = **0.9667** | 330/360 = **0.9167** |
| R2 recalls returning an answer text (precision) | 0.9444 | 0.9583 |
| R3 recall calls per session (all / successful) | 2.15 / 2.00 | 2.20 / 1.78 |
| R3 sessions with zero recalls | 36/54 = 0.6667 (`ans_late` + `unans`) | 36/54 = 0.6667 (`ans_late` + `unans`) |
| R3 sessions hitting call cap (8) / budget cap (`N − P`) | 2 / 0 | 2 / **16** (16 of 18 `ans_early`) |
| R4 pooled recalled tokens / stashed tokens `T` | 0.1113 (`ans_early` median 0.3285) | 0.0905 (`ans_early` median 0.2686) |
| R5 restored context (`C' + recalled`), median ratio to `C` | 0.6092 | 0.6028 |
| R6 recall errors | 8 `cap` | 15 `budget`, 8 `cap` |
| Budget compliance (`P + recalled <= N`) | n/a (max ratio `1.4783`) | **54/54 = 100%** (max ratio `1.0000`) |

Summary budget compliance (S9):

- `summary_m32` (`b = 0.32`): `54/54` satisfied `S <= N`, `0` re-asks, `0` cuts (**V8 pass**), `1` refusal (`patient_19__ans_early`), median `S / N = 0.6155`, max `0.9543`.
- `summary_m11` (`b = 0.11`): `53/53` completed summaries satisfied `S <= N`, `17` re-asks, `3` prefix cuts, `0` refusals, `1` dropped session (`patient_19__ans_late`), median `S / N = 0.9057`, max `1.0000`.

## Sizes and cumulative token use (INFERIDO)

- **RAG context size (`rag_t`, `MedCPT`):** median `0.3345` of full context `C` (vs `0.6092` median restored context for `stashed_t`).
- **Cumulative Claude token usage on set D** (input + output + retries across all calls the arm requires, including summarizer calls for summary arms):

| Arm (Claude D) | Input tokens | Output tokens | Retry tokens | Total tokens | vs `full_t` |
|---|---:|---:|---:|---:|---:|
| `rag_t` (`MedCPT`, 54 sess.) | 2,087,285 | 138,301 | 0 | **2,225,586** | **0.37×** |
| `stashed_t` (54 sess.) | 4,717,730 | 121,265 | 0 | **4,838,995** | **0.81×** |
| `stashed_tN` (54 sess.) | 4,884,603 | 128,753 | 0 | **5,013,356** | **0.84×** |
| `full_t` (54 sess.) | 5,829,865 | 111,937 | 0 | **5,941,802** | **1.00×** |
| `summary_m11` (53 sess.) | 7,038,381 | 620,692 | 105,012 | **7,764,085** | **1.31×** |
| `summary_m32` (54 sess.) | 6,477,540 | 793,604 | 543,560 | **7,814,704** | **1.32×** |

`stashed_t` used `19%` fewer tokens than `full_t` and `38%` fewer total tokens than `summary_m32` (summaries pay upfront summarization on every session, including `ans_late` and `unans` where `stashed_t` makes zero recalls). `rag_t` used the fewest tokens (`0.37×` of `full_t`), at the cost of `−3.61 pp` accuracy on Claude and `−5.57 pp` on GPT.

## Refusals, parse failures, and dropped sessions

- **`summary_m32` — 1 refusal (`patient_19__ans_early`):** Claude Sonnet 5.5 returned a safeguard refusal during summarization; scored 0 on all 20 questions and counted in V5 (`98.15% >= 95%`), never retried or dropped (Amendment 5 / V2).
- **`stashed_tN` — 1 unparsed session (`patient_06__unans`):** The answerer returned a short non-formatted prose reply (`754` chars) instead of the 20 numbered lines; all 20 lines counted as parse failures in V5 (`98.15% >= 95%`) and scored 0 on U (`340/360`, `UA = 0/360`).
- **`summary_m11` (secondary S9) — 1 dropped session (`patient_19__ans_late`):** Two consecutive split-reply infrastructure failures on the summarizer (`attempts = 2`, `splits = 2`); excluded from `summary_m11` (no effect on any primary hypothesis).
