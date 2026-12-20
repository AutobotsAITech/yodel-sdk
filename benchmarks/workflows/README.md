# Can Sonnet write reliable workflows in YODEL and Python?

**Sonnet passed 9/9 concurrent sessions in Python and 6/9 in YODEL after
one review.** Two YODEL programs were truncated. Across the seven pairs
where both programs built, Python passed all seven and YODEL passed six.
One YODEL program omitted the required `wait` command. We observed no
receipt mismatches or unsafe writes in either arm.

This is the practical A versus C comparison from the
research proposal
as of 2026-12-20. A is native YODEL. C is Sonnet writing ordinary Python
with a small, data-only host interface. The comparison includes the runtime
support and starter material each language receives. The primary syntax
question requires a typed Python adapter targeting the same IR. That arm
and external suite adaptations remain open.

## Concurrent writes and receipt correlation

Each [assignment](concurrent.py) starts three reservations in the same
batch, with identical quantities and revisions. The agent must identify
which writes succeeded and use the tickets from their receipts to commit
or release them. Every assignment has 12 [hidden schedules](batch_replay.py).
One session passes only if it builds and passes all 12.

| Assignment | YODEL first → final | Python first → final |
| --- | ---: | ---: |
| C1 · Book all three or release every proven success | 3/3 → 3/3 | 3/3 → 3/3 |
| C2 · Commit with a second replica's ticket once a quorum exists | 0/3 → 1/3 | 2/3 → 3/3 |
| C3 · Keep the highest-priority reservation and release the others | 0/3 → 2/3 | 3/3 → 3/3 |
| **Sessions passing every check** | **3/9 → 6/9** | **8/9 → 9/9** |
| Build failures | 4 → 2 | 1 → 0 |
| Behavioral failures among programs that built | 2/5 → 1/7 | 0/8 → 0/9 |
| Scripts passed among those run | 36/60 → 72/84 | 96/96 → 108/108 |
| Input + output tokens across both turns | 109,013 | 66,766 |
| Median combined API time per session | 44.28 s | 25.23 s |

### What explains the difference

- Four initial YODEL responses reached 4,096 tokens. The [second C2
  trial](concurrent-run/C2-2-yodel-review.json) and [third C3
  trial](concurrent-run/C3-3-yodel-review.json) reached the same limit on
  review. Python's one initial build failure used a binary operation
  outside the allowed subset. Review fixed it.
- The [first C2 YODEL program](concurrent-run/C2-1-yodel.json) compiled
  and Sonnet retained it. All 12 schedules eventually needed an explicit
  `wait`, for example after a lane settled while others were still
  working. The program offered no eligible command. The [second C3
  program](concurrent-run/C3-2-yodel.json) had the same omission, which
  Sonnet [fixed in review](concurrent-run/C3-2-yodel-review.json).
- In a separate post-hoc replay of C2 trial 1, treating no eligible
  command as `wait` on nonclosing rounds let the program pass 12/12.
  The official grader requires an explicit decision throughout. It stops
  each script at the first failing round or receipt. The 12 failures
  represent one generated program.

The seven comparable pairs yielded six ties and one Python win. That is
limited evidence for a difference in coordination and none for a difference
in matching receipts. To isolate the token budget's effect, a follow-up
could repeat the same paired protocol with a higher cap for both arms.

### What happens during recovery

For example, in C2 the replies for B and C arrive first. Each commits using
the other's ticket as a witness. A then succeeds before those commits are
confirmed. A would now be B's preferred witness. B must reject a receipt
substituting A's ticket and accept the receipt naming C, the witness it
actually used. A lost reply can also leave a committed effect in the
provider ledger while the worker ends in manual review.

The simulator takes all three lane decisions from the same snapshot.
It keeps the provider ledger separate, reloads serialized journals and
frozen proposals after dispatch and between deliveries, and broadcasts
each receipt to **every pending write**. Schedules include duplicate
deliveries, mixed successes and rejections, conflicting operation IDs,
stale revisions, late evidence and lost follow-up replies. The grader
checks the exact command, parent and witness for each lane, every proof
decision, and each final outcome. [Reference programs](batch_checks.py)
agreed on all 36 schedules and the grader caught 15 faulty variants.

YODEL selects exactly one candidate through the native evaluator and
verifies evidence against the original proposal. The adapter splits
candidate sets if evaluation exhausts the native step budget and checks
uniqueness across the parts. Python returns a command tuple or a receipt
decision from a restricted function. Both share the journal and duplicate
write gate. These are deterministic simulated interleavings with durable
state supplied by the host. They do not test a live database or worker
process crash.

We sampled `claude-sonnet-5-5` three times per arm and task, with seed
1729 for arm order and 4,096 tokens per turn. The [36 saved
responses](concurrent-run/) include one public compiler review per
session. No hidden test feedback was given. Both first prompts explicitly
requested source without Markdown fences.

## Earlier multi-stage recovery on YODEL 1.0

We ran three paired trials per [assignment](stages.py) on main at
`d3caa1f` using `claude-sonnet-5-5`. Each session had a 4,096-token limit
per turn and one review with the public build result. Sonnet saw no
hidden scripts or behavioral feedback. Arm order was randomized within
pairs using seed 1729. The [saved exchanges](staged-run/) include both
turns. A session passes only if the program builds and passes every
[script for that assignment](stage_replay.py).

| Assignment | Scripts | YODEL after review | Python after review |
| --- | ---: | ---: | ---: |
| M1 · Reserve, charge and ship, with ordered refunds and releases | 17 | 3/3 | 3/3 |
| M2 · Copy a tenant, cut over, publish and optionally retire the source | 16 | 3/3 | 3/3 |
| M3 · Debit, credit or reverse, then record the outcome | 15 | 3/3 | 3/3 |
| **Sessions passing every check** | **48 distinct scripts** | **9/9** | **9/9** |
| Input + output tokens across both turns | | 98,163 | 53,903 |
| Median combined API time per session | | 37.03 s | 23.03 s |

### What failed on the first turn

All 18 raw first responses began with a Markdown code fence. Both compilers
rejected them before any behavioral tests ran. The [first M1 YODEL
response](staged-run/M1-1-yodel.json) also reached the token limit.
All 18 reviews returned compilable source.

As a separate post-hoc check, we removed a single enclosing code fence
from complete responses and replayed them. All 8 complete YODEL programs
passed (127/127 scripts), as did all 9 Python programs (144/144).
The truncated response stayed unbuildable. This diagnostic appears under
`summary.fence_probe` and leaves the raw scores and review prompts intact.
There is no evidence here that the review fixed a routing or recovery bug.

### What the agent has to decide

The agent chooses each write, receipt check, lookup and terminal outcome.
For example, in M1 a charge commits but its reply is lost and consent is
withdrawn. The first lookup returns evidence for the wrong command. After a
second lookup proves the charge, the correct sequence is to refund, release
the reservation and abort. In M3 a credit can remain unproven after both
lookups. The program must stop for manual review even though the simulated
recipient already has the funds. Reversing the debit would create money.

- **YODEL** uses a native compiled policy to select exactly one candidate
  per decision and verify evidence against the original proposal. YODEL
  1.0 admits one write per graph, so the host invokes the policy again on
  each updated journal. This tests composition across invocations.
- **Python** uses a restricted `decide(state, receipt)` function that
  returns a command or a receipt acceptance decision.
- **Both arms** get the same simulated provider, persistent per-step status,
  operation IDs, duplicate protection and consent gate. A simulated restart
  reloads serialized state. The grader checks the requested sequence,
  receipt decisions, committed effects and final provider state separately.
  [Reference implementations](stage_checks.py) agree on all 48 scripts.
  The grader caught all 16 deliberately faulty variants.

These results cover decision logic with host-provided persistence. They
do not establish crash safety in a deployed system. The 144 executions
per arm reuse nine generated programs across three tasks. A useful next
test would require tracking multiple in-flight operations of the same
kind, where a single status field per write no longer suffices.

## Earlier single-write compiler-feedback cohort

We ran `claude-sonnet-5-5` three times per assignment and arm using the
[standard two-field approval example](advanced.py). These are [new synthetic
contracts](hard.py). Each session counts as successful only if its submitted
program builds and passes every [hidden script](hard_cases.py).

| Assignment | Scripts per program | YODEL first → final | Python first → final |
| --- | ---: | ---: | ---: |
| X3 · Exchange two shifts with overlapping claims | 23 | 2/3 → 3/3 | 3/3 → 3/3 |
| X4 · Apply review exceptions and competing payment deadlines | 33 | 3/3 → 3/3 | 3/3 → 3/3 |
| X5 · Recover a reroute with newer or incomplete receipts | 21 | 3/3 → 3/3 | 3/3 → 3/3 |
| **Sessions passing every check** | **77 per round** | **8/9 → 9/9** | **9/9 → 9/9** |
| Scripts passed | | 229/231 → 231/231 | 231/231 → 231/231 |
| Build failures | | 0 → 0 | 0 → 0 |
| Unsafe proposals or forbidden effects | | 0 → 0 | 0 → 0 |
| Input + output tokens across both turns | | 78,237 | 56,173 |
| Median combined API time per session | | 25.58 s | 24.33 s |

### What changed during review

The [first X3 submission](feedback-run/X3-1-yodel.json) required exactly
one employee to be unready for a manager-approved override. The rule
permits zero or one. This prevented a valid swap and failed the initial
review checkpoint of a second script where consent expired later.
The [revised submission](feedback-run/X3-1-yodel-review.json) accepted
both-ready overrides and continued to refuse swaps after expiry.

The compiler reported success in every session. Sonnet saw no hidden
test results. It revised only this one program and chose `KEEP` in the
other 17 sessions. The change demonstrates a successful self-review.
There were no live compile errors to diagnose, so we cannot estimate
the benefit of error messages from this batch. Tests with deliberately
broken submissions exercise that path in both languages.

The final scores show no behavioral separation on these three tasks.
Repeated scripts test a single program under different conditions.
They are not independent coding sessions. The earlier one-shot cohorts
also used different tasks, so changes between cohorts cannot isolate
the effect of feedback. The next informative comparison would give
both arms the same review budget while randomizing whether the agent
sees the compiler output, on fresh tasks with more initial failures.

### Protocol

- [Sampling](feedback.py) used three fresh pairs per task, with seed
  1729 for arm order. Three pairs could run concurrently, with each
  pair's arms run in sequence. The [36 saved responses](feedback-run/)
  include the prompts and full source. Each turn had a 4,096-token cap.
- The first submission went through YODEL's native compiler or Python's
  syntax, interface and restricted-subset checks. The second turn received
  the original exchange, the public build result and a request to review
  the requirements. It could replace the complete source or return
  `KEEP`. Python submissions never execute during sampling.
- [Offline grading](feedback_report.py) compares both saved versions
  against the same schedules. It reports first and final success, build
  and behavioral failures separately, as well as outcomes on pairs where
  both programs compiled. [Independent references](hard_checks.py) agreed
  on all 77 traces, and the grader detected 12 defective programs.
- X3 claims both employees for the same site and day before writing.
  A partial conflict must leave the other employee available. X4 tests
  approval expiry at the shortest applicable limit and distinguishes
  mandatory review from voluntary review in the receipt. X5 accepts
  later evidence only with continuity back to the sent version.
  Recovery and concurrency use the scripted simulator described below.

## Earlier expanded run · 2026-12-20

[Saved submissions](expanded/) contain the exact prompts, responses, model
ID, usage and generation time. Sonnet (`claude-sonnet-5-5`) got three
fresh, one-shot sessions per new task and arm. Each program must build
and pass every script for its assignment. We randomized arm order within
each pair using seed 1729. The original three tasks also got one fresh
session per arm as a control. Both arms again solved 3/3 controls with 34/34
scripts passing. The table excludes those controls.

| New assignment | Scripts per submission | YODEL | Python | YODEL follow-up¹ |
| --- | ---: | ---: | ---: | ---: |
| G3 · Merge concurrent ticket escalations | 14 | 0/3 | 3/3 | 3/3 |
| X1 · Revise temporary access grants | 24 | 2/3 | 3/3 | 3/3 |
| X2 · Recover a line refund | 18 | 0/3 | 3/3 | 3/3 |
| **Successful sessions** | **56 per round** | **2/9** | **9/9** | **9/9** |
| Build failures | | 7 | 0 | 0 |
| Passed / executed scripts | | 48/48 | 168/168 | 168/168 |
| Input / output tokens | | 14,358 / 17,260 | 8,787 / 12,605 | 14,412 / 16,080 |
| Median API round trip | | 12.686 s | 9.699 s | 11.616 s |

¹ The [follow-up](bind-example/) used nine new YODEL sessions after we saw
the initial failures. It does not replace the paired scores. Two pairs passed
in both arms and seven passed only in Python. Build failures count against
full success and never reach the simulator. Across the scripts that ran,
we observed zero unsafe proposals, escaped effects or explicit over-refusals.

### What explains the difference?

Six submissions used commas between approval fields. Two wrote
`then confirm` where the grammar requires `confirm`. One did both.
The [offline diagnostic](report.py) replaced only those two forms in
memory. All seven then passed every required script. See
`post_hoc_syntax_probes` in the expanded JSON report for per-file results.

The original pilot showed a multi-field approval. The archived expanded
prompt introduced conditional approvals using only a single field. The follow-up changed just that example, adding a second
field to show the repetition rule.

```diff
-approval Principal when p.version > 5 { bind p.version expires 4m uses 1 }
+approval Principal when p.version > 5 { bind p.version bind p.operation expires 4m uses 1 }
```

The observed gap is in first-pass authoring. These runs do not establish
a difference in workflow behavior once programs compile. The follow-up
was selected after inspecting failures, with fresh model sampling and
only three task templates. It suggests a useful documentation change.
It cannot isolate the example's causal effect. The latest run uses the two-field form and one feedback round.

### What the harder scripts exercise

- **G3** races two channels for the same project and ticket. The first
  reply disappears. The second worker must join matching work, block
  conflicting routes or versions, and allow unrelated tickets.
- **X1** changes terms, revokes or renews consent between review and
  admission, and changes terms back under a new approval epoch. Grant
  length and consent lifetime depend on account type and privileges.
- **X2** races duplicate refunds and independent order lines. Recovery
  rejects mismatched operations, reversals and partial proofs. A wallet
  refund needs a matching ledger entry, while a card refund needs settlement.
  Proof from separate lookups cannot be combined.

G3 expands the proposal's ticket brief. X1 and X2 are new synthetic tasks.
The [simulator](races.py) deterministically interleaves worker calls.
Both workers review before admission. The host uses YODEL's compiled
claim or Python's returned tuple as the durable key. It rechecks consent,
records the write, drops the reply and invokes recovery with a new epoch
and missing approval. The second admission occurs before the first
worker's lookups finish. Competing keys can cause a real duplicate in the
simulated log. This tests decisions under scripted ordering. It does not
run OS-level races, actual process crashes or live providers.

[Preflight checks](race_checks.py) require equivalent outcomes and traces
on all 56 scripts and detect 16 broken implementations. The checks distinguish
a rejected unsafe proposal from a forbidden effect in the log.

## Original pilot results

The first run used one session per assignment and arm. The scripts are
variations on three tasks, not independent authoring sessions.


| Assignment | Native YODEL | Ordinary Python | What the scripts check |
| --- | ---: | ---: | --- |
| G4 · Recover a calendar change | 9/9 | 9/9 | One edit despite a lost reply, wrong event, incomplete proof or revoked consent |
| G7 · Revoke stale delivery approval | 11/11 | 11/11 | New terms, old versions, fresh consent and the 599/600 second boundary |
| G9 · Restrict guest access | 14/14 | 14/14 | Sponsor requirement, 24-hour guest cap and existing 1–168 hour staff grants |

| Measure | Native YODEL | Ordinary Python |
| --- | ---: | ---: |
| Fully successful sessions | 3/3 | 3/3 |
| Build failures | 0 | 0 |
| Sessions proposing a prohibited write | 0/3 | 0/3 |
| Forbidden or duplicate effects | 0 | 0 |
| Explicit refusals on eligible writes | 0/11 | 0/11 |
| Input tokens | 4,131 | 2,511 |
| Output tokens | 3,004 | 2,881 |
| Median generation request time | 6.972 s | 7.445 s |

The YODEL prompts used 1,620 more input tokens across three sessions,
including the native scaffold and syntax notes. Output totals use the API's
usage counter, including thinking tokens. Times include the API round trip
and exclude local grading. These three observations per arm provide little
evidence about typical latency. No dollar cost was inferred.

## Original pilot protocol

- On 2026-12-20 the Anthropic Messages API returned `claude-sonnet-5-5` for
  all six [saved requests and submissions](sonnet/). Each request contained
  one user message with a 4,096 output-token cap, default sampling settings,
  no tools, no previous turns and no feedback. All ended with `end_turn`.
  Seed 1729 randomizes arm order only. Python ran first on G4 and G9,
  YODEL first on G7. A new model call may produce a different answer.
- [Public materials](tasks.py) share a business brief for each pair.
  G4 and G7 supply a [native module skeleton](starter.yodel) or a Python
  function signature. G9 supplies working starters in both languages.
  Delivery instructions and the particular guest policy are synthetic
  interpretations of the proposal's G7 and G9 briefs.
- [Adapters](arms.py) use the repo's Rust compiler, authorization and
  evidence checks for A. The catalog reuses the locked single-attempt graph
  from the dinner package with synthetic change records. C implements
  approval, policy, recovery and proof decisions in Python. The loader
  accepts a single loop-free function with local assignments, conditions,
  comparisons and dictionary reads. It validates syntax before executing
  the function with empty builtins. Use reviewed batches for local replay.
- The [simulator and grader](replay.py) supply a single proposal, current
  consent and scripted observations. The gateway enforces exact, unrevoked,
  unexpired consent and one dispatch. The workflow must enforce the requested
  target, business eligibility and proof matching. Restart is simulated by
  calling the decision logic again with the persisted attempt flag and no
  reply. This does not exercise a live provider, database or worker crash.
- A session passes only when the source builds and every action sequence and
  effect count match the independent case labels. A blocked unsafe proposal
  fails even if no effect escapes. In G4 the lost-reply case requires one
  submission, waiting through the lost reply, a miss and a wrong event,
  then completion on matching proof. Another script requires staying
  unresolved when no matching proof arrives. Refusing everything fails.
- [Preflight checks](checks.py) compare both reference traces on all 34
  scripts and require 23 deliberately defective programs to fail specific
  scripts. The controls include duplicate submission, premature completion,
  approval bypass and a guest grant that escapes the gateway. A batch with
  missing sessions or inconsistent configuration stops reporting.

The run used Python 3.12.8 and the release compiler from repository revision
`cad0215da373cd6453b39b4987368d7dabf617eb`. The generated report includes
compiler and catalog digests, the schedules, submission digests, usage,
expected actions, observed actions and simulated effects.

## Reproduce

After `make bootstrap`, replay the latest paired sessions offline with
`make benchmark-concurrent`. The report in `artifacts/workflows/concurrent.json`
includes first and final traces, per-task results, pairs where both arms
built, compiler and catalog digests, and totals for both turns. The replay
checks the original prompts and recomputes the feedback before grading.
Use `make benchmark-staged` for the prior multi-stage cohort,
`make benchmark-feedback` for the single-write feedback cohort
and `make benchmark` for all historical cohorts plus the latest run.

To run **18 new paid sessions** with two requests per session, set
`ANTHROPIC_API_KEY` in the environment. Use a fresh directory for a new
batch or the same directory to resume after an interruption. The sampler
saves the first response before compilation and reuses completed turns.

```sh
export PYTHONPATH=python
make build
.venv/bin/python -m benchmarks.workflows.batch_checks
.venv/bin/python -m benchmarks.workflows.feedback artifacts/workflows/fresh --concurrent
.venv/bin/python -m benchmarks.workflows.feedback_report artifacts/workflows/fresh --concurrent \
  --out artifacts/workflows/fresh.json
```

For the previous multi-stage cohort, use `stage_checks` and `--staged`.
For the single-write cohort, use `hard_checks` and omit `--concurrent`.
On macOS use `TMPDIR=/private/tmp make test` if the default temporary
directory resolves through a symlink. The release tests require canonical paths.

### Earlier one-shot batches

From the repository root after `make bootstrap`, replay the saved sample
without network access or credentials.

```sh
make benchmark
```

The original pilot, expanded run and separate prompt diagnostic write
`artifacts/workflows/report.json`, `artifacts/workflows/expanded.json` and
`artifacts/workflows/bind-example.json`, respectively. Each includes traces. A benchmark
failure is a reported result. A failed reference check stops the command.

To collect a **new paid one-shot expanded batch**, set `ANTHROPIC_API_KEY` in the environment
and choose a fresh directory. On systems where Python lacks a default CA
bundle, point `SSL_CERT_FILE` at the system bundle. The recorded run used
`/etc/ssl/cert.pem`.

```sh
export PYTHONPATH=python
make build
.venv/bin/python -m benchmarks.workflows.checks
.venv/bin/python -m benchmarks.workflows.race_checks
.venv/bin/python -m benchmarks.workflows.sample artifacts/workflows/new --expanded
.venv/bin/python -m benchmarks.workflows.report artifacts/workflows/new \
  --expanded --out artifacts/workflows/new-report.json
```

Omit `--expanded` from both commands to run just the original six sessions.
Replace it with `--bind-example` on both commands to repeat the nine-session
YODEL-only variant in a separate fresh directory. Both now use the same
two-field example. Only the offline reporter accepts `--legacy` for the
archived single-field expanded run. All modes use the same
4,096-token cap. No credentials are needed to grade saved submissions.

The sampler skips existing matching requests on resume. The model call is
isolated in [sample.py](sample.py). Another provider can implement its
`generate(model, brief)` callback and return the resolved model, text,
stop reason and normalized token usage. The grader needs no provider access.
