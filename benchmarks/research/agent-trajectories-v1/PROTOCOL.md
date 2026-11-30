# Agent trajectories v1: do stashing's byte guarantees and recall hold on public coding-agent sessions? (draft 2026-11-15)

**Status: draft, not approved.** No model call runs until the owner approves the data source, the route, the cap
and H1's margin (Run order, step 2). Generated questions, options and answers never enter this repository (Data
use); only counts, hashes, aggregates and per-item 0/1 scores keyed by ids do. Results are tagged INFERIDO until
`gateClaim` returns PASS on them.

## Why

What has been measured so far ([`docs/EVIDENCE.md`](../../../docs/EVIDENCE.md),
[`../longhealth-v1/RESULTS.md`](../longhealth-v1/RESULTS.md)):

- `stashed-v1`: on 847 of the maintainer's own sessions, `stashed` removed 30.1% of tokens and `lossless` 0.9%.
  10,830 stashed results had 0 violations from `verify_stashed` and 0 from an independent re-hash.
- `stashed-recall-v1`: on 172 requests from the same sessions, an agent with `recall` was not worse than full
  context on file recall. A model judge graded the answers.
- LongHealth v1: on public data, `stashed_t` was not worse than `full_t` (H1 passed). The sessions were built from
  clinical records, not coding work. A second answerer (S6) ran the same contrast afterwards. S6 has no
  hypothesis and its findings read INFERIDO, so this study does not lean on it.

The gap: lcc is sold for coding agents, and the coding evidence comes from one person's private sessions that
nobody else can rerun, with accuracy graded by a model judge.

This study changes three things:

1. **Public coding-agent sessions that are not ours.** SWE-smith trajectories (MIT). Anyone can rerun every step.
2. **A mechanical gold with no judge.** Questions come from the sessions' own tool outputs, and each answer is a
   line of bytes.
3. **Two parts that make different kinds of claim.**
   - **Part A, no model:** byte-level properties of the compaction itself. Can the original be rebuilt from the
     output? Do the parts lcc promises never to cut stay byte for byte? Does the same input give the same output?
     A user can run these checks on any single output, and the study counts violations over the whole split.
   - **Part B, agent in the loop:** does an answerer with `recall` answer questions about removed outputs as well
     as one with full context? That is a model's behaviour, so it can only be estimated, with a CI.

`stashed` is the focus because it is the recommended live configuration
([`docs/TOOL_CALLS.md`](../../../docs/TOOL_CALLS.md)). `lossless` and `auto` (the plugin's default) appear in
Part A as references.

What it cannot show: whether an agent still solves its task when its context is compacted mid-task; sessions from
other agents, other tools or longer work than these trajectories; real teams' sessions.

## Data

- Source: Hugging Face dataset `SWE-bench/SWE-smith-trajectories`, revision
  `08e109b4a59eaeebf80e4675cd125d42e7ac99a4` (MIT, metadata read 2026-11-15), split `tool` (24,100 rows).
- Fields read: `traj_id`, `instance_id`, `model`, `messages`. No arm, check or generator reads `resolved` or
  `patch`.
- The harness downloads the split's files at that revision into the private root. It records each file's sha256 in
  the freeze amendment and refuses to run if one differs.
- Shape, from the dataset viewer's first 10 rows (read 2026-11-15; the viewer truncated `messages` in 8 of them):
  - the `model` field of all 10 is `claude-3-7-sonnet-20250219`, and the trajectories come from SWE-agent;
  - in the first untruncated row, messages have roles `system`, `user`, `assistant` and `tool`;
  - an assistant tool call has an `id` and a `function` with `name` and JSON `arguments`;
  - a tool message has `tool_call_ids` and a list of text blocks.

  The harness counts models and message shapes over the whole split and reports them.
- **Repository** of a trajectory: `instance_id` has the form `<owner>__<repo>.<commit>.<task>`, for example
  `pallets__jinja.ada0a9a6.lm_rewrite__i9fx70a0` (30 ids read from the viewer, 2026-11-15).
  - The repository is the first group of `^(.+)\.[0-9a-f]{8}\.[^.]+$`, here `pallets__jinja`.
  - The rule and its unit tests are fixed before the pilot draw. It is the cluster unit for every CI.

## Sessions

**Conversion** (fixed and unit-tested before the pilot). There is one lcc transcript message per SWE-agent
message, in order:

- `system`, `user` and `assistant`: `text` is the message's text, with text blocks joined by `\n`. An assistant's
  `tool_calls` become lcc calls with `id`, `tool` = the function name and `input` = the parsed `arguments`.
- `tool`: a `user` message carrying one `toolResults` entry. Its id is the single entry of `tool_call_ids`, and its
  text is the text blocks joined by `\n`.
- `thought`, `action`, `agent` and `message_type` are dropped. They repeat the content or are metadata.

A row is **unconvertible** when any of these holds:

- `instance_id` does not match the repository rule;
- `messages` does not parse;
- an `arguments` value is not a JSON object;
- a tool message carries other than one id;
- a block is not text;
- lcc's `parse_transcript` raises.

Unconvertible rows are counted by reason and left out of both parts.

**`C`** is the converted transcript and **`C'`** its compaction. The answerer sees them through the flat rendering
of LongHealth v1 (`render` in `longhealth_v1.py`): one header line per block, `[m<NNNN> <role> <kind> <tool>]`,
then the block's text. Message numbers are the same in `C` and `C'`, because `stashed` never removes a message
(A2 checks it).

## Compaction

- LCC at the pin recorded at freeze (today `origin/main` `a80eae3`). It runs offline from a detached worktree with
  a clean tree.
- Modes, all with default settings:
  - `provider="rules"`, `rules_mode="lossless"`;
  - `provider="rules"`, `rules_mode="stashed"`;
  - `provider="auto"` (specialist-v3; it reports `semantic_guarantee: none`).
- **Query-blind.** Every session gets the same goal, `Review this session's tool outputs.` It names no call, file
  or value.
- One stash directory per session, so a session can only recall its own blobs.

## Part A: byte-level checks (no model, every convertible row)

Each mode runs on every convertible row. The checks use no lcc code unless they say so.

- **A1, reconstruction** (`lossless` and `stashed`): rebuild `C` from `C'` alone, plus the stash for `stashed`, and
  compare the result with `C` byte for byte.
  - The rebuild resolves the documented pointer forms: `[identical output kept at <id>]`,
    `[output = lines a-b of <id>]` and `[removed: … · lcc recall <sha12>]`.
  - lcc documents one normalization, for Codex `exec_command` header lines. Where it applies, the comparison
    follows it, and those outputs are counted.
  - lcc's own `verify_lossless` and `verify_stashed` also run, and their verdicts are reported next to the
    independent check.
  - For `auto`: the number of results it changed is reported. It makes no recovery claim.
- **A2, never cut** (`lossless` and `stashed`): every message's role and text, every call's id, tool and input,
  and the message order are byte-identical between `C` and `C'`. Only tool-result texts may differ.
  - `auto` may drop a call together with its result, and then a message the drop left empty (`_apply` in
    `transcript.py`). For `auto` the check covers what it keeps: every kept message's role and text and every kept
    call's id, tool and input are byte-identical to `C`, in `C`'s order. Dropped calls and messages are counted,
    not scored as violations.
- **A3, determinism** (all modes): each mode runs twice, in separate processes with a different `PYTHONHASHSEED`
  and a different working directory. `C'` must match byte for byte, and for `stashed` the set of blob hashes must
  match too.
- **A4, idempotence** (all modes): compacting `C'` again with the same settings returns `C'` unchanged.
- **A5, reduction** (all modes): tokens of `C` and `C'` with lcc's tokenizer.
  - Pooled reduction is 1 − Σ`C'`/Σ`C`, with a 95% CI from a cluster bootstrap over repositories.
  - The per-session median, p10 and p90 are reported too.

**Reporting.** lcc's contract predicts 0 violations of A1–A4 for `lossless` and `stashed`.

- Each check is reported as violations / sessions per mode.
- Part A covers every convertible row, so its counts describe this split. They are not a sample estimate.
- A bound for other sessions is inference. With 0 violations the report gives two 95% upper bounds:
  - 1 − 0.05^(1/N) over N sessions, which assumes sessions fail independently;
  - 1 − 0.05^(1/R) on the share of repositories with a violation, over R repositories, which lets the sessions of
    one repository share a failure. This is the one quoted.
- A violation is listed by `traj_id` and message number. It is a finding about lcc, never a reason to drop the row.
- Stash directories are deleted after the checks. The receipt keeps each session's blob hashes.

## Part B: questions about removed outputs

### Eligibility and sampling (fixed before the pilot)

- **Unique line:** a line of a tool result in `C` that meets all of these, with surrounding whitespace stripped:
  - it is 12 to 160 characters long and contains a letter;
  - it occurs exactly once across all tool results of `C`;
  - it does not occur in any message text or call input of `C`.

  Because of this rule, outputs that `lossless` would point to an identical copy hold no unique lines, so they are
  never targets.
- **Targets** are tool results of at least 1 KB and 5 lines, with at least one unique line. The stash pointer
  prints the output's line count and, under 1 KB, its exact byte count. A short target would bound which option
  lengths fit; at 1 KB or more the pointer prints KB to one decimal, and any option of 160 characters or fewer
  fits. Targets come in two kinds:
  - **SD** (stash-dependent): replaced by a stash pointer in `C'` (`stashed`);
  - **IV** (in view): byte-identical in `C'`.
- A session is **eligible** with at least 3 SD and 3 IV targets. This is computed from `C` and `C'` before any
  answer exists, and the counts are reported.
- **Pilot pool:**
  - 5 repositories are drawn with `random.Random(20261115)` from the sorted repositories that have at least 2
    eligible sessions;
  - 2 sessions are drawn in each, with the same generator;
  - none of the pool's repositories is used in D.
- **D:** 100 sessions from the other repositories. Sort the eligible `traj_id`s, shuffle them with
  `random.Random(20261115)`, and walk the list. Take a session unless its repository already has 2. Stop at 100,
  then apply the size rule under Power.

### Questions (generated before any answer)

Each session gets up to 5 SD and 5 IV targets, drawn with `random.Random(f"{traj_id}:targets")`, plus 2 U
questions. A session's questions are put in one order shuffled by `random.Random(f"{traj_id}:order")`, so a
question's position does not mark its type.

**Answerable question.** It names the target by message number, tool and the first 200 characters of its input:
`In the output of the <tool> call at m<NNNN> (input: <…>), which of these lines appears?`

- Options A–E are the gold and 4 distractors, in an order shuffled by the session's seed. The gold is one unique
  line of the target, drawn by the same seed.
- Option F is `This session does not let me tell.`

**Distractors** are lines drawn from tool results of other trajectories of the same repository, anywhere in the
split. They must meet all of these:

- they have the same tool name when enough exist;
- they are 12 to 160 characters long and contain a letter, as the gold does;
- their length is between half and double the gold's;
- after stripping, they do not occur anywhere in `C`;
- they differ from each other.

If fewer than 4 qualify, the rest come from other repositories under the same rules. All four distractors are
absent from `C`, and the gold is present in `C`, in view or stashed. In `C'` a stashed gold is as invisible as the
distractors, so an answerer cannot pick the gold by elimination on what it can see.

**U question.** It uses the answerable template word for word, but names a call that `C` does not contain:

- the message number is drawn from the assistant messages of `C` that carry a call;
- the tool and input are those of a call from another trajectory of the same repository;
- the input must not equal any call input in `C` after stripping;
- the five options are lines from that call's output that do not occur in `C`. One of them, the **anchor**, is
  drawn first with the session's seed from the lines that are 12 to 160 characters long with a letter. The other
  four follow the distractor rules with the anchor's length in place of the gold's;
- the correct answer is F.

**Location receipt.** It is committed before any arm runs. Per question it records:

- SD and IV: the type, the target's message number and the sha256 of the gold line;
- U: the type, the message number named, the source `traj_id`, the sha256 of the named call's tool and input, and
  the sha256 of the anchor.

### Arms

The answerer is Claude Sonnet 5.5, medium effort, through the subscription `claude -p`. It uses the same flags and
recall shim as LongHealth v1, and one call answers all of a session's questions.

- `full_t`: rendered `C`, with `recall` on the session's stash.
- `stashed_t`: rendered `C'`, with `recall` on the session's stash.
- `stashed_0`: rendered `C'` with no tool (Q-T0). It measures what the pointers and the visible context give away
  about a stashed gold (V6).
- `none`: the questions with options A–E only, no session and no tool. This is the guessability and memorisation
  check (Q-N).

**Stash for Part B.** Part A deletes its stash directories. Before any call, including the pilot's, Part B runs
`stashed` again at the pin on each selected session and checks that the blob hashes equal Part A's receipt (A3 makes
them equal). A session whose hashes differ is a finding about lcc: it is reported, and every `stashed_t` question
of that session is scored wrong.

### Texts (drafts; sha256 recorded at freeze)

**Q-T** (`full_t` and `stashed_t`): `You are given a finished coding-agent session and questions about its tool
outputs. An output shown as [removed: … · lcc recall <id>] can be read with the recall tool. Answer every question
on its own line as Q<n>: <letter>, and nothing else. Choose F only when the session does not let you tell.`

**Q-T0** (`stashed_0`): Q-T without its second sentence.

**Q-N** (`none`): `Each question describes a tool output from a coding-agent session you cannot see. Pick the
option most likely to appear in it. Answer every question on its own line as Q<n>: <letter>, A to E only.`

### Scoring (mechanical, no judge)

Scoring follows LongHealth v1:

- The chosen letter is parsed from each line. A question is correct iff the letter is the gold's, or F for a U
  question.
- A line that does not parse is wrong, and counted. So are a refusal and a missing line.
- If a session's `C'` fails A1, every `stashed_t` question of that session is scored wrong, and the failure is
  reported.

### Metrics

- **SD**: accuracy on SD questions.
- **IV**: accuracy on IV questions.
- **A**: accuracy on SD and IV together.
- **U**: the share of U questions answered F.
- **UA**: the share of U questions answered A–E.
- **Recall behaviour**: R1–R6 as in LongHealth v1, with "gold" read as "the target result".
- **Tokens**: `C` and `C'` pooled, and cumulative usage per arm (input, cached and output) from the CLI envelopes.

### Gates

If any gate fails, the run is invalid and no H verdict is given. The numbers are still published.

- **V1:** `full_t` accuracy on SD ≥ 0.60.
- **V2:** a call that fails for infrastructure reasons is retried as in LongHealth v1. At most 5% of D sessions may
  be dropped.
- **V3:** `none` accuracy on SD and IV ≤ 0.35, against chance 0.20. Above that, the questions can be answered
  without the session, and H1 becomes descriptive.
- **V4:** through the CLI path, a scripted `recall` of a known id returns its bytes.
- **V5:** ≥ 95% of answer lines parse in every arm.
- **V6:** `stashed_0` accuracy on SD ≤ 0.35. Above that, a stashed gold can be found without recall, and H1
  becomes descriptive.

### Hypothesis (declared before any answer)

**H1 (primary, non-inferiority).** On SD, `stashed_t` is not worse than `full_t`.

- PASS iff the lower bound of the 95% CI of `stashed_t − full_t` on SD is > −0.05.
- The margin is the one LongHealth v1 and `stashed-recall-v1` used, and the owner confirms it at approval.

**Statistics.** Paired cluster bootstrap over repositories, 2000 resamples, seed `20261115`. Every contrast also
reports its per-repository differences.

**Secondaries (CIs, no pass claim).**

- S1: `stashed_t − full_t` on IV. It is expected near 0 and checks the harness.
- S2: the same contrast on A.
- S3: the U and UA contrasts.
- S4: R1–R6.
- S5: tokens and cumulative usage.
- S6: a second answerer from another model family, only by amendment.

**Power (INFERIDO).**

LongHealth v1's assumptions: a per-question SD of paired differences of 0.35 and a design effect of about 2.

- 100 sessions give 300 to 500 SD questions (3 to 5 each). The CI half-width on SD is then about 0.056 to 0.043.
- With a true difference of 0 and the −0.05 margin, power is about 42% at 300 questions and 62% at 500. About 770
  SD questions give 80%.
- **Size rule (before any D answer):** if D holds fewer than 770 SD questions, the walk under Sampling continues
  down the same list until it does, D reaches 180 sessions, or the list runs out. The final count and its computed
  power go into the location receipt. If D stops short of 770, H1 is reported with that power.
- The pilot counts the repositories and the SD targets per session.

## Leakage controls

| leak | control |
|---|---|
| Generator tuned to make `stashed` win | Rules fixed here before the pilot; the pilot changes them only by dated amendment, before the freeze. |
| Gold picked by elimination on what is visible | All distractors are absent from `C`; a stashed gold is as invisible in `C'` as they are. |
| Answer visible somewhere else | Unique lines exclude any line repeated across results or present in a text or call input. |
| Gold guessable from the call input, or memorised (SWE-smith is public since 2025) | `none` arm and V3; every contrast is paired. |
| Gold read off the pointer (line and byte counts) or the visible context | Targets have at least 1 KB and 5 lines; options follow the gold's length and content rules; `stashed_0` arm and V6. |
| U told apart by its wording or position | U uses the answerable template; one shuffled order per session. |
| Compaction sees the questions | One fixed goal for every session. |
| Cross-session recall | One stash directory per session. |
| Refusals hiding losses | Scored wrong; only infrastructure failures drop a session (V2). |
| Tuning on D | Pilot only on the pilot pool's repositories. |

## Data use

MIT allows redistribution, but the generated questions, options and answers stay under the private root
`~/.lcc/bench/agent-trajectories-v1/`. That keeps them out of training sets, so later reruns stay clean. The
generator is deterministic from the pinned revision and the seed, so anyone can rebuild them.

The repository gets:

- the harness;
- receipts with counts and hashes;
- `results.json` with aggregates;
- per-item 0/1 scores keyed by `(traj_id, question_no, arm)`.

No data from this study trains or tunes any lcc ranker or judge.

## Budget (owner approval required before the pilot)

- **Part A:** local CPU only, $0, no model call. One process at a time. The split is 1,077 MB of parquet and 2,777 MB
  in memory (dataset viewer size endpoint, 2026-11-15), so the harness streams it row by row. The stash directories
  are deleted after their checks.
- **Part B:** subscription route, $0 cash, hard cap **800 CLI calls**.
  - Pilot: 10 sessions × 4 calls (`full_t`, `stashed_t`, `stashed_0`, `none`) = 40.
  - D: 100 to 180 sessions × 4 calls = 400 to 720.
  - Infrastructure retries count against the cap.
- Driver rules from LongHealth v1:
  - each call is logged before it starts;
  - one driver runs at a time, behind a lock;
  - a usage limit pauses the run, which resumes from cache after the reset;
  - no plan reset credit is spent.

## Run order

1. This file committed as draft.
2. The owner approves the data source, the route and cap, and H1's margin (dated line here).
3. Build the harness and its tests:
   - the converter;
   - the Part A checker, which imports no lcc code;
   - the question generator;
   - the answer harness.

   Then run Part A and question generation on the pilot pool, and the pilot answers.
4. Freeze amendment. It records:
   - the LCC pin;
   - the harness sha256;
   - Q-T and Q-N;
   - the data file hashes;
   - the repository rule;
   - the green test log.
5. Part A on every convertible row. Commit its receipts.
6. Build D and commit the location receipt before any D answer.
7. Run the arms.
8. Score: `RESULTS.md`, `results.json`, and `gateClaim` on the headline numbers. Publish whatever the verdicts are,
   including a run voided by a gate.

## Out of scope (later studies or amendments)

- End-to-end SWE-bench Verified: resolve rate with and without compaction mid-task.
- A synthetic stress test generated fresh on each run (RULER-style) for the worst case of the `auto` ranker.
- LongMemEval: multi-session chat memory with unanswerable questions.
- A second answerer (S6 above).

## Approval

- 2026-11-29: the owner approved, as written above, the data source (`SWE-bench/SWE-smith-trajectories` at
  `08e109b4a59eaeebf80e4675cd125d42e7ac99a4`, split `tool`, 8 parquet files, 1,077,271,863 bytes), the route
  (Claude Sonnet 5.5, medium effort, subscription `claude -p`), the cap (800 CLI calls, retries included) and H1's
  margin (−0.05). Part B starts only after Part A's measured results are reported to the owner.

## Amendments

### Amendment 1 (2026-11-29, before Part A and before any pilot answer)

The data was downloaded and surveyed in full; no compaction verdict had been read when this was written. Only
row counts and message shapes informed it.

1. **Shape.** Of 24,100 rows, 9,116 carry native tool calls (assistant `tool_calls` and `tool` messages). The
   other 14,984 are text-only: SWE-agent ran without function calling there, and each observation is a `user`
   message whose text starts `OBSERVATION:`. Models: `claude-3-7-sonnet-20250219` 17,715 rows (5,874 with tool
   calls), `claude-3-5-sonnet-20241022` 5,751 (2,714), `gpt-4o-2024-08-06` 634 (528). The tool-call rows span
   128 repositories and three tools (`str_replace_editor`, `bash`, `submit`); every tool message carries exactly
   one id, every block is text, and every `arguments` parses to an object.
   - No conversion rule makes a text-only row unconvertible, so they convert, with no tool call. lcc compacts
     tool results only, so A1–A4 hold on them trivially and A5 is 0. Their observations are **not** parsed into
     tool results: that would be a new rule written after seeing the data.
   - Part A therefore reports every check on two strata: all convertible rows, and rows with at least one tool
     call. **The second is the headline.** Each mode also reports the sessions where it changed at least one
     result, so a pass on unchanged sessions is not read as evidence.
   - Part B is unaffected: a text-only row has no target, so it is never eligible.
2. **Conversion details** the draft left open. A SWE-agent message keeps its text under `content`. A `content`
   that is a string is one text block (3,248 tool messages). `cache_control` is dropped with `thought`, `action`,
   `agent` and `message_type`. A role other than the four above is unconvertible (`unknown_role`; none occur).
3. **A5's measure.** The tokens of a transcript are the sum, over every message text, call input (canonical
   JSON) and result text, of each one tokenized alone with lcc's `count_tokens(…, "gpt-4.1")` (the request's
   default model). The harness refuses to report A5 if a count is not exact.
4. **Changed results.** The results of `C` not kept verbatim in `C'`, counted as a multiset of (id, text),
   because ids may repeat.
5. **Pin.** LCC `origin/main` `ff1e7d5` (2026-11-29), in the detached worktree `~/.lcc/bench/lcc-ff1e7d5`
   with a clean tree. The draft named `a80eae3`. Since then `transcript*.py` and the token counter have not
   changed, but `specialist.py` (the `auto` ranker) now calls an optional Rust accelerator when a built library
   is present. Every pass sets `LCC_DISABLE_RUST=1`, so `auto` runs the pure-Python path on every machine. The
   passes also set `LCC_LEDGER=`, `LCC_REQUEST_LOG=` and `HF_HUB_OFFLINE=1`.
6. **A3 in practice.** There are two whole passes, run one after the other, with `PYTHONHASHSEED` 1 and 2, each
   from its own empty working directory and with a fresh stash root. Pass 2 only compacts and hashes. The
   summary refuses to compare passes that share a seed, a working directory or a pin.
7. **Receipt.** The committed receipt (`receipt-part-a.jsonl.gz`) keeps per session and mode the sha256 of
   `C'`, the blob count and the sha256 of the sorted list of blob hashes. The full lists stay under the private
   root, where Part B compares against them.
8. **Run order.** The owner asked for the full Part A before any Part B call. Part A gets its own freeze, below,
   committed before the full run: the pin, the sha256 of the Part A files (`trajectories.py`, `part_a.py`,
   `export_rows.py`), the data hashes, the repository rule and the green test log. Part B's freeze (Run order
   step 4) follows its pilot and covers the Part B files. Part A's files do not change after their freeze.

### Part A freeze (2026-11-29, before the full Part A run)

- LCC pin: `ff1e7d5af87a7e5d09c7a6e2ab140b217876c48e`, detached worktree, 0 changed files; Python 3.14.3.
- Data: the 8 parquet files at `08e109b…`, sha256 pinned in `export_rows.py` and equal to the Hub's LFS sha256.
- Repository rule: `^(.+)\.[0-9a-f]{8}\.[^.]+$` on `instance_id` (`trajectories.REPO_RE`, unit-tested).
- sha256 of the Part A files:
  - `trajectories.py` `da7bba0afdd6c97b755350b1ae6959b46178c49df9dd8106b6bd52393b6af733`
  - `part_a.py` `d35139a9d4899c6976de40a05f9a732a2f64a37aeba1b8daa59264e34e4fd293`
  - `export_rows.py` `29d38c75e8d2fddc12fdc5c7bda4f2d30af2469d4fe9df6ee63ae9f74ecb362a`
  - `tests/test_agent_trajectories_v1.py` `9b3b113e03f22a6dfb5a3064f3ca837667312be2c33074966585df77030fc4d1`
- Green test log: `freeze-part-a-tests.log` (36 passed). The harness had an independent code review (Codex)
  before this freeze; four of its five findings were fixed, and the fifth asked for a check the protocol does not
  make (`auto` may change a kept result's text).

### Amendment 2 (2026-11-29, after the pilot draw and before any pilot answer)

Written after the Part B harness was built and the pilot questions were generated and read by the operator, before
any answer call except the V4 toolcheck. No pilot answer existed. It pins what the draft left open and closes three
cues the operator found by reading the generated pilot questions.

1. **"Occurs" means occurs as a substring.** A unique line occurs once, as a substring, across all tool-result
   texts of `C`, and not as a substring of any message text, any call input (rendered as below) or any string value
   inside a call input. A distractor or U option must not occur as a substring anywhere in those texts of `C`. The
   check is substring, not line equality, because a line can sit inside a longer line of another output (an editor
   view of a file whose content `cat` printed earlier), and line equality would leave a stashed gold visible.
2. **Line normalization (cue found in the pilot).** Every candidate line (gold, distractor, U option) is the raw
   line stripped, with one leading line number followed by spaces or a tab removed (`^[0-9]+[ \t]+`), then stripped
   again. Editor views print `   253\t<code>`: kept, the number let an answerer rule options in or out against the
   question's `view_range`. All rules (length, letter, uniqueness, absence) apply to the normalized line, and an
   option is a substring of the output line it came from.
3. **Lines that name the call (cue found in the pilot).** A gold, distractor or U option must not contain any
   single-line string value of 8 or more characters (stripped) from the named call's input, such as its path or
   command. An editor header that repeats the viewed path would otherwise be the gold read off the question.
4. **Editor template lines (cue found in the pilot)** are never candidates: `... eliding lines a-b ...` (a line range
   to compare with `view_range`) and lines containing ``Here's the result of running `cat -n` `` (a path).
5. **Sizes.** A target has at least 1,024 bytes of UTF-8 and at least 5 lines as `str.splitlines` counts them (the
   counts the stash pointer prints). **SD** means its text in `C'` fully matches the stash pointer form; **IV** means
   byte-identical; a result replaced by a lossless pointer is neither.
6. **Eligibility computation.** `stashed` is recomputed at the pin, with Part A's settings, on the 2,767 tool-call
   rows with at least 3 Part A blobs (a row with fewer cannot have 3 SD targets). Every recomputed `C'` has the same
   `payload_sha` and the same blob list as Part A pass 1 (2,767 of 2,767). Result: **1,170 eligible sessions in 92
   repositories, 73 of them with at least 2** (`draw-part-b.json`, `eligibility-receipt.jsonl.gz`).
7. **Rendering.** One block per non-empty message text, per call (input as `json.dumps(input, ensure_ascii=False)`)
   and per result (labelled with its call's tool), in LongHealth v1's `render` form; the message number is the index
   in `C`.
8. **Question wording.** It names the **call's** message number; the input is the first 200 characters of the
   rendered input, followed by `…` when cut. Block: `Questions:`, then per question
   `Q<n>. In the output of the <tool> call at m<NNNN> (input: <…>), which of these lines appears?` and the options as
   `A: <line>` to `E: <line>`, plus `F: This session does not let me tell.` in the session arms.
9. **Seeds.** `random.Random(f"{traj_id}:targets")` draws, in this order: the SD targets (a sample of the sorted
   list), the IV targets, then for each target in message order (SD, then IV) its gold (from the sorted unique
   lines), its distractors and the option shuffle; then the two U message numbers (a sample without replacement),
   the shuffle of candidate source calls and each U option shuffle. A U anchor and its four companions come from
   `random.Random(f"{traj_id}:u:<m>:<k>")`; the other-repository fallback order from
   `random.Random(f"{traj_id}:fallback")`; the question order from `random.Random(f"{traj_id}:order")`.
10. **Distractor tiers.** Same repository and same tool; same repository, any tool; other repositories, same tool;
    other repositories, any tool. A tier is used only for what the earlier ones did not fill.
11. **U source call.** Calls of other trajectories of the same repository whose stripped rendered input equals no call
    input of `C`, in the shuffled order; the first whose output has an anchor and four companions under the rules.
12. **Draws.** The pilot's repositories are taken in the order sampled, two sessions each from the same generator.
    For D, the pilot repositories are removed **before** the sort and shuffle. The walk ran out at **155 sessions in
    87 repositories with 567 planned SD questions** (2 per repository caps it), short of 770: H1 is reported with that
    power (0.67 under the Power assumptions).
13. **Context.** The toolcheck envelope reports a 1,000,000-token context window for `claude-sonnet-5-5`; the
    largest eligible rendered `C` is about 170k tokens (gpt-4.1 count). No size cap applies.
14. **Recall shim.** LongHealth v1's `recall_shim.py`, unchanged, with `RECALL_MAX_CALLS=16` (LongHealth used 8: one
    answer may need five stashed targets plus line-range follow-ups) and the per-call cap of 20,000 tokens. The MCP
    server gets `LCC_LEDGER=`, `LCC_REQUEST_LOG=`, `LCC_DISABLE_RUST=1` and the offline flags.
15. **Arms.** `full_t` gets the session's stash, as written (LongHealth v1 gave it an empty one). `none` shows every
    question with options A–E; its U questions are not scored. System prompts: `You answer questions about a
    coding-agent session from the context you are given. You have one tool, recall.` (tool arms), the same ending
    `You have no tools.` (`stashed_0`), and `You answer multiple-choice questions.` (`none`).
16. **Run order.** Session-major, arms `full_t`, `stashed_t`, `stashed_0`, `none` per session, so a spent cap drops
    whole sessions. Before any arm call, an offline audit must report 0 problems: every SD gold absent from rendered
    `C'` and present once in `C`, every IV gold present in `C'`, every distractor and U option absent from `C`, no
    option naming the call input, no U input equal to a call input of `C`, five distinct options. D's location
    receipt is committed before the first D call; the harness refuses otherwise.
17. **Parsing.** One answer per line, `Q<n>: <letter>`, also accepting a bare number, `.` or `)` after it, and
    markdown bold or a parenthesis around the letter; the first line for a number wins.
18. **Stash check.** A selected session's recomputed `C'` must match Part A pass 1 in `payload_sha` and in its blob
    list, and pass A1; otherwise its `stashed_t` questions are scored wrong and the session is listed.
19. **Tests.** Part B's tests live in `tests/test_agent_trajectories_v1_part_b.py`, so the Part A freeze's test-file
    hash stays valid.
20. **Option lengths (Codex review, before any pilot answer).** Distractors and U companions have a length within a
    factor √2 of the gold's (or the anchor's), inside the draft's half-to-double, so every two options are within a
    factor 2 of each other and length never singles out the gold. The independent code review (Codex) of `part_b.py`
    ran here; its other four findings (toolcheck log reset on a cached rerun, an interrupted attempt not counted,
    `build` on an unfinished eligibility file, a result without a call) were fixed.
21. **Calls so far:** 1 (the V4 toolcheck, passed). Planned: pilot 40, D 620; 139 left for retries under the cap.

### Amendment 3 (2026-11-29, after the first pilot and before any D answer)

The first pilot (41 calls, `PILOT.md`) failed V3 (`none` 0.765 on SD, 0.660 on IV) and V6 (`stashed_0` 0.853 on SD).
Its distractors came from outputs of other calls, which do not fit the call the question names, so the gold could be
picked by matching an option to the named input. The owner chose same-input distractors. Those first-pilot answers
are kept, published in `PILOT.md`, and are not reused.

1. **Same input.** A call's input key is, for `str_replace_editor`, its command and path (relaxed: its path); for
   `bash`, its command, stripped, with a leading `cd /testbed && ` dropped (other directories stay in the key; no
   relaxed form); for any other tool, the tool and its whole input (no relaxed form). `view_range` is not part of the
   key.
2. **Distractors.** The four distractors of an SD or IV question come only from outputs of calls with the same input
   key in other trajectories of the same repository, exact key first, then the relaxed key. There is no other tier
   and no fallback. The rules of Amendment 2 (absent from C, no naming input value, length within √2) still hold.
3. **Supplied targets.** A target counts only if at least one of its unique lines has four such distractors; the
   gold is drawn among those lines. H1 and every SD / IV figure now cover supplied targets only, a narrower
   population than the draft's: outputs of calls that other trajectories of the repository also made.
4. **Eligibility.** A new `supply` phase recomputes `C'` for every Amendment 2 eligible session and counts supplied
   SD and IV targets. A session is eligible with at least 3 of each. `draw` refuses an unfinished supply file and
   checks that its SD counts match the eligibility file's.
5. **Draws.** The second pilot takes two eligible sessions from each of the first pilot's five repositories, named in
   the code, with `random.Random(20261115)`; those five stay out of D. D's draw rule is unchanged and sums capped
   supplied SD counts.
6. **Pilot run order.** The second pilot runs gates first: `none` (V3), then `stashed_0` (V6), then `full_t` and
   `stashed_t` only if both pass. If either fails, the run stops and goes back to the owner.
7. **Review.** A delta Codex review of this change ran before the second pilot. Its findings, all fixed: keep inner
   whitespace and other `cd` directories in the bash key, key other tools by their whole input, refuse `supply` on an
   unfinished eligibility file, check both SD and IV counts when merging supply, and refuse to run a session built
   before this amendment. The first pilot's sessions, stashes, answers and recall logs moved to a private archive, so
   no first-pilot question or answer can be reused.

### Amendment 4 (2026-11-29, after the second pilot's `none` arm and before any D answer)

The second pilot's `none` arm (8 calls) scored 0.517 on SD and 0.514 on IV, so V3 failed again. A rule with no model,
"pick the option that the most other trajectories of the repository printed", scored 0.569 on those items: the gold
is a line of C that other trajectories also printed, while a distractor, absent from C, tends to be rarer. The owner
chose to match that frequency.

1. **Spread.** A line's spread is the number of other trajectories of the repository whose tool outputs contain it
   (as a whole normalized line). Its class is the spread's bit length: 0, 1, 2–3, 4–7, and so on.
2. **Matched distractors.** On top of Amendment 3, every distractor has the gold's spread class. A gold printed by no
   other trajectory (class 0) cannot be matched, since every same-input distractor comes from another trajectory, so
   such lines are never golds.
3. **Why classes, not exact counts.** An offline check on 38 sessions eligible under Amendment 3 kept 5 with exact
   counts and 11 with classes. Classes leave some cue inside a class; the `none` arm measures what remains.
4. **Supply and draws.** The supply phase, eligibility rule, D rule and pilot rule of Amendment 3 apply unchanged to
   the matched targets. The second pilot's sessions, answers and supply file moved to a private archive.
5. **Run order.** As in Amendment 3: `none` first; if V3 fails, the run stops and goes back to the owner.
6. **Review.** The owner approved a third Codex review for this delta; a fresh subagent also reviewed it. Fixed:
   the spread is computed without copying sets, filtered candidates are cached per spread class, and a test fixture
   now holds class-2 lines that must never be distractors. Not changed: Codex notes that inside a class the gold can
   still be the most widespread option (3 against 2); that is the residual cue of item 3, and the `none` arm
   measures it.

### Amendment 5 (2026-11-30, after the third pilot's `none` and `stashed_0` arms and before any D answer)

The third pilot's `stashed_0` arm (7 calls) scored 0.654 on SD, so V6 fails (limit 0.35); `none` scored 0.278 on SD
and IV together, so V3 passes. No gold line occurs verbatim in the rendered `C'`, and a word-overlap rule explains
none of the gap over `none` (PILOT.md). The answerer infers a stashed output from what the visible trajectory does
after the call. The owner chose to run D anyway, with H1 descriptive.

1. **Verdict.** V6 is a pilot failure that no further amendment addresses. H1 gets no PASS or FAIL: `RESULTS.md`
   reports the `stashed_t − full_t` contrast on SD with its CI and the declared margin beside it, labelled
   descriptive. The other gates (V1, V2, V3, V4, V5, and V6 measured again on D) are reported as measured; any that
   fails on D is named as well.
2. **D unchanged.** D is the draw already computed under Amendments 3 and 4: 63 sessions in 40 repositories, cap 2
   per repository, 244 SD questions planned, computed power 0.351, walk exhausted. All four arms run, session-major,
   in the declared order.
3. **No new tuning.** The generator, the texts and the scoring are those of the third pilot; the freeze below holds
   them.

### Part B freeze (2026-11-30, before any D answer)

- LCC pin: `ff1e7d5af87a7e5d09c7a6e2ab140b217876c48e`, detached worktree, 0 changed files; Python 3.14.3.
- Data and repository rule: as in the Part A freeze; `trajectories.py` is unchanged
  (`da7bba0afdd6c97b755350b1ae6959b46178c49df9dd8106b6bd52393b6af733`).
- sha256 of the Part B files (Q-T and Q-N are constants inside `part_b.py`):
  - `part_b.py` `f16c5936388a36eb45c8896ccc0d552b53da57ea17df27f00d45a281bb35cfa7`
  - `benchmarks/research/longhealth-v1/recall_shim.py` `110c8416760fcbd5c51afc7f2a27723898afef7f60d8799bfcb92c3601604443`
  - `tests/test_agent_trajectories_v1_part_b.py` `a881ac1388eb1516c1da9e5788b21fc4142e263235770da948bb20a9827badd3`
- Green test log: `freeze-part-b-tests.log` (Part A and Part B tests, 60 passed).
- Calls used before D: 63 of 800.

### Stop (2026-11-30, after 2 D answers)

The owner stopped the study before D ran: "Parar e relatar". The D run was halted after the first session's `full_t`
and `stashed_t` answers (2 calls, 65 of 800 in all); those answers are not scored. `RESULTS.md` reports Part A and
the three pilots, and H1 has no verdict.
