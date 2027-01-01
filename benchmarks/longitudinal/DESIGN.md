# Longitudinal agent maintenance: experiment design

**Status, 2026-12-21: two paid trials have run, each with one chain per arm and
model.** The refund agent has a
[requirement ledger](refund.py), [V0 spec](refund_v0.md), [host](host.py) and
a [YODEL reference](yodel_arm) for V0 to V8. A separate agent wrote the
[Python reference](python_arm) from the spec and tickets alone. The two agree, as
described below. The [hidden tests](hidden.py) pass the automated part of the
[grader gate](gate.py). The [runner](runner.py) works end to end.
See [First trial](#first-trial) and [Second trial](#second-trial).

**Paused until the core DSL is updated.** Before resuming:

- Update the YODEL guide, engine and references for the new DSL. Then rerun the
  comparison, hidden tests and gate, and rebuild the container images.
- Clarify the V3 ticket: a bank trace alone is not enough for a wallet receipt. A
  hidden case tests this, but the ticket says wallets never get a trace.
- Calibrate on Haiku first, with about 10 chains per arm. Consider about 24 revisions
  before spending more on Sonnet.
- Do not pool either trial with later runs.

## Question

As business requirements change, does a YODEL policy preserve existing
behavior more reliably than a Python policy?

The hypothesis is that Python costs less at first, and that YODEL becomes more
competitive as rules accumulate and interact.

## What earlier results mean for this design

| Earlier result | Consequence here |
|---|---|
| In [RQ8](../REPORT.md), Sonnet 5.5 made eight sequential revisions in three chains per arm. Python had no wrong outcomes. Neither did YODEL once its fields were documented. | Eight revisions may produce too few regressions to compare. Calibrate before the full pilot. |
| RQ8's host computed facts for the policy. The field contract included `aheadProtected` from the start, although only revision 7 needs it. | Agents edit the code that computes facts. Fields appear only at the revision that needs them. |
| 40 of 79 policy mutants survived, partly because the host repeated the policy's checks. | The host must not enforce any rule that a revision can change. |
| Several YODEL sessions in the [workflow benchmark](../workflows/README.md) hit a 4,096-token cap. | Limit edit and test cycles. Keep the token ceiling generous. |
| YODEL has no arithmetic and allows one write per graph. | Partial settlements and reversals need host code. Count regressions there too. |

## Arms

| Arm | Policy | Host |
|---|---|---|
| **YODEL** | `.yodel` file, called from `decide(view)` | Shared journal, supervisor and simulated provider |
| **Python** | Typed Python module with the same `decide(view)` | Same |
| Idiomatic Python (main study only) | Free choice | Its own |

The YODEL arm also has a [fixed library](engine.py) that calls the evaluator. It
contains no refund rules and is read-only to the agent. The agent edits the
`.yodel` file and the Python file beside it, which includes the record fields.

Both references pass [hand-derived cases](../../tests/test_longitudinal_references.py)
at every revision, and each revision's cases reject the previous version's code.
[`compare.py`](compare.py) runs both on random cases. The first comparison found
five causes of disagreement: three unclear rules, now settled in the spec, fields
and tickets, and two mistakes in the YODEL reference, now fixed. The two were
written separately but by the same model family, so they can still share a
misreading.

The host is a deterministic simulator, not YODEL's PostgreSQL and Temporal host.
It carries out every well-formed command, including unsafe ones, and records it
for the grader. It serializes state after each command, so a policy cannot rely
on memory. It runs one worker per case and does not test races.

Sharing the host isolates the policy language. The first two arms cannot show
that YODEL beats Python as teams normally write it. That claim needs the third.

In both arms, the agent may edit the policy, the code that computes its facts
and the visible tests. The host and grader stay out of the agent's repository,
because they show what later revisions add. Visible tests call `decide(view)`
directly. Both arms start with equivalent visible tests, documentation of
similar scope and one worked example from another domain. Freeze all of these
before calibration.

## Revisions

Each later revision interacts with earlier ones.

| | Refund | Travel rebooking (draft) | Accounting reconciliation (draft) |
|---|---|---|---|
| V1 | Lower approval threshold | Change fare-difference cap | Change amount tolerance |
| V2 | Require bank trace | Consent expires and binds to itinerary | Require receipt match above a threshold |
| V3 | Wallet exception to V2 | Elite exception to V1, not V2 | Vendor exception to V1, not V2 |
| V4 | New receipt schema, old one still in flight | New inventory schema | New ledger schema |
| V5 | Partial settlements. V1 applies to the full refund | Split parties, consent per traveler | Split invoices, tolerance on the total |
| V6 | Reversals reopen the balance | Schedule change after booking voids consent | Credit memos reopen a match |
| V7 | Unknown amount during a partial settlement | Lost reply on one part of a split | Two workers claim overlapping matches |
| V8 | Migrate refunds in progress | Migrate pending holds | Migrate open cases |

Recovery from a lost reply is part of V0. YODEL supports it directly, so adding
it as a revision would favor YODEL.

## Requirement ledger

The ledger records when each requirement starts and ends. The agent sees the
ticket and field definitions for its revision. It never sees the ledger.

**A regression is a requirement in force at both V(k−1) and Vk, with a case that
the previous version passes and the new version fails.** Both versions run on the
Vk cases. This matters because an existing rule can gain cases that need the new
behavior. An agent that ignores a ticket has misses, never regressions. A new
requirement that fails is a *miss*. Count requirements, not test scripts, because one bug can fail many
scripts.

When a revision narrows a rule, split the rule by the cases it covers. For
example, V2 requires a trace for every method and V3 exempts wallets. The ledger
has separate card and wallet rules from the start, so a V3 edit that also
exempts cards counts as a regression.

```sh
PYTHONPATH=python .venv/bin/python -m benchmarks.longitudinal.refund
```

This checks the ledger and prints the number of requirements in force, added,
ended and carried forward at each revision.

## Protocol

For each revision in a chain:

1. Start a fresh session in an isolated container with no network. The runner calls
   the model API from outside and passes each tool call in.
2. Provide the current repository, frozen docs, one ticket and the arm's tools:
   `yodel check`, `test` and `diff`, or pytest and a type checker.
   Do not provide earlier tickets, a full spec or any hint of later changes.
   The code and its tests are the only record of past decisions.
3. Allow the same number of turns in both arms: 40 model replies per session, and
   250,000 output tokens. A turn can edit and test several times.
4. Grade the result with hidden tests. Reveal nothing to the agent.
5. Carry the result forward, bugs included. If it does not build, carry forward
   the last version that did and grade that version against Vk.
6. On a separate copy, start a new session that reveals the failures, and measure
   the cost of reaching correctness. It sees its remaining failures up to three
   times. Discard the copy.

Randomize arm order. Save every prompt, response, diff, tool result and token
count.

### Two additional measurements

- **Resets.** Apply each revision to a verified V(k−1). A chain that does worse
  than its resets shows damage that builds up. Without resets, a rising curve
  could just mean that later revisions are harder.
- **V0 build.** Have agents build V0 from its spec and record the cost. Chains
  still start from the verified V0. This cost is the starting point of the
  cumulative cost plot.

## Runner

```sh
export PYTHONPATH=python
.venv/bin/python -m benchmarks.longitudinal.runner DIRECTORY --client replay
.venv/bin/python -m benchmarks.longitudinal.report DIRECTORY
```

`replay` applies the reference versions through the same tools and containers. It
costs nothing, and its token counts are made up. `live` calls the paid API. It
refuses to start without `--budget`, and stops before any call that could exceed it.

| File | Role |
|---|---|
| [`repo.py`](repo.py) | Builds what the agent sees at one revision |
| [`agent/`](agent) | Guides, visible tests, container image and the `yodel` command |
| [`sandbox.py`](sandbox.py) | Containers for sessions and for grading submitted code |
| [`session.py`](session.py) | Prompt, tools, limits and the multi-turn loop |
| [`meter.py`](meter.py) | Prices, budget and the log of calls |
| [`report.py`](report.py) | Cost and regression summary |

Submitted code never runs outside a container. The hidden cases never enter one: the
grader sends in one view at a time.

### What is measured

| Level | Saved in | Contents |
|---|---|---|
| API call | `calls.jsonl` | Tokens by price class, dollars, seconds, stop reason, errors |
| Tool call | `result.json` | Command, exit code, seconds |
| Session | `result.json`, `sessions.csv` | Totals, turns, wall time, grade, lines changed per file |
| Chain | `report.json` | Cumulative regressions and dollars, cost per correct revision |

- V0 builds, revisions, resets and corrections are counted separately.
- Prices come from the public price list on the date in `meter.py`. The usage that
  the API returned is kept, so costs can be recomputed. Haiku 5.5 charges five times
  more when a prompt is over 100,000 tokens, and the meter applies that per call.
- If a reply breaks off, the API may have billed output that never arrived. Such a
  call has a known cost and a higher `at_most`. The budget uses `at_most`.
- An interrupted session starts over. Its cost stays in the log and is reported as
  abandoned.
- The report fails if session costs do not add up to the call log.
- Docker's compute cost is not included, only its time.

Both models run at `medium` effort. The API can pass a refused request to another
model. The runner leaves that off, because it would mix models within a chain. A
refusal ends the session and is recorded.

A run cannot continue in the same directory after the prompts, tests, prices or
images change.

## First trial

One V0 build and one eight-revision chain per arm and model cost $4.19 in total.
Do not use its regression counts.

| Model | Arm | V0 build | Eight revisions | Corrections |
|---|---|---:|---:|---:|
| Sonnet 5.6 | Python | $0.10 | $0.83 | $0.48 |
| Sonnet 5.6 | YODEL | $0.25 | $1.36 | $0.77 |
| Haiku 5.5 | Python | $0.01 | $0.07 | $0.05 |
| Haiku 5.5 | YODEL | $0.04 | $0.12 | $0.12 |

- **The reply limit was too low.** Replies were limited to 32,000 tokens. Haiku with
  YODEL spent all of them thinking at V6 and changed nothing, which also spoils V7
  and V8. Three of its correction sessions ended the same way. The limit is now
  128,000.
- **All four regressions came from two hidden cases that the tickets did not
  settle.** Two other cases had the same problem. The expected behavior is unchanged,
  and the tickets now state it:

| Case | Added to the ticket |
|---|---|
| `lost-reply`: receipt for another account is no answer | V5: such a posting does not show that the operation arrived |
| `settled-stop`: reversal of a posting that never counted | V6: the reversal of a posting that does not count changes nothing |
| `replacement-wait`: closed, one posting not final | V6: an operation closes short only when every posting on it counts |
| `unknown-report`: a reversal of the unknown posting is not subtracted | V7: do not subtract it |

The V0 spec now also defines when a receipt matches an operation. Both Haiku builds had
missed that. The trial used the old tickets and spec, so do not pool it with later
runs.

## Second trial

The same setup with the clarified tickets and spec, and the higher reply limit. It
cost $2.93. No reply was cut off, and none of the four disputed cases failed.

| Model | Arm | V0 build | Eight revisions | Corrections | Correct | Regressions |
|---|---|---:|---:|---:|---:|---:|
| Sonnet 5.6 | Python | $0.09 | $0.78 | none | 8 of 8 | 0 |
| Sonnet 5.6 | YODEL | $0.25 | $1.26 | $0.10 (V0) | 8 of 8 | 0 |
| Haiku 5.5 | Python | $0.01 | $0.08 | $0.07 | 2 of 8 | 0 |
| Haiku 5.5 | YODEL | $0.05 | $0.17 | $0.07 | 2 of 8 | 1 |

- **Sonnet had nothing to compare.** It made every revision correctly in both arms.
- **Haiku mostly missed new rules.** In both arms its first error was at V3, and it
  carried that error to V8. Its one regression let a card receipt count with a
  wallet credit reference.
- With one regression in four chains, eight revisions may be too few. The
  calibration rule below covers this case.

## Hidden tests

There are 227 cases for 51 requirements, with at least three for each one at every
revision where it holds. A case starts close to the decision it checks, so one bug
affects few requirements. [`hidden.py`](hidden.py) grades a revision.

[`gate.py`](gate.py) makes small edits to both references, such as changing a
comparison or dropping a condition. It checks that the hidden tests catch every
edit that changes behavior on random cases. Earlier runs exposed a
few gaps, and each one got a case. A final run on a new seed caught all 1,692
such defects in the YODEL reference and all 944 in the Python one.

The gate has limits. It finds only small, single edits, and only effects that the
random cases can show. It cannot find a rule that the spec and both references
get wrong. An outside reviewer still has to read the tickets and cases.

## Metrics

| Role | Metric |
|---|---|
| **Primary** | Regressions per chain, summed over V1 to V8 |
| Secondary | Share of revisions with every active requirement passing |
| Secondary | Gap between chains and resets |
| Secondary | API cost per fully correct revision, including the V0 build |
| Secondary | Defect lifetime: revisions until the agent's tools flag it or it is fixed |
| Diagnostic | Misses, build failures, tokens, time, cost to correctness, defects in policy or host code, unsafe effects and wrongful refusals |

A requirement that breaks, is fixed and breaks again counts twice.

Human review time is out of scope. It needs a blinded study with seeded defects,
and has to account for reviewers being new to YODEL.

## Size

| Stage | Setup | Sessions |
|---|---|---:|
| 0. Calibration | Refund × 2 arms × 2 models × 3 chains × 8 revisions | 96 |
| 1. Pilot chains | 3 agents × 2 arms × 2 models × 5 chains × 8 revisions | 480 |
| 1. Pilot resets | 3 agents × 2 arms × 2 models × 3 repeats × V2 to V8 | 252 |

V0 builds and correction copies are extra. Use `claude-sonnet-5-6` and
`claude-haiku-5-5`. The smaller model is more likely to produce measurable
regressions. Set the Stage 1 budget from Stage 0's measured cost.

## Analysis

- The chain is the unit of analysis. Revisions within a chain are not
  independent.
- Compare arms with a permutation test stratified by agent and model. Report
  each agent and model separately as well.
- Plot cumulative regressions and cumulative cost against revision number, with
  every chain visible.
- Repeat the primary comparison without V8 (see Known risks).

With 15 chains per arm for each model, a drop from 2 regressions per chain to 1
would be detected about 60% of the time. This assumes Poisson counts and is
optimistic if chains vary more. Treat the pilot as an estimate of effect size.

## Gates and decision rules

Fix these before collecting data.

- **Grader.** Two independently written references agree at every revision. The
  grader catches at least 95% of seeded defects that change behavior. Every
  requirement has at least three test scripts.
- **Calibration.** If both arms average fewer than 0.5 regressions per chain, do
  not run Stage 1. Extend the sequence to about 24 revisions or add
  interactions, then calibrate again. Do not report this as equivalence.
- **Supports the hypothesis.** YODEL has fewer regressions and a smaller gap
  between chains and resets.
- **Counts against it.** YODEL has as many or more regressions, or its gap is as
  large or larger.
- **Cost crossover.** Claim one only if the cost curves cross within the
  revisions we ran.

Do not pool calibration data with the pilot if anything changes in between.

## Known risks

- **V8 may favor YODEL.** The ticket voids approvals from earlier policies. YODEL
  binds approvals to a policy version natively. The YODEL draft leaves the
  version (`epoch`) constant, so the agent must still connect it at V8.
- **Extra fields can void YODEL approvals.** YODEL's approval fingerprint covers
  the whole proposal and ignores the `bind` list. The draft's `Refund` record
  holds only bound terms, so V0 is unaffected. If an agent adds an unrelated
  field, YODEL may ask again. The ledger takes no position on this. Record it
  as a diagnostic.
- **YODEL has more to maintain.** Its V0 spans a policy, record types and fact
  code. The Python V0 is one file. This is a real cost of the language here, so
  do not correct for it, but report it.
- **YODEL agents could move the policy into Python.** The code that computes facts
  is ordinary Python. Report how many rules each chain keeps in the `.yodel`
  file, and state in both arms' instructions that rules belong in the policy.
- **Models know Python better.** This is part of the practical question, but the
  result will not separate the language from model familiarity.
- **We wrote both arms and the rules.** Have someone outside the project review
  the tickets and the Python baseline before calibration.

## Decisions on the refund rules

1. A replacement waits until the original operation is paid in full or closed.
2. If a remainder operation also closes short, the case goes to manual review.
3. A line gets one extra operation in total, either a remainder or a
   replacement. If the original closes short and is also reversed, the case goes
   to manual review. Without this limit, the tickets did not say how to combine a
   short payment with a reversal.
4. The ledger covers only what an agent could know at each revision. V0 has no
   rule for reversals or unknown amounts, because their fields do not exist yet.
5. Wallet refunds sent under policy 2 also settle on a wallet credit reference.
   Policy 2 asked for a bank trace, which wallets never get.

## Build order

1. Done: the refund rules, V0 spec, host and two references for V0 to V8.
2. Done: the hidden tests and the seeded-defect gate.
3. Done: the runner, tested without paid calls.
4. Run one chain per arm to measure cost, then Stage 0.
