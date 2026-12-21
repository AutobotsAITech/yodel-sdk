# YODEL

YODEL is a Python SDK and runtime for building autonomous AI assistants that
use tools on a user's behalf. You define what the assistant can do on its own,
when it must ask for approval, and what evidence proves it finished the job.

Suppose a buyer says, “Find me noise-canceling headphones. Spend up to $300
including shipping, and ask me first above $250.” The assistant can compare
offers and choose a pair. YODEL checks the total before checkout, requires
approval for a $250.01 order, and checks the merchant's receipt before
reporting success.

[Try the offline playground](#try-the-offline-playground) ·
[Read the SDK guide](SDK.md) ·
[See a tool integration](examples/protect.py)

**Project status.** This release uses synthetic providers. You can test
workflows offline or across restarts in the PostgreSQL and Temporal sandbox.
Neither environment can place real orders, book tables, or move money.
An open-source release is planned. Until then, YODEL remains private under
the [current license](LICENSE).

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
    bind p.id bind p.version bind p.seller bind p.item bind p.quote bind p.stock
    bind p.brand bind p.newItem bind p.approved bind p.inStock bind p.noiseCanceling
    bind p.quantity bind p.price bind p.tax bind p.shipping bind p.total
    expires 30m uses 1
}
```

Approval is good for one use within 30 minutes. A change to any bound field,
including shipping, invalidates that approval. Even a fresh approval cannot
override the $300 limit.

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
specifies how to handle that uncertainty.

```text
execution { profile SingleAttempt maxAttempts 1 retries 0 onUnknown reconcile }
```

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
confirm e.posted and e.original and e.net == $80 and e.payment == p.payment and e.line == p.line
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
limits the workflow to one write and 8,000 tokens. It prohibits initiating
payments, posting entries, and changing bank details.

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
with the [approval test](packages/shopping/BUY03.test). Builders are trusted
build inputs. The CLI loads data only. Run these commands from the checkout.

```sh
yodel check
yodel check dinner --full
yodel simulate --fixture inquiry --variant ambiguous
yodel explain --fixture BUY03
yodel test --list
yodel test --case RacingChannels --variant 5
yodel test --case AccountingLostReply
yodel test
```

For a semantic diff, copy a module to another file inside its own directory, edit
it and run `yodel diff dinner candidate.yodel`. Changes are conservatively marked
for review. The typed Python equivalents are `compile`, `evaluate`, `authorize`,
`verify`, `resolve`, `intake`, `activate` and `diff`. Passing a validated snapshot to
the SDK is a trusted host operation. User fields go through intake. No command
returns a dispatch grant.

In the dinner, shopping, and returns packages, compare `broken.test` to its
numbered sibling. The broken assertion expects PENDING at the final proof.
Restore ACHIEVED there. The diagnostic suite checks that each broken variant fails.
`playground/expected.json` holds independent projections. Review any intentional
fixture changes and update the corresponding file hash in `playground/registry.lock`.
Program and lock hashes cover different data. Preserve the canonical fixture attachment unchanged.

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

## Verification

The [v1.0 release guide](ops/RELEASE.md) covers the checksummed Linux archive,
offline install, PostgreSQL and Temporal profile, release decisions, security
reporting and rollback. Run `make time-travel` after setup for the fast outage
and hold drill. [Performance tasks](ops/RELEASE.md#regular-ci-and-manual-performance-tasks)
are manual.

```sh
make test
make verify M=0.1
make verify M=0.2
make verify M=0.3
make verify M=0.3 CASE=DIN06 SEED=1729
make replay RUN=artifacts/0.3/DIN06/1729/lost/offline/run.json
```

Verification is cumulative. A case filter is diagnostic only. Results are local to
`artifacts/<version>/manifest.json` with the build revision, hashes, parity matrix,
negative witnesses, phase schedules, race records, benchmarks and replay commands.
The CI job archives its offline report. Use [the review notes](REVIEW.md) for scope,
failure diagnosis, measurement details and rollback.

## PostgreSQL sandbox for v0.4 and v0.5

Install PostgreSQL 14 or newer with its server and client programs. Put
`pg_config` or the PostgreSQL bin directory on PATH. Run as an ordinary user
on macOS or Linux. No existing database, service account or provider is needed.
Run `make bootstrap` again after upgrading from v0.3.

```sh
PYTHONPATH=python .venv/bin/python -m host dinner --lose-reply
PYTHONPATH=python .venv/bin/python -m host shopping --lose-reply
make verify M=0.4
make verify M=0.5
make verify M=0.5 CASE=T2
```

Both demos approve synthetic terms, reserve capacity, and poll the gateway
outbox. With a lost reply, follow the operation from OUTCOME_UNKNOWN through
the one-minute miss to the five-minute proof. Compare the provider's call,
business effect and, for checkout, separate payment record. Omit
`--lose-reply` for immediate settlement.

Each invocation starts a private PostgreSQL cluster and a separate Unix socket
provider under a temporary directory. It removes them on exit. The fixtures
supply the authoritative clock, catalog, credentials and approvals. Keep these
capabilities in the trusted harness. The offline CLI still has no database or
provider dependency at runtime.

The v0.5 verification target includes the earlier
offline checks, both host suites, three submission and race trials and three
five-minute, five-tenant cohorts at 20 reservations per second each. For a
quick integration check, run `make verify M=0.5 LOAD=0`, which skips the load
gate. CI uses this mode on every run. Use the manual **Performance tasks**
workflow for the host and SDK gates, load trials or soak.
Filtered and functional-only results go to `artifacts/diagnostic`. The full
gate saves the index, counters, audit histories, provider logs, measurement
samples and status under `artifacts/0.4` or `artifacts/0.5`.

## Returns and durable workflows in v0.6 and v0.7

Run `make bootstrap` to install the locked Temporal Python SDK. For v0.7,
install the Temporal CLI on PATH as well. CI uses version 1.6.2. The runner
starts a disposable headless server on loopback. PostgreSQL and the
independent provider still use private Unix sockets. Do not point the
sandbox at live accounts or production data.

```sh
./yodel demo returns --case RET06
./yodel demo returns --case RET08 --variant retract
export PYTHONPATH="$PWD/python"
.venv/bin/python -m host returns --case RET06
.venv/bin/python -m host dinner --case DIN06
.venv/bin/python -m host shopping --case BUY05 --variant price
make verify M=0.6
make verify M=0.7 CASE=SIM03
make verify M=0.7
```

A verified merchant opening settles the request. The payment ledger must
independently establish USD 80 net against the original line, destination
and capture. RET06 replays one USD 40 transaction, then posts a different
one. RET08 keeps the original closure and links subsequent evidence by
checkpoint index. No agent tool can post credit.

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

Apply migrations in numeric order. The new tables are additive and scoped
by tenant login. Use `Catalog.confirm` after registration and drain outstanding
assessments in batches. A gap or invalidated dependency blocks admission.
Repair missing versions from the signed feed and obtain a fresh review for
material changes. Inspect the immutable checkpoints and mappings alongside
the independent calls when diagnosing a discrepancy.

The two sandbox builds share a canonical JSON encoding and package graph.
The migration transaction checks the decision and advances the ownership
fence. To roll back, route new runs to v1 and leave v2 runs pinned. Use
`migrate(key, migration_id, "v1", fence)` for a validated reverse mapping.
Keep incompatible runs suspended. Never drop the continuity tables or
reuse an old sender token during rollback.

The v0.7 gate checks worker continuity. Its output under `artifacts/0.7` includes the
cumulative test index, gateway evidence, paired domain and shared histories,
load samples and manifest. Shared cases use the base packages with the
orders in `playground/shared.json`. Separate process and database tests
exercise races, crash cuts and policy faults. Temporal timers coordinate
steps while fixture time controls business deadlines. The burst benchmark
measures accepted work through the PostgreSQL node commit and excludes
broker latency. The compatibility schedules use the existing neutral
marketplace fixture. SIM01 runs on the packaged offline installation.

## SDK and packaged playground

Read the [SDK guide](SDK.md) for scaffolding, sealing, the minimal host
integration and operator inspection. The engineering references cover
[marketplace inquiry](fixtures/inquiry/module.yodel), [accounting](packages/accounting.ap/README.md)
and an [isolated refund write](packages/refund/module.yodel).

```sh
make verify M=0.8
make verify M=0.8.1
make verify M=0.8.2
make qualify M=0.8.2 PROFILE=playground-offline
make qualify M=0.8.2 PROFILE=playground-durable
```

The default verification target is v0.8.2. Use `CASE=AP12` or `LOAD=0` for
diagnostic runs. Run offline qualification first. Durable qualification checks
the same revision, seed, wheel, registry and program digests. Reports are
under `artifacts/0.8.2/` in separate profile directories. SIM01 runs offline
only. A failed or interrupted run leaves an incomplete manifest. Rebuild and
rerun both profiles after a package change. Earlier release checks remain
available through their existing targets.

Automated results cover synthetic deployments. Independent SDK adoption,
the typed Python and Temporal comparison, and evaluation on independently
labeled model data remain open before API freeze.

## Release qualification for v0.9

Use a clean checkout with the v0.8.2 history, the pinned toolchain, PostgreSQL
14+ with client tools, and Temporal CLI 1.6.2. See the
[release lab runbook](ops/README.md) for the evidence contracts, thresholds,
trace routing, operating limits and rollback procedure.

```sh
make bootstrap
make verify M=0.9 LOAD=0
make verify M=0.9 CASE=O03
make qualify M=0.9 PROFILE=playground-offline
make qualify M=0.9 PROFILE=playground-durable
# Authorized release lab only
make qualify M=0.9 PROFILE=provider-sandbox
make verify M=0.9
```

The cumulative gate rebuilds the previous revision, runs both playground
profiles and executes multi-hour load trials. A missing external receipt or
independent evaluation blocks API freeze. The diagnostic commands exercise
local checks without making a release decision. All live effects stay disabled.
