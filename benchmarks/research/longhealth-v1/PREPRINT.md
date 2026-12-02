---
title: "Verbatim compaction with recall for agents that read long clinical records: two pre-registered studies on LongHealth"
author: "Lucas Martins, LookADev (veterinary medicine graduate)"
date: "Draft of 29 November 2026"
keywords: [context compaction, LLM agents, clinical question answering, retrieval-augmented generation, pre-registration, LongHealth]
abstract: |
  Coding agents compact their context when a session outgrows the window, and the usual method has a model summarize
  the session. A summary can lose the exact values a later step needs. lcc (Local Context Compiler), an open-source
  tool, moves old tool outputs into a local content-addressed stash, leaves a short pointer in their place, and gives
  the agent a `recall` tool that returns the removed bytes unchanged. I tested it on LongHealth, a public benchmark of
  20 fictional patients with long clinical records and multiple-choice questions. Each test item became a Claude Code
  session in which the agent reads the records of six patients and then answers 20 questions about a target patient.
  In two conditions the target is one of the six. In the third the target's records are absent, and the correct answer
  is always F, the option for a question the records cannot answer. That gives 18 target patients in three
  conditions, 54 sessions, 53 of them scored. I committed the protocol, gates, hypotheses and analysis before the
  pilot, and froze the harness, prompts and lcc version by hash before any main-set call. The
  answerer was Claude Sonnet 5.5. Claude Opus 5.5 wrote two summaries per session, one from a generic prompt and one
  from a clinical prompt. The primary non-inferiority hypothesis H1 passed. With recall over its stash, the stashed
  context answered as well as the full context: 0.889 against 0.887, CI well inside the 5-point margin. The second
  primary hypothesis H2 failed. On questions whose correct option contains a number, the stashed arm beat the generic
  summary by 10.8 points (95% CI +5.9 to +15.5) and the clinical summary by 1.4 points (95% CI −1.2 to +4.1), and H2
  needed both lower bounds above zero. A deterministic quote check found no unsupported answers to prevent and cost
  8.4 points of accuracy. One session was dropped for a reason the protocol does not list; scoring it the way the
  protocol reads leaves both verdicts unchanged. The H2, verifier and token findings come from one run with one
  answerer model and carry the label INFERIDO (inferred). A secondary analysis added after scoring, S6, repeated the
  full and stashed arms with `gpt-6.1-sol` from another vendor: the stashed arm scored −0.4 points against the full
  context on answerable questions (95% CI −1.9 to +1.0), with no pass criterion and the label INFERIDO.

  A second pre-registered study (v2) reused the same 54 sessions and added two comparators. The first was retrieval
  over each session's records with MedCPT, a biomedical dense retriever chosen on the pilot pool. Against it the
  stashed arm with recall scored 3.61 points higher on answerable questions (95% CI +1.39 to +6.11), so the
  non-inferiority hypothesis H4 passed; with `gpt-6.1-sol` as the answerer the same contrast was +5.57 points (95% CI
  +3.47 to +7.64), a secondary analysis. A same-day rerun of the v1 comparison also passed (H5): −0.14 points (95% CI
  −1.81 to +1.39). The second comparator was a clinical summary that shared one token budget with a stash whose recalls
  were capped (H6). On exact values the capped stash was ahead by 1.06 points (95% CI −4.71 to +8.57), which is
  inconclusive. H4 passed the evidence check in the wording of the v2 results file; H5, H6 and the
  commentary on H4 carry the label INFERIDO. Two related studies outside
  LongHealth gave negative results, which I also report.
---

<!-- Build: pandoc PREPRINT.md -o preprint.pdf --pdf-engine=xelatex --number-sections -V geometry:margin=2.5cm
     Numbers: pytest tests/test_longhealth_v1_preprint.py checks every figure here against results.json,
     results-s6.json, ../longhealth-v2/results.json and its receipts, ../intake-distill-v1/stats.json,
     ../encoder-ceiling-2026-11-05/results.json and the studies' reports. -->

# Introduction

An agent that works through a long task reads more than its context window holds. Claude Code and Codex compact a
session when the window fills, and by default a model writes a summary that replaces what came before. The summary
is short, but every name, number and date in it has passed through a model that had to guess what the next step
would need. In an earlier study on my own coding sessions, a summary arm recalled exact values at 0.73 against 0.98
for the full context (owner-attested, `docs/EVIDENCE.md` in [6]).

lcc keeps the session's text and moves the bulk out of it. In its `stashed` mode it replaces an old tool output with
a pointer and writes the output's exact bytes to a local directory under their SHA-256 hash. A `recall` tool returns
those bytes and re-hashes them on read, so the agent gets back what was removed and nothing else. User and assistant
messages and tool-call inputs stay as they were.

My earlier evidence for lcc shares one limit: every item came from my own sessions, which hold client work and stay
private. This study changes three things. It uses public data that anyone can rerun. It works in a domain where exact
values matter: doses, laboratory values and dates. And it adds a verifier that never sees the correct answer or where
the benchmark locates it. I asked three questions and fixed a pass criterion for each before any main-set answer
existed:

- **H1.** Does the stashed context with `recall` answer as well as the full context?
- **H2.** On questions about exact values, does it beat a model-written summary, including one prompted for clinical
  detail?
- **H3.** Does a deterministic quote check reduce answers about patients whose records are absent? (Descriptive since
  Amendment 1.)

H1 passed and H2 failed. H3 sat at a floor: no arm chose an answer about an absent patient, so the check had nothing
to prevent. I report all three as the frozen harness scored them, together with five protocol amendments and two
deviations. The fifth amendment adds S6, a second answerer from another vendor for the H1 comparison, reported with
CIs only.

The v1 results left three gaps that a reviewer would raise: no retrieval baseline, a summary comparison without a
shared budget, and a single run. A second study, v2, pre-registered after v1 was scored, asks three more questions on
the same sessions, numbered on from v1's:

- **H4.** Is the stashed context with `recall` at least as good as retrieval over the same records?
- **H5.** Does H1 hold on a rerun?
- **H6.** On exact values, does a stash whose recalls must fit a token budget beat a summary held to the same budget?

H4 and H5 passed, and H6 was inconclusive (Study 2, below). I also report two negative results from related
studies: a learned encoder for ranking blocks and a structured brief for long prompts.

The study says nothing about real patients, real clinical work or a model's clinical judgement. The patients are
fictional, and the benchmark's authors state that it must not be used for clinical decisions.

# Related work

LongHealth [1] measures question answering over long clinical documents. It has 20 fictional patients with records of
5,090 to 6,754 words each and 20 multiple-choice questions per patient, and two of its tasks add an option for
questions the documents cannot answer. Its protocol puts all documents into one prompt per question. Here an agent
reads records across a session and answers later, so my numbers are not comparable with the LongHealth paper's tables.

Prompt-compression methods such as LLMLingua [2] and LongLLMLingua [3] drop tokens that a small language model scores
as uninformative. The output is shorter text, and the dropped tokens are gone. MemGPT [4] lets the model move content
between its context and external storage. lcc's stash sits closer to the second design, with two differences: fixed
rules decide what leaves the context, and `recall` returns the removed bytes exactly, checked by hash.

Retrieval-augmented generation [7] answers from passages that a retriever picks for the query. It is the obvious
alternative to keeping a session's reads: drop them all and fetch what the questions need. Study 2 tests it with
MedCPT [8], a dense retriever trained on PubMed search logs, chosen on the pilot pool over a general-domain dense
retriever and BM25.

# Method

## Pre-registration and timeline

I wrote the protocol (`PROTOCOL.md`) before the pilot and committed it as a draft on 2026-11-03. It fixes the session
builder, the arms, the scoring rule, six validity gates, three hypotheses with pass criteria, the statistics and a hard
cap of 650 CLI calls. Every later change is a dated amendment that says what it changes and why.

Table: Protocol timeline. "Owner" in the protocol is the author.

| Date | Step |
|------------|---------------------------------------------------------------------------------------------------|
| 2026-11-03 | Protocol committed as a draft. I approve the route and cap: subscription CLI, no new cash, 650 calls. |
| 2026-11-03 | Pilot on the 2 pilot-pool patients (6 sessions), reported in `PILOT.md`. |
| 2026-11-04 | Amendment 1, after the pilot: H3 becomes descriptive, the verifier stays as written, summary calls get 5 attempts, the stashed arms use `head` pointers. Re-pilot of the stashed arms. |
| 2026-11-04 | Amendment 2, the freeze, before any main-set call: lcc pin, sha256 of the harness and of every prompt text, models, efforts and caps. |
| 2026-11-06 | Amendment 3, during the main set: the remaining calls bill API credits I already held instead of the subscription. Prompts, models and harness unchanged. |
| 2026-11-07 | Scoring. Amendment 4, after scoring: the credit valuation that Amendment 3 promised is left out. I decided this with the verdicts known. |
| 2026-11-07 | Amendment 5, after scoring and approved before any S6 pilot or D call: S6 repeats `full_t` and `stashed_t` with `gpt-6.1-sol` through the Codex CLI, on my ChatGPT Plus plan, with CIs only. |
| 2026-11-14 | Deviation in S6: I waived Amendment 5's pacing rule for the `stashed_t` arm, after `full_t` had finished. |
| 2026-11-15 | S6 scored. |

Amendment 1 changed the treatment, so it needs a closer look. In the pilot every record opened with a salutation.
Neither the plain pointer (line count and size) nor lcc's existing `lean` pointer (which adds the first line) said
whom a removed record concerned. In one of the two pilot sessions with the target stashed, the model made no recall
and answered F to all 20 questions. I added an opt-in pointer to lcc, `head`, that shows the opening of the removed
text across lines, capped at 160 characters, and pinned the commit that ships it. The pointer reads only the stashed
bytes and never the questions, so compaction stays blind to the query. With head pointers the pilot's stashed arm
went from 46/80 to 61/80 correct, with the full context at 62/80. That pilot gain is in-sample, because I designed the
pointer after seeing those six sessions. The 18 main-set targets were never pilot targets. Their records did appear as
distractors in pilot sessions, and a check of first lines read all 133 record texts, so the main set is not fully
unseen.

## Data

The harness downloads LongHealth from `github.com/kbressem/LongHealth` at commit `4799222` (Apache-2.0), file
`data/benchmark_v5.json`, into a private directory, and refuses to run if the file's git blob hash differs from the
protocol's. Each patient has record texts, a name, a birth date, a diagnosis and 20 questions with five options. As in
LongHealth's tasks 2 and 3, every question gets a sixth option, F, which says the provided documents cannot answer
it. A seeded draw put 2 patients in a pilot pool. They never serve as targets in the main set (set D), though
they may appear as distractors. The other 18 patients are the D targets.

LongHealth's authors ask that examples stay out of public text, to keep them out of training sets. No record text,
question, option, summary or answer appears in this paper or in the repository. The repository holds counts, hashes,
aggregates and per-item 0/1 scores keyed by patient, question number, condition and arm.

## Sessions

The builder turns each target and condition into a Claude Code JSONL transcript `C` and one request `P`. A session
holds 6 patients. Each patient gets a random two-digit folder id, and no folder or file name contains a patient's name.
The first user message asks for a chart review of the six folders in order. For every record, the transcript then holds
one assistant message with a single `Read` call on that file and a tool result with the file's exact bytes. The
transcript has no assistant prose, so the only way to learn a fact is from a record.

Each target has three conditions:

- `ans_early`: the target's records come first, then 5 distractor patients;
- `ans_late`: 5 distractors, then the target last;
- `unans`: 6 distractors and no record of the target, so F answers every question correctly.

`P` names the target by name and birth date and asks all 20 of its questions at once, with options A–F. That gives
360 questions per condition and 54 sessions.

## Compaction

lcc ran at commit `17d9595` (release 1.3.0, which includes the `head` pointer from `lucasmartins-ai/lcc#138`),
offline, from a detached worktree with a clean tree. The settings were `provider="rules"`, `rules_mode="stashed"`, the
default `preserve_recent` of 6, and `head` pointers. A stashed record becomes one line of this form:

```
[removed: N lines, S KB · "<opening of the removed text>" · lcc recall <id>]
```

Compaction was query-blind. Every session got the same goal text, which names no file, patient or value, so neither
the stash nor the summarizers ever saw `P`. In real use lcc receives the current request as its goal and keeps any file
the goal names, so this setting makes `stashed` weaker than it is in practice.

Under lcc's rules at the pin, a record read becomes eligible for the stash when it sits more than 40 messages from the
end of `C`. Reads inside the last 40 messages stay in view, and so do the newest 6 messages, the latest tool result
and any output that looks like an error. Each session gets its own stash directory, so a session can recall only its
own blobs. Two checks ran on every compacted session: lcc's `verify_stashed`, and an independent check in the harness
that uses no lcc code and re-hashes every blob against the original bytes. A failure in either would have scored the
session wrong in every stashed arm.

Before any answer existed, the harness worked out where each question's answer sits, from `C`, the compacted `C'` and
LongHealth's answer locations. A question is *stash-dependent* when every text that holds its answer became a pointer,
*in view* when none did, and *mixed* otherwise. The counts went into `location-receipt-D.json`, committed before any
arm ran. The same receipt flags the exact-value stratum E: questions whose correct option text contains a digit.

## Arms

Every answering arm used Claude Sonnet 5.5 at medium effort through `claude -p`, with the same session order and
answer format. The CLI ran isolated, with no other tool, no settings file or CLAUDE.md, and the `ANTHROPIC_*`
variables stripped.

Table: The seven arms.

| Arm | Context | Tool | Role |
|----------------|---------------------------------------------------|-----------------------------------|------------------------|
| `none` | the 20 questions with options A–E only | none | memorisation check |
| `full_t` | `C` unchanged | `recall`, empty stash | reference for H1 |
| `stashed_t` | `C'` | `recall` over the session's stash | treatment for H1 and H2 |
| `stashed_0` | `C'` | none | what `recall` adds (S1) |
| `summary_s` | generic summary of `C`, recent files re-attached | none | comparator for H2 |
| `summary_clin` | clinical summary of `C`, recent files re-attached | none | comparator for H2 |
| `stashed_v` | `C'`, plus the verifier loop | `recall` | H3 (descriptive) |

Every record-reading arm, `full_t` included, must back each non-F answer with up to three quotes of at least 20
characters copied from a record. The rule applies to all arms alike, which keeps it out of the treatment. `recall`
allows 8 calls per answer and 20,000 tokens per call.

Claude Opus 5.5 at high effort wrote each summary from the full `C`, and the harness stripped its reasoning section.
The harness then re-attached the 5 most recently read files, at most 5,000 tokens each and 50,000 in all. This copies
the summary arm of my earlier coding-session study step for step, and it favours the summary. The generic prompt S
comes unchanged from that study. S was written for coding sessions, so I added a clinical prompt, S-clin, that asks
for every diagnosis, treatment, dose, route, schedule, laboratory value, unit and date, copied exactly. Without S-clin
a reviewer could object that nobody asked the summary for the values.

## Verifier

The `stashed_v` arm adds a deterministic check of about 60 lines in the harness. It reads only the session's own bytes
and the folder-to-patient map, which any record system holds. It never sees the correct option or the benchmark's
answer locations. Every non-F answer line must pass three checks:

1. *Quote exists*: after whitespace is collapsed, each quote has at least 20 characters and occurs verbatim in a
   record read in the session.
2. *Right patient*: every quote comes from a record in the folder of the patient that `P` names.
3. *Numbers supported*: every number in the chosen option's text occurs among the numbers in the quotes.

If any line fails, the answerer gets one re-ask in the same session, with the tool. The re-ask names the failing
questions and the failed check, never an option. A line that fails again becomes F. Amendment 1 kept the three checks
as written, although the pilot showed check 3 flagging right answers: changing a check after seeing its pilot effect
is the tuning the protocol rules out.

## Scoring and metrics

Scoring is mechanical, with no judge. The harness parses the chosen letter from each line, and a line is correct when
it picks the correct option: the one whose text equals LongHealth's answer in the answerable conditions, and F in
`unans`. An unparseable line, a refusal and a missing line all count as wrong. LongHealth's own rule, that the correct
text occurs in the answer, serves only as a sensitivity analysis (S4), because a quote can contain the correct text
while the line picks another letter.

- **A**: accuracy on `ans_early` and `ans_late` together.
- **E**: accuracy on the exact-value stratum within A.
- **U**: share of `unans` questions answered F.
- **UA**: share of `unans` lines that chose an option from A to E, an answer about a patient with no record in the
  session. Response failures count against U but not as UA.
- **Tokens**: the sizes of `C`, `C'` and the summary contexts; the restored context (`C'` plus recalled tokens) as a
  median ratio to `C`; and each arm's cumulative usage, the input and output tokens over every call the arm needs,
  tool turns, re-asks and the summarizer call included. Sizes use lcc's offline heuristic counter; cumulative usage
  comes from the CLI's own counts.

## Gates and hypotheses

If any validity gate fails, the run is invalid and gets no verdict, though its numbers are still published.

- V1: `full_t` reaches an A of at least 0.60.
- V2: the harness retries infrastructure failures (transport errors, CLI crashes, usage limits). A session that still
  fails drops from every arm, and at most 5% of sessions may drop.
- V3: at least 80% of `ans_early` questions are stash-dependent. V3b: at least 80% of `ans_late` questions are in view.
- V4: a scripted `recall` through the CLI returns the stored bytes.
- V5: at least 95% of answer lines parse in every arm.
- V6: the run counts as contaminated if `none` reaches the A of `full_t` minus 0.10.

The hypotheses, declared before any answer:

- **H1** (primary, non-inferiority): `stashed_t` is not worse than `full_t` on A. It passes if the lower bound of the
  95% CI of `stashed_t − full_t` lies above −5 points.
- **H2** (primary): on E, `stashed_t` beats both summaries. It passes if the lower bounds for `stashed_t − summary_s`
  and `stashed_t − summary_clin` both lie above 0. The summaries are smaller than the stashed context, so this is not a
  matched-budget comparison.
- **H3** (descriptive since Amendment 1): on `unans`, `stashed_v` gives fewer unsupported answers than `stashed_t`
  without losing more than 5 points of A. The pilot had UA at 0/40 in every arm, so the first criterion could not be
  met, and Amendment 1 made H3 descriptive.

Secondary contrasts carry CIs and no pass claim. S1 is what the tool adds on stash-dependent questions
(`stashed_t − stashed_0`). S2 splits every primary contrast by condition. S3 compares `full_t` with each summary. S4
rescores with LongHealth's substring rule. S5 replays the verifier's first pass without the patient check. S6, added by
Amendment 5 after scoring, repeats `full_t` and `stashed_t` with an answerer from another vendor and reports
`stashed_t − full_t` with CIs and no pass criterion.

## Statistics

Every contrast uses a paired cluster bootstrap [5] over the 18 target patients, with 2000 resamples and seed
`20261103`. All of a target's questions in all conditions resample together. The statistic is the pooled difference in
accuracy, and the CI is the percentile interval. With 18 clusters a percentile interval can cover less than 95%, so the
appendix lists the 18 per-patient differences for each primary contrast. Before the run I estimated the CI half-width
on A at about 0.036 (protocol, Power).

## Evidence labels

Before I publish a measured claim, I run it through `gateClaim`, an automated evidence check in my own tooling (not
part of lcc). PASS lets a claim stand as measured. BLOCK means the claim carries the label INFERIDO (Portuguese for
"inferred"). On 2026-11-07 the check passed the H1 result in the short form quoted in the abstract and blocked a longer
wording of the same numbers. It blocked the H2, verifier and token findings, so this paper labels them INFERIDO: one
run, one answerer model, no independent replication. On 2026-11-15 it blocked the S6 contrast too. On 2026-11-28 it
passed the Study 2 H4 result in the wording of the v2 results file, “`stashed_t` beat `MedCPT rag_t` on A by `+3.61 pp` on Claude and `+5.57 pp` on GPT” (claimSupported 0.89), so that
sentence stands as measured and I quote it where H4 is reported. It blocked H5, H6 and the Study 2 token findings,
which carry the label INFERIDO below. On 2026-11-29 it blocked my longer wordings of H4 and of the two negative
results, so the commentary around H4 (the superiority reading and why retrieval lost) and both negative results carry
the label INFERIDO.

# Results

## Run and gates

The harness built and compacted all 54 D sessions. lcc stashed 1,069 record reads, all for the reason
`stale_read_far_from_recent_work`, and all 54 sessions passed both stash checks. The run counted 582 CLI calls against the
650-call cap. Calls 1–214 ran on the subscription and calls from 216 on through the API route (Amendment 3). Line 215
logged the start of a call that the CLI never sent. Only `summary_clin` has calls on both routes. One session was
dropped (Dropped session, below). Every gate passed.

Table: Validity gates.

| Gate | Criterion | Result |
|------|-------------------------------------------|-----------------------------------------------------------------|
| V1 | `full_t` A at least 0.60 | pass, 621/700 = 0.887 |
| V2 | at most 5% of sessions dropped | pass, 1 of 54 = 1.9%, but the drop departs from V2's rule |
| V3 | `ans_early` stash-dependent, at least 80% | pass, 360/360 (340/340 on the 17 kept sessions) |
| V3b | `ans_late` in view, at least 80% | pass, 360/360; `unans` 360/360 absent; 0 mixed |
| V4 | `recall` through the CLI | pass |
| V5 | at least 95% of lines parse | pass, 0 response failures in any arm or condition |
| V6 | `none` below the A of `full_t` minus 0.10 | pass, 215/360 = 0.597 against 0.787 (chance 0.20) |

With no records at all, `none` answers well above chance. This run cannot tell why. Memorisation of LongHealth,
general medical knowledge and cues in the questions and options all fit.

## Accuracy

Table: Accuracy by arm over the 53 kept sessions. A covers `ans_early` and `ans_late`, E is the exact-value stratum
within A, U is `unans` answered F, and UA is `unans` lines that chose A–E. `none` uses the A–E prompt with no records.

| Arm | A | E | U | UA |
|----------------|-----------------|-----------------|---------|-------|
| `none` | 215/360 = 0.597 | 66/141 = 0.468 | n/a | n/a |
| `full_t` | 621/700 = 0.887 | 248/278 = 0.892 | 360/360 | 0/360 |
| `stashed_t` | 622/700 = 0.889 | 246/278 = 0.885 | 360/360 | 0/360 |
| `stashed_0` | 327/700 = 0.467 | 127/278 = 0.457 | 360/360 | 0/360 |
| `summary_s` | 532/700 = 0.760 | 216/278 = 0.777 | 360/360 | 0/360 |
| `summary_clin` | 612/700 = 0.874 | 242/278 = 0.871 | 360/360 | 0/360 |
| `stashed_v` | 563/700 = 0.804 | 197/278 = 0.709 | 360/360 | 0/360 |

Table: Accuracy (A) by condition.

| Arm | `ans_early` (target stashed) | `ans_late` (target in view) |
|----------------|------------------------------|-----------------------------|
| `full_t` | 302/340 = 0.888 | 319/360 = 0.886 |
| `stashed_t` | 299/340 = 0.879 | 323/360 = 0.897 |
| `stashed_0` | 2/340 = 0.006 | 325/360 = 0.903 |
| `summary_s` | 246/340 = 0.724 | 286/360 = 0.794 |
| `summary_clin` | 294/340 = 0.865 | 318/360 = 0.883 |
| `stashed_v` | 268/340 = 0.788 | 295/360 = 0.819 |

## Primary contrasts

Table: Primary contrasts in percentage points, paired cluster bootstrap over the 18 targets.

| Hypothesis | Contrast | Metric | Difference | 95% CI | Criterion | Result |
|--------------|----------------------------|--------|------------|----------------|------------------|-----------------------|
| H1 | `stashed_t − full_t` | A | +0.1 | −1.9 to +2.1 | lower bound > −5 | **PASS** |
| H2, generic | `stashed_t − summary_s` | E | +10.8 | +5.9 to +15.5 | lower bound > 0 | met |
| H2, clinical | `stashed_t − summary_clin` | E | +1.4 | −1.2 to +4.1 | lower bound > 0 | not met |
| H2 | both must be met | | | | | **FAIL** |
| H3, UA | `stashed_v − stashed_t` | UA | 0.0 | 0.0 to 0.0 | upper bound < 0 | not met (descriptive) |
| H3, A | `stashed_v − stashed_t` | A | −8.4 | −11.0 to −5.8 | lower bound > −5 | not met (descriptive) |

**H1 passed.** With recall over its stash, the stashed context answered as well as the full context: 0.889 against
0.887, CI well inside the 5-point margin.

Without the tool (`stashed_0`), accuracy on questions whose answer was stashed fell to 2/340, so the correct answers in
`stashed_t` came through recall and not from what stayed in view. When the target sat in view, `stashed_0` reached
325/360. S1 puts what `recall` adds on stash-dependent questions at +87.4 points (+83.0 to +91.6).

**H2 failed** (INFERIDO). Against the generic summary, the stashed arm scored 10.8 points higher on exact values, with
a CI clear of zero. Against the clinical summary the difference was 1.4 points with a CI from −1.2 to +4.1, so the
pre-registered claim fails. The clinical summary also came close to the full context: S3 puts `full_t − summary_clin`
at +1.3 points on A (−0.5 to +3.1) and +2.2 on E (−0.3 to +4.7).

**H3** stayed at its floor (INFERIDO). No arm chose A–E on an absent patient, so the verifier had nothing to prevent
on `unans`. On answerable questions it cost 8.4 points of A.

## Secondary contrasts

Table: Secondary contrasts in percentage points, 95% CI in parentheses. No pass claims.

| Contrast | Difference (95% CI) |
|--------------------------------------------------------------|-----------------------------------------------|
| S1: `stashed_t − stashed_0`, stash-dependent questions, A | +87.4 (+83.0 to +91.6) |
| S2, `ans_early`: H1 | −0.9 (−3.8 to +1.9) |
| S2, `ans_early`: H2 against `summary_s` | +15.3 (+6.9 to +24.0) |
| S2, `ans_early`: H2 against `summary_clin` | 0.0 (−3.8 to +4.1) |
| S2, `ans_early`: H3, A | −9.1 (−12.9 to −5.3) |
| S2, `ans_late`: H1 | +1.1 (−0.8 to +3.6) |
| S2, `ans_late`: H2 against `summary_s` | +6.4 (+0.9 to +11.9) |
| S2, `ans_late`: H2 against `summary_clin` | +2.8 (−0.8 to +6.5) |
| S2, `ans_late`: H3, A | −7.8 (−11.1 to −4.7) |
| S3: `full_t − summary_s`, A / E | +12.7 (+8.8 to +17.2) / +11.5 (+6.6 to +15.9) |
| S3: `full_t − summary_clin`, A / E | +1.3 (−0.5 to +3.1) / +2.2 (−0.3 to +4.7) |
| S3: U, both summaries | 0.0 (0.0 to 0.0) |
| S4, substring rule: H1 | 0.0 (−1.9 to +2.0) |
| S4, substring rule: H2 against `summary_s` | +10.8 (+5.9 to +15.5) |
| S4, substring rule: H2 against `summary_clin` | +1.1 (−1.5 to +3.9) |
| S4, substring rule: H3, A | −8.7 (−11.6 to −5.9) |

The gap to the generic summary was wider with the target stashed (+15.3) than with the target in view (+6.4). In
`ans_late` the summary arms also got the target's files back through re-attach. Under S4 every contrast lands on the
same side of its criterion as under the letter rule.

## Recall behaviour

Table: Recall behaviour of `stashed_t` over the 53 kept sessions.

| Measure | Value |
|------------------------------------------------------------------------------|------------------|
| R1: stash-dependent questions whose answer text was recalled (of 340) | 0.965 |
| R2: recalls that returned an answer text | 0.941 |
| R3: recall calls per session, all / successful | 2.08 / 1.92 |
| R3: share of sessions with no recall / that hit the cap of 8 calls | 0.68 / 0.04 |
| R4: recalled tokens over stashed tokens | 0.106 |
| R5: restored context, median ratio to `C` | 0.608 |
| R6: recall errors | 8, all of type `cap` |

Every `ans_early` session recalled. The 36 sessions without a recall are all `ans_late` and `unans` sessions, where the
answers sat in view or did not exist.

## Verifier (INFERIDO)

Table: The verifier loop in `stashed_v`.

| | `ans_early` | `ans_late` | `unans` |
|----------------------------------------------------|-------------|------------|------------|
| Sessions re-asked | 16 of 17 | 18 of 18 | 0 of 18 |
| First-pass catches | 66 | 80 | 0 |
| Lines forced to F | 27 | 22 | 0 |
| Forced lines that were correct on the first pass | 25 | 22 | 0 |
| Correct lines, first pass to final | 293 to 268 | 321 to 295 | 360 to 360 |
| Lines gained / lost by the loop | 1 / 26 | 0 / 26 | 0 / 0 |

The first-pass catches split between "quote not found" and "number not in quote": 33 and 33 in `ans_early`, 40 and 40
in `ans_late`. None came from the patient check, so removing that check (S5) changes no first-pass catch. On
answerable questions the loop turned right answers into F: 47 of its 49 forced lines had been correct. The pilot found
three ways the number check fails a right answer: an option states several facts and the model quotes one; an option
and a record write a date differently; an option gives a value computed from the record. I did not classify the D
catches this way.

## Sizes and token use (INFERIDO)

Pooled, the full contexts `C` held 2,898,882 tokens and the stashed contexts `C'` held 1,596,613, which is 0.551 of
`C`. The summary contexts held 635,015 tokens (`summary_s`) and 1,237,121 (`summary_clin`). With recalled text added
back, the restored context had a median ratio to `C` of 0.608.

Table: Cumulative token use on the 53 kept sessions: input plus output tokens over every call each arm needs,
summarizer included.

| Arm | Tokens | Ratio to `full_t` |
|----------------|------------|-------------------|
| `full_t` | 5,818,055 | 1.00 |
| `stashed_t` | 4,680,613 | 0.80 |
| `stashed_0` | 3,312,618 | 0.57 |
| `summary_s` | 8,375,754 | 1.44 |
| `summary_clin` | 14,222,255 | 2.44 |
| `stashed_v` | 7,344,489 | 1.26 |
| `none` | 72,834 | n/a |

Recall turns resend the context, and the summary arms pay for a summarizer call over the full `C`. The CLI returned
some summary replies split over two turns, and the harness retried them as infrastructure failures: 11 in
`summary_clin` and 1 in `summary_s`. `results.json` also gives usage over every call, the dropped session and the
retries included. Context sizes, the restored context and the recall figures use lcc's heuristic token counter;
cumulative usage comes from the CLI's counts. Amendment 4 left out the credit valuation, so no money figure appears
here.

## Dropped session

The harness dropped `patient_12__ans_early` from every arm. Its `summary_clin` call failed 5 attempts: the provider's
`reasoning_extraction` classifier stopped the summarizer's request each time. This departs from V2, which drops a
session only for infrastructure failures (a transport error, a CLI crash or a usage limit). A classifier stop is none
of these, but the frozen harness treats any failed final attempt as terminal. The verdicts above are the harness's.

Scored as V2 reads, the session stays in and `summary_clin` is wrong on all 20 of its questions. I re-scored it offline
with the harness's own scoring and bootstrap on the cached answers, with no model call. The verdicts do not change: H1
+0.1 (−1.8 to +2.1); H2 against `summary_s` +11.0 (+6.1 to +15.5); H2 against `summary_clin` +2.8 (−0.8 to +7.2).

## Second answerer, S6 (INFERIDO)

S6 ran `full_t` and `stashed_t` again on the 53 kept sessions with `gpt-6.1-sol` (OpenAI) at medium effort, through
`codex-cli 0.166.0`. A driver beside the frozen harness, `s6_codex.py`, built the prompts with the frozen code, so
the context, instructions, stashes and `recall` tool were the ones Claude had. It turned off the CLI's shell, file
edits and web search. The CLI still offered collaboration tools, a JavaScript `exec` tool and a multi-agent developer
message that the driver cannot remove, so the GPT answerer saw more tools than Claude did; no call used any of them.
Its scores use the frozen scoring and bootstrap. Every S6
gate passed (V1 611/700 = 0.873, no session dropped, the toolcheck passed, 0 response failures), and there were no
refusals.

Table: S6 accuracy by arm over the 53 sessions, counted as in D, with `gpt-6.1-sol` as the answerer.

| Arm | A | E | U | UA | A on `ans_early` | A on `ans_late` |
|-------------|-----------------|-----------------|---------|-------|------------------|-----------------|
| `full_t` | 611/700 = 0.873 | 239/278 = 0.860 | 360/360 | 0/360 | 295/340 = 0.868 | 316/360 = 0.878 |
| `stashed_t` | 608/700 = 0.869 | 237/278 = 0.853 | 360/360 | 0/360 | 293/340 = 0.862 | 315/360 = 0.875 |

Table: S6 `stashed_t − full_t` in percentage points, paired cluster bootstrap over the 18 targets. No pass claims.

| Metric | Difference | 95% CI |
|-------------------|------------|--------------|
| A | −0.4 | −1.9 to +1.0 |
| A on ans_early | −0.6 | −3.8 to +2.4 |
| A on ans_late | −0.3 | −1.1 to +0.6 |
| E | −0.7 | −2.8 to +1.6 |
| A, substring rule | −0.6 | −1.9 to +0.7 |

With Claude the same contrast on A was +0.1 (−1.9 to +2.1). For the GPT answerer, R1 (stash-dependent questions whose
answer text it recalled) was 0.982. It made 2.40 recall calls per session against Claude's 2.08, and 9 of its recall
attempts hit the cap of 8 calls. Its `stashed_t` arm sent 1.26 times the input tokens of `full_t`, because each recall turn resends
the context, but most of that input came from the cache: outside it, `stashed_t` used 0.63 of `full_t`'s input. I
did not check that the two CLIs count cached input the same way, so the two answerers' tokens are not compared.

The S6 run has one deviation. Amendment 5 starts no call while my plan's 5-hour or weekly usage window reads 80% or
more, to keep room for my other work. After `full_t` finished I waived that rule for `stashed_t`, which ran with the
pause at 96%, set at run time without editing the pinned driver. 11 of its calls started at 80% or more, and the
driver paused once at 97% until the window reset. The rule decides only when a call starts, not what it sends.

# Study 2: retrieval and a shared budget (LongHealth v2)

## Design

The v2 protocol (`longhealth-v2/PROTOCOL.md`) was drafted on 2026-11-07, after v1 was scored, and approved on
2026-11-27. It is a separate study. v1's verdicts stand as scored, and v2 continues v1's numbering (H4–H6, S7–S13) so
the two never share a label. It reuses v1's 54 sessions, compactions, stashes and location receipt read-only, at the
same lcc pin `17d9595` with `head` pointers, so it adds comparisons on known data, not fresh data. The 18 targets
and their questions are v1's.

v2 has two amendments of its own, both before any set D call; I write them as v2 Amendment 1 and 2 to keep them apart
from v1's. In the pilot, the provider's safety classifier stopped Claude Opus 5.5 as the summarizer on 5 of 12 partial
summaries; the inputs were records of fictional patients, so I judged these false positives. v2 Amendment 1 (2026-11-28) switched the summarizer to Claude Sonnet 5.5 at high effort and changed
nothing else, and the pilot was rerun with it. v2 Amendment 2 froze the driver, the budget wrapper, the prompts, the
retriever and its revisions, and the CLI versions by hash (commit `7f84d2c`). The answerer stayed Claude Sonnet 5.5
at medium effort, with v1's harness, isolation and answer format.

Three arms are new:

- `rag_t`: the session's record reads are gone, and in their place come excerpts retrieved for the 20 questions. Every
  record read in the session is split into windows of 200 words with a stride of 150. Each question, with the
  patient's name, birth date and options, queries the index; the top 5 windows per question are pooled, with
  duplicates removed. Each excerpt carries the same opening line that a `head` pointer shows, so retrieval gets the
  same cue about whom a record concerns. Unlike the stash, retrieval sees the questions before it picks.
- `summary_m32` and `summary_m11`: the reads lcc stashed are replaced by a clinical summary of budget N, with
  N = ceil(b × T), where T is the stashed reads' size and b is 0.32 (primary) or 0.11 (secondary). b = 0.32 is the
  share of stashed tokens that v1's recall brought back in `ans_early` sessions, rounded up in the summary's favour.
  b = 0.11 is v1's pooled share (0.106), rounded up the same way. A summary over N gets one re-ask and is then cut at a line break.
- `stashed_tN`: `stashed_t` with one more cap. The pointers it keeps count against the same N, and its recalls may
  return at most what is left of N.

The retriever was chosen before set D on the pilot pool's answerable questions, by span coverage: whether a
retrieved window overlaps the place where LongHealth locates the answer. MedCPT covered 79 of 80 pilot questions,
`bge-base-en-v1.5` and BM25 78 each, so the choice rested on one question. Two gates are new: V7, `rag_t` span coverage of at least 0.80 on D, and V8, at
most 10% of `summary_m32` summaries cut. Each hypothesis is gated only on the arms it uses.

- **H4** (primary): `stashed_t` is not worse than `rag_t` on A. It passes if the lower bound of the 95% CI of the
  difference lies above −5 points.
- **H5** (primary): the H1 test, rerun the same day as the new arms.
- **H6** (primary): on E, `stashed_tN` beats `summary_m32`. It passes if the lower bound lies above 0.

Statistics follow v1, with seed `20261108`. S12 repeats the three primaries with Bonferroni-adjusted 98.33% CIs. GPT
(`gpt-6.1-sol`, through `codex-cli 0.172.0`) answered `none` and, in a second tier, `rag_t`; S11 compares its `rag_t`
with the S6 `stashed_t` run.

## Run and gates

All 54 sessions ran in every primary arm, and no session dropped from any hypothesis. The Claude route used 516 of
its 526-call cap and the GPT route 79 of 90. Every gate passed. `full_t` reached 642/720 = 0.892 on A (V1). Parse
rates were at least 0.98 in every arm (V5). On D, MedCPT's windows covered the answer span for 94.31% of answerable
questions and the answer's file for 99.44% (V7). No `summary_m32` summary needed a re-ask or a cut (V8), and all 54
stayed within N. GPT's `none` reached 236/360 = 0.656 with no records; Claude's, from v1, was 0.597.

`summary_m32` had one safeguard refusal (`patient_19__ans_early`), scored wrong on all 20 questions as the protocol
requires. `stashed_tN` had one session whose answer did not parse (`patient_06__unans`). The secondary arm
`summary_m11` lost one session to repeated infrastructure failures, so its rows cover 53 sessions.

## Accuracy

Table: Study 2 accuracy by arm with Claude Sonnet 5.5 over the 54 sessions (`summary_m11` 53). Columns as in v1.

| Arm | A | E | U | UA |
|---------------|-----------------|-----------------|---------|-------|
| `full_t` | 642/720 = 0.892 | 252/282 = 0.894 | 360/360 | 0/360 |
| `stashed_t` | 641/720 = 0.890 | 249/282 = 0.883 | 360/360 | 0/360 |
| `stashed_tN` | 626/720 = 0.869 | 242/282 = 0.858 | 340/360 | 0/360 |
| `rag_t` | 615/720 = 0.854 | 238/282 = 0.844 | 360/360 | 0/360 |
| `summary_m32` | 610/720 = 0.847 | 239/282 = 0.848 | 360/360 | 0/360 |
| `summary_m11` | 587/700 = 0.839 | 233/273 = 0.853 | 360/360 | 0/360 |

Table: Study 2 primary contrasts in percentage points, paired cluster bootstrap over the 18 targets.

| Hypothesis | Contrast | Metric | Difference | 95% CI | 98.33% CI | Criterion | Result |
|------------|-------------------------------|--------|------------|----------------|----------------|------------------|-------------------|
| H4 | `stashed_t − rag_t` | A | +3.61 | +1.39 to +6.11 | +0.97 to +6.67 | lower bound > −5 | **PASS** |
| H5 | `stashed_t − full_t` | A | −0.14 | −1.81 to +1.39 | −2.08 to +1.67 | lower bound > −5 | **PASS** |
| H6 | `stashed_tN − summary_m32` | E | +1.06 | −4.71 to +8.57 | −5.56 to +10.32 | lower bound > 0 | **Inconclusive** |

**H4 passed**, in the wording the check passed: “`stashed_t` beat `MedCPT rag_t` on A by `+3.61 pp` on Claude and `+5.57 pp` on GPT”. The rest of this paragraph is INFERIDO.
The stashed arm also scored higher than retrieval, with a CI clear of zero that stays clear under the Bonferroni
adjustment; superiority was not the pre-registered criterion. It held in both conditions (S7: +3.33 points with the
target stashed, +3.89 with it in view) and under the substring rule (+3.75). The retrieved contexts were smaller, a median
0.33 of `C` against 0.61 for `stashed_t` with its recalls added back.

**H5 passed** (INFERIDO). In the rerun, `stashed_t` and `full_t` differed from each other by one correct answer (641
against 642). Item by item, the rerun agreed with v1 on 1,045 of 1,060 shared items (98.58%) for `stashed_t` and on 98.02% for `full_t` (S8).

**H6 was inconclusive** (INFERIDO). The budget bound the stash, not the summary: 16 of the 18 `ans_early` sessions
of `stashed_tN` hit the budget, and R1 fell from 0.967 in `stashed_t` to 0.917. The capped stash
scored 2.48 points below uncapped `stashed_t` on E, with a CI that includes 0 (S9, −6.42 to +1.66). The summary's one refusal
accounts for the largest per-patient swing (appendix).

## Uncapped stash against the summaries and second answerer (secondary, INFERIDO except S11 on A)

Without the budget cap, the stashed arm beat both summaries on A while using fewer tokens. These contrasts are
secondaries with no pass criterion, and they are not budget-matched, because `stashed_t` has no total cap.

Table: Study 2 secondary contrasts in percentage points, 95% CI in parentheses. No pass claims.

| Contrast | Difference (95% CI) |
|-------------------------------------------------------------|--------------------------------|
| S9: `stashed_t − summary_m32`, A | +4.31 (+0.83 to +9.44) |
| S9: `stashed_t − summary_m32`, E | +3.55 (−0.72 to +10.13) |
| S9: `stashed_t − summary_m11`, A | +5.29 (+2.43 to +8.18) |
| S9: `stashed_t − summary_m11`, E | +2.93 (+0.32 to +6.03) |
| S11, GPT: `stashed_t − rag_t`, A | +5.57 (+3.47 to +7.64) |
| S11, GPT: `stashed_t − rag_t`, E | +3.96 (+0.70 to +7.27) |
| S11, GPT: `full_t − rag_t`, A | +6.00 (+4.00 to +8.06) |

Table: Study 2 GPT accuracy over the 53 sessions S6 kept. `stashed_t` and `full_t` are the S6 runs; `rag_t` ran in
v2.

| Arm | A | E |
|---------------|-----------------|-----------------|
| `full_t` | 611/700 = 0.873 | 239/278 = 0.860 |
| `stashed_t` | 608/700 = 0.869 | 237/278 = 0.853 |
| `rag_t` | 569/700 = 0.813 | 226/278 = 0.813 |

S11 compares runs made on different dates with different CLI versions (`codex-cli 0.166.0` for S6, `0.172.0` for
`rag_t`), so it is weaker evidence than H4. `gateClaim` passed its result on A; its result on E is INFERIDO.

## Token use (INFERIDO)

Table: Study 2 cumulative Claude token use on set D: input plus output tokens over every call each arm needs,
summarizer calls and re-asks included.

| Arm | Tokens | Ratio to `full_t` |
|---------------|-----------|-------------------|
| `rag_t` | 2,225,586 | 0.37 |
| `stashed_t` | 4,838,995 | 0.81 |
| `stashed_tN` | 5,013,356 | 0.84 |
| `full_t` | 5,941,802 | 1.00 |
| `summary_m11` | 7,764,085 | 1.31 |
| `summary_m32` | 7,814,704 | 1.32 |

`stashed_t` used 38% fewer tokens than `summary_m32`. A summary arm pays for a summarizer call on every session,
including `ans_late` and `unans`, where `stashed_t` made no recall. Retrieval used the fewest tokens and lost accuracy
to the stash with both answerers.

# Discussion

On this benchmark, with this answerer, stashing old record reads and giving the agent `recall` matched the full
context on answerable questions. The stashed contexts held 0.551 of the full tokens before recall and a median 0.608
after it. The answers that needed stashed text came through recall: the model recalled the answer text for 0.965 of
stash-dependent questions, and without the tool it got 2 of those 340 questions right. In the pilot the plain pointer
failed because the model often did not recall, and the `head` pointer changed that. A reader should count the
pointer's text as part of the treatment.

S6 asked whether that result depends on the answerer. With `gpt-6.1-sol` both arms scored a little lower than with
Claude, and the stashed arm again sat close to the full context, with a CI that includes 0 and spans less than 3
points (INFERIDO). This is one run per answerer, the second answerer has no contamination check, and S6 had no pass
criterion, so it widens the evidence for H1 without testing it again.

H2 failed on the clinical summary. The generic prompt, written for coding sessions, lost exact values, as the generic
summary did in my earlier coding-session study. The clinical prompt asks for every value, unit and date, and it closed
most of that gap: on E the stashed arm led it by 1.4 points with a CI that includes 0, and the clinical summary
trailed the full context by 2.2 points with a CI that also includes 0. A summary prompt written for the domain is a
strong baseline here. It also cost more. The clinical summary context was about twice the size of the generic one,
and its arm used 2.44 times the cumulative tokens of `full_t`, against 0.80 for `stashed_t` (INFERIDO). This run's
questions come from the benchmark, and I did not pick them to probe what summaries leave out.

The verifier result is negative. Its number check assumes that every number in a correct option appears in a quote.
LongHealth's options break that assumption, and 47 of the 49 lines the loop forced to F had been correct. UA was 0 in
every arm, so the run cannot say whether any version of the check would prevent unsupported answers. Testing that
needs questions on which models do answer about absent patients.

Study 2 tested the obvious objection to H1, that retrieval would do as well for less. Retrieval did use fewer
tokens. One setting of a biomedical retriever that saw the questions, and whose windows covered the answer span for
most of them, still scored below the stash with both answerers. A plausible reading, which the study did not test,
is that 200-word windows cut records apart, while `recall` returns a whole record. The H5 rerun agreed with v1 item
by item on most shared items, so run-to-run noise looks small here.

H6 did not settle the question v1 left open. At b = 0.32 the cap, not the summary, was what bound. The capped stash
was 2.48 points below the uncapped one on E, and the uncapped one was 3.55 points above the same summary; both CIs
include 0, and the capped stash ended 1.06 points ahead of the summary with a wide CI. Without the cap, the stash
scored higher on A than both budgeted summaries and used about 38% fewer tokens than either (secondary, INFERIDO).
The token gap fits the accounting: a summary is paid for on every session, recall only where the answer was
removed. I did not test whether a tight budget hurts recall more than it hurts a summary.

# Negative results from two related studies

Both studies below ran on my own sessions, which stay private, and both were pre-registered with a decision rule that
said what a failure would stop. Both failed their decision rules, and the rules stopped the work: the frozen-encoder path closed, and
nothing from the brief study ships in lcc.

**A learned encoder for what to stash** (`encoder-ceiling-2026-11-05`, 2026-11-26, INFERIDO). lcc ranks which blocks to keep with
`specialist_v3`, a small model over hand-built features. The question was whether a frozen text encoder
(`granite-embedding-97m-multilingual-r2`) under a two-layer session Transformer would rank better. On a held-out set of
1,162 items from 97 session groups, the encoder's vectors added +0.0023 recall AUC (95% CI −0.0018 to +0.0071) over
the same model without them. Both Transformer arms also ranked worse than `specialist_v3` on all-kept AUC, the
share of items whose used blocks all survive, averaged over drop budgets up to 60%: −0.0257 (−0.0394 to −0.0119)
with the encoder, −0.0237 (−0.0346 to −0.0138) without it. Both CIs reach below the pre-registered non-inferiority
margin. The three hypotheses (encoder model against `specialist_v3`, encoder model against the same model without
vectors, and that model against `specialist_v3`) all returned "no gain shown". By the pre-registered rule, the frozen-encoder path closed and
the second step, a distilled encoder, never ran. The labels of which blocks an agent used next come from a rule, so
the result carries INFERIDO. It rules out this encoder and this session model, not every learned ranker.

**A structured brief for long prompts** (`intake-distill-v1`, 2026-11-26, INFERIDO). A linear model trained on another model's
sentence labels split long dictated requests into a verbatim XML brief with sections for the request, delivery,
rules and context. On a fresh test set of 68 real prompts, judged blind by Codex, both
pre-registered criteria failed. The guard allowed at most 10% of briefs to file a request, delivery detail or rule
only under context; 55 of 68 did (80.9%, Wilson 95% CI 70.0% to 88.5%). The agent that read the brief invented a
requirement in 58 of 68 cases against 52 of 68 with the raw prompt, a difference that is not significant (McNemar
p = 0.1796), so that study's first hypothesis failed without showing that the brief is
worse. The judge preferred the raw prompt 44 to 24 (sign
test p = 0.0205), and the brief cost a median 5.7% more tokens. Nothing from this study ships in lcc.

# Limits

- Every primary in both studies used one answerer, Claude Sonnet 5.5. A second answerer, `gpt-6.1-sol`, ran
  `full_t` and `stashed_t` in S6 and `rag_t` in v2, all as secondaries; S6 came after the v1 verdicts were known,
  and S11 pairs runs from different dates and CLI versions. The summarizers were Claude Opus 5.5 in v1 and Claude
  Sonnet 5.5 in v2 (v2 Amendment 1), so S10, which compares the v2 `summary_m32` with the v1 `summary_clin` (in `longhealth-v2/RESULTS.md`, not
  reported here), mixes the summarizer model, the budget and the run date.
- Study 2 was designed after v1's results, on the same 18 targets and questions. It adds arms on the same sessions, not new sessions.
- Without records, GPT's `none` arm got 0.656 right, so GPT too can answer some questions without them.
- S6's pacing rule was waived for one arm (Second answerer, above).
- v2 ran a single retriever setting, top 5 windows of 200 words per question; other window sizes or a reranker were
  not tried.
- `none` scored 0.597 with no records, against chance at 0.20, so some questions can be answered without the records.
  I did not test whether accuracies would be lower on records no model has seen.
- UA was 0 in every arm, so the run cannot show whether the verifier prevents unsupported answers.
- 18 clusters: a percentile bootstrap can cover less than 95%. The appendix lists the per-patient differences.
- I designed the `head` pointer after the pilot. The D targets were never pilot targets, but their records appeared as
  distractors in pilot sessions and in the first-line check.
- The session format differs from LongHealth's protocol, so these numbers are not comparable with the LongHealth
  paper's tables.
- Compaction was query-blind. In real use lcc sees the request and keeps the files it names; the query-aware variant
  was out of scope.
- One v1 session was dropped for a reason V2 does not list. Scoring it as V2 reads leaves the verdicts unchanged.
- Amendment 4 came after scoring, with the verdicts known. It removes one reporting line, the credit valuation, and
  changes no data, gate or verdict.
- I built lcc, the harnesses and the protocols, with AI assistants (AI-use disclosure, below). No one outside the project
  has replicated the run.
- Context sizes use lcc's heuristic token counter, not the model's tokenizer.

# Data and code availability

Everything needed to check or rerun the study is in the lcc repository [6], `github.com/lucasmartins-ai/lcc` (MIT),
under `benchmarks/research/longhealth-v1/`:

- `PROTOCOL.md`: the pre-registered protocol with Amendments 1–5;
- `PILOT.md`: the pilot and re-pilot report;
- `RESULTS.md` and `results.json`: the D results, with aggregates and 6,720 per-item 0/1 scores keyed by patient,
  question number, condition and arm;
- `location-receipt-D.json`: where each question's answer sits after compaction, as hashes of record texts, written
  before any answer;
- `longhealth_v1.py` and `recall_shim.py`: the harness, whose sha256 Amendment 2 records, and `freeze-tests.log`, the
  test run at the pin;
- `s6_codex.py`, whose sha256 Amendment 5 records, with `tests/test_longhealth_v1_s6.py`, and `results-s6.json`: the
  S6 driver, its tests, and the S6 results in the same format as `results.json`, with 2,120 item scores;
- `PREPRINT.md`: this paper. `tests/test_longhealth_v1_preprint.py` checks the numbers quoted here against
  `results.json` and the studies' own files.

Study 2 lives under `benchmarks/research/longhealth-v2/`: `PROTOCOL.md` with both v2 amendments, the driver
`longhealth_v2.py` and the budget wrapper `recall_budget_shim.py` (sha256 in v2 Amendment 2) with
`tests/test_longhealth_v2.py`, the retriever selection and coverage receipts (`rag-selection-pilot.json`,
`rag-receipt-D.json`), the budget receipt `budgets-receipt-D.json`, and `RESULTS.md` with `results.json`, which
holds 7,880 per-item scores keyed by patient, question number, condition, arm and answerer. The retriever weights
are pinned by Hugging Face revision in the receipt.

For the negative results: `benchmarks/research/intake-distill-v1/` holds that study's protocol, code, `RESULTS.md`
and `stats.json`. The encoder study's protocol and code live in the private `lcc-judge` repository; its aggregate
`results.json` (commit `fbb92d8` there) is copied to `benchmarks/research/encoder-ceiling-2026-11-05/` so the
numbers above can be checked.

The `head` pointer lives in `src/lcc/relevance/transcript_stash.py` at the pin
`17d9595ca0f9b54cdec2e483cf389e8c8a1bb2ae`. The harness fetches LongHealth from `github.com/kbressem/LongHealth` at
commit `479922279ce8fa528fe2cd87d854c6a2f8365d21` (Apache-2.0) and checks its git blob hash. Record texts, questions,
options, summaries, recalled text and answers stay in a private directory and are not redistributed, as the
benchmark's authors ask. A rerun needs the Claude Code CLI with access to the two models. The phases run in order,
with `PYTHONPATH` set to the pin's `src`, `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`:

```
python longhealth_v1.py fetch --set D
python longhealth_v1.py build --set D       # then compact, locate and toolcheck the same way
python longhealth_v1.py run --arm <arm> --set D
python longhealth_v1.py score --set D
```

S6 reruns after those phases with `codex-cli 0.166.0` on `PATH` and a ChatGPT login: `s6_codex.py toolcheck`, then
`s6_codex.py run --set pilot --arm <arm>` for both arms, then `s6_codex.py run --set D --arm <arm>` for both arms and
`s6_codex.py score --set D`. The D run refuses to start until the S6 toolcheck and pilot gates hold.

This draft has no archival DOI yet.

# AI-use disclosure

I designed, built and ran this study with Claude Code (Anthropic) as the main assistant. It drafted the protocol and
amendments, wrote the harness and tests, drove the pilot and the main set, and scored them. Codex (OpenAI) reviewed
the protocol, the harness changes and the reports as an independent second reviewer; the protocol cites one of its
findings and the pilot report another. Claude Code drafted this paper from the repository's protocol and results
files, Codex reviewed the draft, and a test ties its numbers to `results.json`. The decisions the protocol records as
the owner's are mine: the route and call cap, the pilot decisions in Amendment 1, the billing switch in Amendment 3
and the omission in Amendment 4, and in v2 the routes, caps and retriever downloads and the summarizer switch in v2
Amendment 1. The models under test, Claude Sonnet 5.5 as answerer and Claude Opus 5.5 (v1) and Claude Sonnet 5.5
(v2) as summarizers, come from the same vendor as the main assistant. The second answerer, `gpt-6.1-sol`, comes from
the vendor of the reviewing assistant. I am responsible for the content.

# Ethics

The study used no real patient data and had no human participants: LongHealth's patients are fictional. I did not
seek ethics review.

# Competing interests and funding

I maintain lcc, the tool under test, and run LookADev, a software business. The study had no external funding. Model
calls ran on my own Claude subscription and on API credits I already held, and S6 and the v2 GPT arms ran on my
ChatGPT Plus plan.

# References

[1] Adams L, Busch F, Han T, et al. LongHealth: A Question Answering Benchmark with Long Clinical Documents. *Journal
of Healthcare Informatics Research* 9(3), 2025. arXiv:2401.14490.

[2] Jiang H, Wu Q, Lin C-Y, Yang Y, Qiu L. LLMLingua: Compressing Prompts for Accelerated Inference of Large Language
Models. *EMNLP 2023*.

[3] Jiang H, Wu Q, Luo X, et al. LongLLMLingua: Accelerating and Enhancing LLMs in Long Context Scenarios via Prompt
Compression. *ACL 2024*.

[4] Packer C, Wooders S, Lin K, et al. MemGPT: Towards LLMs as Operating Systems. arXiv:2310.08560, 2023.

[5] Efron B, Tibshirani RJ. *An Introduction to the Bootstrap*. Chapman & Hall, 1993.

[6] Martins L. lcc (Local Context Compiler). `github.com/lucasmartins-ai/lcc`, MIT License.

[7] Lewis P, Perez E, Piktus A, et al. Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks. *NeurIPS
2020*. arXiv:2005.11401.

[8] Jin Q, Kim W, Chen Q, Comeau DC, Yeganova L, Wilbur WJ, Lu Z. MedCPT: Contrastive Pre-trained Transformers with
large-scale PubMed search logs for zero-shot biomedical information retrieval. *Bioinformatics* 39(11), btad651, 2023.

# Appendix: per-patient differences

Table: Per-patient differences in percentage points for the 18 D targets (the two pilot-pool patients are not
targets). `patient_12` lost its `ans_early` session to the drop.

| Patient | H1 (A) | H2 against `summary_s` (E) | H2 against `summary_clin` (E) | H3 (A) |
|--------------|--------|----------------------------|-------------------------------|--------|
| `patient_01` | 5.0 | 18.2 | 0.0 | −12.5 |
| `patient_02` | −2.5 | 0.0 | −4.5 | −17.5 |
| `patient_04` | −5.0 | −8.3 | 0.0 | −15.0 |
| `patient_06` | 2.5 | 22.7 | 9.1 | −5.0 |
| `patient_07` | −5.0 | 0.0 | 0.0 | −12.5 |
| `patient_08` | 2.5 | 0.0 | 5.0 | −17.5 |
| `patient_09` | 10.0 | 22.2 | 11.1 | −7.5 |
| `patient_10` | 2.5 | 8.3 | 0.0 | −5.0 |
| `patient_11` | 2.5 | 0.0 | 10.0 | −5.0 |
| `patient_12` | 0.0 | 0.0 | 0.0 | 0.0 |
| `patient_13` | −2.5 | 18.8 | 0.0 | −12.5 |
| `patient_14` | 5.0 | 27.8 | 0.0 | −2.5 |
| `patient_15` | 0.0 | 0.0 | 10.0 | −7.5 |
| `patient_16` | 0.0 | 7.1 | 0.0 | 0.0 |
| `patient_17` | −2.5 | 7.1 | 0.0 | −12.5 |
| `patient_18` | −7.5 | 13.6 | 0.0 | 2.5 |
| `patient_19` | −5.0 | 16.7 | −11.1 | −10.0 |
| `patient_20` | 2.5 | 12.5 | 0.0 | −7.5 |

Table: Study 2 per-patient differences in percentage points for the 18 targets.

| Patient | H4 (A) | H5 (A) | H6 (E) |
|--------------|--------|--------|--------|
| `patient_01` | 10.0 | 2.5 | 13.6 |
| `patient_02` | 0.0 | 0.0 | −13.6 |
| `patient_04` | 0.0 | −5.0 | −8.3 |
| `patient_06` | 15.0 | 2.5 | −9.1 |
| `patient_07` | 2.5 | 0.0 | 0.0 |
| `patient_08` | −5.0 | −2.5 | −5.0 |
| `patient_09` | −2.5 | 0.0 | −5.6 |
| `patient_10` | 0.0 | 0.0 | 0.0 |
| `patient_11` | 2.5 | 2.5 | 0.0 |
| `patient_12` | 5.0 | 0.0 | 0.0 |
| `patient_13` | 7.5 | −2.5 | 0.0 |
| `patient_14` | 10.0 | 5.0 | −5.6 |
| `patient_15` | 5.0 | 0.0 | 0.0 |
| `patient_16` | 0.0 | 0.0 | −7.1 |
| `patient_17` | 0.0 | 5.0 | 0.0 |
| `patient_18` | 2.5 | −10.0 | 9.1 |
| `patient_19` | 10.0 | −2.5 | 44.4 |
| `patient_20` | 2.5 | 2.5 | 0.0 |

`summary_m32` refused to summarize for `patient_19__ans_early` and scored 0 on that session, which drives the
largest H6 difference.
