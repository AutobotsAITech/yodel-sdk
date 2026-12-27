# YODEL

YODEL is a Python SDK and runtime for building autonomous AI assistants that
use tools on a user's behalf. You define what the assistant can do on its own,
when it must ask for approval, and what evidence proves it finished the job.

Suppose a buyer says, “Find me noise-canceling headphones. Spend up to $300
including shipping, and ask me first above $250.” The assistant can compare
offers and choose a pair. YODEL checks the total before checkout, requires
approval for a $250.01 order, and checks the merchant's receipt before
reporting success.

[Write your first policy](examples/purchase/README.md) ·
[Choose how to use it](#ways-to-use-yodel) ·
[Try the offline playground](#try-the-offline-playground) ·
[Read the SDK guide](SDK.md) ·
[Learn the policy language](LANGUAGE.md) ·
[See a tool integration](examples/protect.py)

**Project status.** v0.1 is the first public release. It ships with
synthetic providers only. You can test workflows offline or across restarts
in the PostgreSQL and Temporal sandbox. Neither environment can place real
orders, book tables, or move money. The API may change before v1.0.
YODEL is licensed under the [Apache License 2.0](LICENSE).

## Start with one purchase

Use the [short form](examples/purchase/simple.yodel) to specify the item, spending
limit, approval threshold and delivery preference. From a built checkout, run

```sh
./yodel init orders --template simple
./yodel check orders --strict
./yodel review orders
./yodel test orders
./yodel expand orders > orders/expanded.yodel
```

The review shows what the buyer must approve, what the shop receives, which
receipt counts and what the host must enforce. The expanded file is an ordinary
policy. Compare it with `module.yodel` before adopting it for custom rules.
The installed CLI uses `yodel` in place of `./yodel`.

## How YODEL fits into your application

1. **Define the workflow in Python.** Use the SDK to describe agents, their
   inputs and outputs, and how work passes between them. The
   [invoice reconciliation example](packages/accounting.ap/builder.py) shows
   how two agents can investigate an invoice without permission to pay it.
2. **Write the rules in a `.yodel` file.** Use YODEL's policy language to
   specify allowed actions, budgets, approval conditions, and evidence for
   each goal. You can review rule changes in Git and test the compiled
   policy independently of the model.
3. **Check each proposed tool call.** The assistant proposes an action. Your
   host uses YODEL's Rust evaluator to check the proposal against the compiled
   policy and current facts. Only the trusted gateway can send the request.
   Keep tool credentials there so the assistant can't bypass the checks.
4. **Verify the outcome.** The host checks evidence from the provider against
   the goal's success criteria. If a booking reply gets lost, the
   [reservation workflow](examples/dinner) looks up the original reservation
   instead of booking a second table.

### One purchase, two price thresholds

In the [shopping module](packages/shopping/module.yodel), `p` is the proposed
order. These lines from the `BuyHeadphones` goal distinguish a hard limit on
the delivered total from a brand preference.

```text
require p.quantity == 1
require p.total <= $300
prefer p.brand in ["Sony","Bose"]
```

The `Checkout` action defines when the buyer must approve the order and which
terms that approval covers.

```text
approval Principal when p.total > $250 {
    expires 30m
}
```

Approval is good for one use within 30 minutes. A change to any
field of the order invalidates that approval. Even a fresh approval cannot override
the $300 limit. The [language guide](LANGUAGE.md#choose-what-an-approval-covers)
shows how to cover only the terms that matter.

## Ways to use YODEL

You can adopt one piece at a time. The first four need no database or
workflow engine. In v0.1 every option runs against synthetic providers.

| You want to | Use | Start with |
| --- | --- | --- |
| Write rules for your own tools | `yodel init --template purchase` | [Your first policy](examples/purchase/README.md) |
| Check an agent's proposed action before it runs | `yodel.load` in Python | [Check a proposal](#check-a-proposal-in-python) |
| Make the same checks from another language | The `yodel-core` binary, JSON over stdin | [Call the evaluator](#call-the-evaluator-from-another-language) |
| Do several things or none, with one approval | `plan` and `yodel.plan` | [Plans](LANGUAGE.md#do-several-things-or-none) |
| Review and test rule changes like code | `yodel check`, `diff` and `test` | [Gate rule changes](#gate-rule-changes-in-ci) |
| Run a model with checks, bounded recovery and evaluations | `Agent`, `Recovery`, `brief` and `yodel eval` | [Run an agent](SDK.md#run-an-agent) |
| Build a workflow with typed agents and handoffs | `Package`, `AgentSpec`, `Harness` and `Graph` | [SDK guide](SDK.md) and [accounting builder](packages/accounting.ap/builder.py) |
| Keep tool credentials away from the model | The gateway's submit, approve, enforce and dispatch steps | [Tool integration](examples/protect.py) |
| Survive crashes, lost replies and long waits | The PostgreSQL and Temporal host | [Durable workflows](#run-durable-workflows-on-postgresql-and-temporal) |
| Find out why a decision was made | `yodel explain`, `inspect` and `replay` | [Offline playground](#try-the-offline-playground) |

Run the examples below from the repository root after `make bootstrap`.

### Check a proposal in Python

Keep your agent framework and ask YODEL for a verdict before each action. Your
host builds the snapshot from facts it trusts. Never let the model write it.
This example borrows a snapshot from the $250.01 headphone order.

```sh
PYTHONPATH=python .venv/bin/python - <<'PY'
import yodel

snapshot = yodel.Fixture("BUY03").run()["snapshots"][0]
with yodel.load("packages/shopping") as policy:
    decision = policy.authorize(snapshot)
print(decision["verdict"], decision["reasons"])
PY
```

It prints `NEEDS_APPROVAL` and the rule responsible. Pass `load` the folder that
holds your policy. Load it once when your program starts and share it between
threads. It keeps one evaluator process open, so a decision takes well under a
millisecond on a laptop. `authorize` decides but never sends anything, so your
host must enforce the verdict. Use `policy.verify` to check a provider's receipt
against the goal afterwards.

### Call the evaluator from another language

The Python functions call a Rust binary that reads one JSON request per line
and writes one JSON response per line. Any language that can start a process
can do the same. This request returns the truth table for combining facts that
may be unknown, stale or in conflict.

```sh
echo '{"op":"truth"}' | target/release/yodel-core
```

The [airline benchmark client](benchmarks/airline/bench/arms/native.py) shows
how to compile a policy and keep one process open for many decisions.

### Gate rule changes in CI

These commands need no network. Each exits with an error if a policy doesn't
compile or a case no longer behaves as expected.

```sh
yodel check refund --strict
yodel test --case BUY03
```

`yodel diff` shows the old and new text of each rule that changed and whether it
got looser, got tighter or is unclear.

```text
Looser (1)
  orders.BuyItem.allow.1.require.4
    - require p.total <= $300
    + require p.total <= $400
```

It ignores comments and formatting. Add `--fail-on looser` to stop a CI job, or
`--fail-on unclear` to stop on anything not shown to be tighter. `--json` gives
the same rows as data, with `reviewRequired`. See
[Author and diagnose](#author-and-diagnose).

## Try the offline playground

Install [rustup](https://rustup.rs/), [uv](https://docs.astral.sh/uv/), and
Make. Run the following from the repository root. The first build uses
Python 3.12.8 and downloads pinned dependencies. The demos then run offline
without a database, model API key, or provider account.

```sh
make bootstrap
export PATH="$PWD:$PATH"
yodel demo shopping --case BUY03 --seed 1729 --step
```

Look for `ApprovalRequired` in the JSON. The delivered price is $250.01,
the verdict is `NEEDS_APPROVAL`, and the `adapter` log is empty. Replace
`RUN_ID` below with the value of `run` in that output.

```sh
yodel step --run RUN_ID
yodel inspect --run RUN_ID
yodel replay --run RUN_ID
yodel reset --run RUN_ID
```

The `step` command advances to `CompleteReceipt`, which shows one order for
$250.01 after scripted approval. Use `inspect` to see the full history,
`replay` to check the decisions without sending another request, and `reset`
to return to the first checkpoint.

Compare the [shopping scenarios](examples/shopping/README.md) with the same rules.

| Command | Delivered total | Result |
| --- | ---: | --- |
| `yodel demo shopping --case BUY01` | $250.00 | One order without a prompt |
| `yodel demo shopping --case BUY03 --variant decline` | $250.01 | The buyer declines and no request is sent |
| `yodel explain --fixture BUY02 --variant above` | $300.01 | The offer fails the hard limit |

### Test the approval rule in Python

What if the buyer declines the $250.01 order? Run this test from the
repository root after `make bootstrap`. It checks that YODEL asks for
approval, denies checkout, and sends no request to the merchant.

```sh
PYTHONPATH=python .venv/bin/python - <<'PY'
from yodel import Fixture

run = Fixture("BUY03", variant="decline").run()
assert run["events"][0]["decision"]["verdict"] == "NEEDS_APPROVAL"
assert run["events"][-1]["decision"]["verdict"] == "DENY"
assert run["adapter"] == []
PY
```

## More examples

### Recover a reservation after a lost reply

```sh
yodel demo dinner --case DIN01 --seed 1729
yodel demo dinner --case DIN06 --seed 1729
yodel demo dinner --case DIN07 --variant missing
```

In [DIN01](examples/dinner/README.md), Bella Italia immediately confirms a
table for four at 7:30 PM. In DIN06 the restaurant accepts the booking, but
the reply disappears. The [reservation action](packages/dinner/module.yodel)
writes, so it runs once, and an unknown outcome is reconciled.

YODEL checks the original booking instead of sending a second request.
The first lookup at one minute leaves the hold open. At five minutes the
second lookup confirms one reservation. In DIN07 all three lookups fail to
resolve the outcome, so the hold stays open.

### Verify a refund after the shoes arrive

```sh
yodel demo returns --case RET01 --seed 1729
yodel demo returns --case RET06
```

In [RET01](examples/returns/README.md), the merchant opens the return and
receives the shoes on day three. The goal stays `PENDING`. The
[proof rule](packages/returns/module.yodel) names the payment ledger as the
issuer and checks the credit against the original payment and order line.

```text
require e.posted and e.original and e.net == $80 and e.payment == p.payment and e.line == p.line
```

On day five the ledger shows the full $80 and the goal becomes `ACHIEVED`.
RET06 shows how two distinct $40 credits satisfy the same rule even when
the first transaction appears twice.

### Reconcile an invoice without granting payment authority

```sh
yodel check accounting.ap
yodel simulate --fixture AP01
yodel explain --fixture AP05
```

The [accounts payable workflow](packages/accounting.ap/README.md) uses two
scripted agents to extract invoice details and investigate discrepancies.
The [workflow graph](packages/accounting.ap/graphs/InvoiceReconciliationGraph.json)
gives neither agent direct access to tools. Separate steps can create a draft
bill or open a review case. The [policy](packages/accounting.ap/module.yodel)
limits the workflow to one write and 8,000 tokens. The package excludes initiating
payments, posting entries, and changing bank details, so no goal can allow them.

The offline commands evaluate individual proposals. AP01 allows a draft.
AP05 rejects a draft whose amount no longer matches the recorded amount.

For more cases, run `yodel demo dinner --list` or see the
[simulation guide](examples/README.md).

## Install the playground from a wheel

With the toolchain and dependencies cached, you can rebuild on a disconnected
machine with `UV_OFFLINE=1 make bootstrap`.

After bootstrap, run `make wheel` and copy the wheel from `artifacts/dist/`
to a fresh directory on the same platform with Python 3.12 and uv available.
To install without a package index, run these commands there.

```sh
uv venv --offline --python 3.12
uv pip install --offline --no-index ./yodel_sdk-*.whl
. .venv/bin/activate
```

## Author and diagnose

Start with the [SDK guide](SDK.md) and [accounting builder](packages/accounting.ap/builder.py)
to see how to define agents, their inputs and outputs, and the workflow graph
in Python. For a smaller example, compare the [shopping rules](packages/shopping/module.yodel)
with the [approval scenarios](examples/purchase-sources/scenarios.test) of a similar policy. Builders are trusted
build inputs. The CLI loads data only. Run these commands from the checkout.

```sh
yodel check
yodel check dinner --full
yodel verify accounting.ap
yodel simulate --fixture inquiry --variant ambiguous
yodel explain --fixture BUY03
yodel test --list
yodel test --case RacingChannels --variant 5
yodel test --case AccountingLostReply
yodel test
```

For a semantic diff, copy a module to another file inside its own directory, edit
it and run `yodel diff dinner candidate.yodel`. A change is marked unclear unless
it is certainly looser or tighter. The typed Python equivalents are `compile`, `evaluate`, `authorize`,
`verify`, `resolve`, `intake`, `activate` and `diff`. Passing a validated snapshot to
the SDK is a trusted host operation. User fields go through intake. No command
returns a dispatch grant.

The tests that inject faults, such as a lost reply, are in
[`python/yodel/faults.py`](python/yodel/faults.py). What each demo should do at every step is in
[`python/yodel/oracle.py`](python/yodel/oracle.py). Test decisions with
[`scenarios.test`](LANGUAGE.md#test-what-a-policy-decides).
`playground/expected.json` holds independent projections. Review any intentional
fixture changes and update the corresponding file hash in `playground/registry.lock`.
Program and lock hashes cover different data. Preserve the canonical fixture attachment unchanged.

## Run durable workflows on PostgreSQL and Temporal

The offline playground keeps everything in memory. The sandbox host runs the
same policies through a PostgreSQL gateway and Temporal workers, so you can
watch a workflow survive lost replies, restarts and crashed workers.

Install PostgreSQL 14 or newer with its server and client programs, and put
`pg_config` or the PostgreSQL bin directory on PATH. For durable cases, also
put the Temporal CLI on PATH. CI uses version 1.6.2. Run as an ordinary user
on macOS or Linux. No existing database, service account or provider is needed.

```sh
export PYTHONPATH="$PWD/python"
.venv/bin/python -m host dinner --lose-reply
.venv/bin/python -m host shopping --lose-reply
.venv/bin/python -m host returns --case RET06
.venv/bin/python -m host dinner --case DIN06
.venv/bin/python -m host shopping --case BUY05 --variant price
```

The first two commands use the PostgreSQL gateway alone. Each approves
synthetic terms, reserves capacity and polls the gateway outbox. With a lost
reply, follow the operation from OUTCOME_UNKNOWN through the one-minute miss to
the five-minute proof. Compare the provider's call, business effect and, for
checkout, the separate payment record. Omit `--lose-reply` for immediate
settlement.

Passing `--case` runs a fixture case on Temporal workers as well. In RET06 a
verified merchant opening settles the return request, and the payment ledger
must independently establish USD 80 net against the original line,
destination and capture. The ledger replays one USD 40 transaction, then
posts a different one. No agent tool can post credit.

Each invocation starts a private PostgreSQL cluster, a disposable headless
Temporal server on loopback and a separate Unix socket provider under a
temporary directory, and removes them on exit. The fixtures supply the
authoritative clock, catalog, credentials and approvals. Keep these
capabilities in the trusted harness, and never point the sandbox at live
accounts or production data. The offline CLI has no database or provider
dependency at runtime.

### Operating the sandbox

Each invocation creates isolated fixture worlds. Keep the same lab alive
when restarting workers. Use `host.runtime.Runtime.inspect(key, token)` to
see the sequence, manifest, approval or evidence wait, deadline, references
and remaining lookups. Call `control(key, token, "pause", seq)` or
`control(key, token, "resume", seq)` with the current sequence and the
original authorized principal. A paused run retains its counters. A stale
delivery cannot advance a new sequence. Publish the pending intent again
after a relay crash. Recovery reads an admitted operation through the
gateway. Never clear its claim to force another transmission.

Apply the [migrations](migrations) in numeric order. The tables are scoped by
tenant login. Use `Catalog.confirm` after registration and drain outstanding
assessments in batches. A gap or invalidated dependency blocks admission.
Repair missing versions from the signed feed and obtain a fresh review for
material changes. Inspect the immutable checkpoints and mappings alongside
the independent calls when diagnosing a discrepancy.

Workers support two state mappings, v1 and v2, that share a canonical JSON
encoding and package graph. The migration transaction checks the decision
and advances the ownership fence. To roll back, route new runs to v1 and
leave v2 runs pinned. Use `migrate(key, migration_id, "v1", fence)` for a
validated reverse mapping. Keep incompatible runs suspended. Never drop the
continuity tables or reuse an old sender token during rollback.

The [SDK guide](SDK.md) covers scaffolding, sealing, the minimal host
integration and operator inspection. The engineering references cover
[marketplace inquiry](fixtures/inquiry/module.yodel), [accounting](packages/accounting.ap/README.md)
and an [isolated refund write](packages/refund/module.yodel).

## Benchmarks

### Evaluation report

The draft [evaluation report](benchmarks/REPORT.md) compares three ways to
build the same tool-using agent. A prompt-only agent holds the tools and reads
the rules as prose. In the other two arms the model only proposes a plan, and
either hand-written Python or a compiled YODEL policy decides what runs. Ten
studies cover ordinary workloads, model capability, a hostile planner, prompt
injection, mutation and differential testing, faults and process crashes,
over-blocking, LLM-authored rule changes and the τ-bench retail domain. All
data are synthetic.

- With Claude Haiku 4.5, YODEL verified 96.7% of 830 objectives against
  63.4% for prompt-only, with no unauthorized actions or false success reports.
- Prompt-only agents on Claude Sonnet 5.5 and Opus 5.5 closed that gap with no
  violations, but made about 12 times more model calls at about 6 times the cost.
- A hostile planner caused 0 unsafe effects in the Python and YODEL arms
  across 9 attack strategies and 2,760 cases each.
- 200 SIGKILLs of the durable gateway produced no duplicate calls or effects.
- On τ-bench retail, YODEL neither helped nor hurt task success (76 vs 74 of
  115 tasks).

Hand-written Python with the same split between planner and executor matched
YODEL's safety in every study except approval revocation. The report also
covers mutation-testing gaps, threats to validity, reproduction commands and
API spend.

### Airline disruption benchmark

The [airline benchmark](benchmarks/airline/README.md) runs YODEL, an
independent Python worker and a prompt-only Claude agent on the same simulated
disruptions, scored by one evaluator. Run a controlled smoke test offline or
opt in to budgeted Claude planning. `--model` selects Haiku 4.5 (the default),
Haiku 5.5, Sonnet 5.5 or Opus 5.5. The study scripts for adversarial planners,
injection, mutation, differential testing, faults, over-blocking and rule
authoring live in the same directory. The controlled studies make no API calls.

[`kill_random.py`](benchmarks/durability/kill_random.py) crashes the durable
gateway on a disposable PostgreSQL and checks the provider's record for
duplicates. The [τ-bench retail port](benchmarks/taubench/run.py) needs a
separate τ-bench clone and paid API access.

### Workflow authoring benchmark

Run `make benchmark-concurrent` after bootstrap to replay Claude Sonnet's
concurrent workflows offline, or `make benchmark` to include prior batches.
The [benchmark report](benchmarks/workflows/README.md) compares native YODEL
and Python on matching receipts to overlapping writes, recovering after
restarts and coordinating dependent commits and releases.

## Verification and release

Run the unit suites on any supported platform after `make bootstrap`. On macOS,
`make` swaps the default temporary directory for `/private/tmp`, because
symlinked paths are rejected.

```sh
make test
make time-travel
```

`make time-travel` advances the gateway's trusted clock across review
boundaries with real PostgreSQL and a synthetic provider. It checks recovery
after five minutes, escalation at 15 minutes and a two-hour unresolved hold
with no duplicate send.

The release gate builds the checksummed archive and wheel, installs them into
a fresh directory, rebuilds the core independently and runs the full case
matrix in both the offline and durable profiles. It also replays recorded
decisions in both directions against the previous compatible revision, so it
needs a full Git clone. The gate runs on Linux x86-64 and on macOS with Apple
silicon, using the pinned PostgreSQL and Temporal CLI that `make release-cache`
downloads. Each platform qualifies its own archive. CI runs the functional gate
on Linux for every pull request and push to `main`.

```sh
make release-cache
make verify LOAD=0
make qualify PROFILE=playground-offline
make qualify PROFILE=playground-durable
make verify
```

`LOAD=0` skips the load trials and soak and writes a diagnostic summary.
A `CASE=` filter is also diagnostic only. The full `make verify` adds the
multi-hour load trials. Results go under `artifacts/` with a manifest that
records the build revision, hashes, case matrix, schedules and replay
commands. Run `make replay RUN=path/to/run.json` to replay a sealed offline
run.

The [release guide](ops/RELEASE.md) covers the Linux archive, offline install,
the PostgreSQL and Temporal profile, performance tasks, security reporting
and rollback. The [qualification runbook](ops/README.md) covers the evidence
contracts, monitoring and the optional `provider-sandbox` profile, which needs
an external qualification service. Report vulnerabilities as described in the
[security policy](SECURITY.md).
