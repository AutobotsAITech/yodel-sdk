# YODEL

YODEL compiles bounded workflows and runs them against synthetic records. The packaged
playground runs offline. It cannot book a real table, place an order or issue a refund.

An **approval** is consent to exact terms until expiry. An **attempt** is one
transmission to the simulator. A **verified outcome** requires matching authoritative
evidence and coverage of the whole business intent.

## Start here

Try [dinner](examples/dinner/README.md), [shopping](examples/shopping/README.md)
and [returns](examples/returns/README.md) in order. The [simulation guide](examples/README.md)
explains inspection, replay and reset.

Build a native wheel with `make wheel` after bootstrap. To install without a
package index, copy the wheel to a fresh directory on the same platform and run
`uv venv --offline --python 3.12 && uv pip install --offline --no-index ./yodel_sdk-*.whl`.
Activate the environment before running the demos. The installed CLI and SDK
need no host dependencies to simulate workflows.


Install Rust through rustup, Python 3.12.8, uv and make. The first bootstrap populates
the dependency caches and builds the Rust binary. With caches populated, use
`UV_OFFLINE=1 make bootstrap` on a disconnected machine.

```sh
make bootstrap
export PATH="$PWD:$PATH"
yodel demo dinner --case DIN01 --seed 1729
yodel demo dinner --case DIN06 --seed 1729
yodel demo shopping --case BUY03 --seed 1729 --step
yodel demo returns --case RET01 --seed 1729
```

Each command prints JSON with a run ID, decision, adapter log and commands to inspect and
replay the run. Use the ID in place of RUN_ID below. Stepping moves the inspection
cursor through the sealed simulation. Reset returns to the first checkpoint.

```sh
yodel step --run RUN_ID
yodel reset --run RUN_ID
yodel inspect --run RUN_ID
yodel replay --run RUN_ID
yodel demo dinner --list
yodel demo shopping --case BUY03 --variant decline
```

### 1. Reserve dinner

Book a table for four on Friday between 7 and 8 PM. Would you send a second request
if the restaurant accepted the first one and the reply disappeared? In DIN06, the
first lookup is inconclusive at one minute. One hold remains open. Five minutes after
the attempt, one reservation at Bella Italia is verified for 7:30 PM. Compare the
adapter's single call and acceptance with the two lookups. Try DIN07 with
`--variant missing` to see unresolved exposure after all three lookups.

### 2. Buy headphones

Buy one new pair for up to USD 300 delivered. Would a cent of additional shipping
change the decision? BUY01 can order at USD 250. BUY03 starts with zero orders and
asks for approval at USD 250.01. The approve variant records one matching commitment.
Run `yodel explain --fixture BUY02 --variant above` to see why USD 300.01 is ineligible.

### 3. Return shoes

Return the shoes for the full USD 80 on the original payment method. Does parcel
delivery establish a refund? RET01 settles the return opening, then waits. On day
three the store has the shoes. Only the posted payment record on day five satisfies
the goal. The adapter log has one return request and no refund write.

## Author and diagnose

Each directory under `packages/` has a module, a Python builder, locked exports
(including the graph), world data and a test. The builders are trusted build inputs.
The CLI loads data only. The Python package is under `python/yodel`. Run the following
commands from the checkout.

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

For the deliberately broken example in each package, compare `broken.test` to its
numbered sibling. The broken assertion expects PENDING at the final proof.
Restore ACHIEVED there. The diagnostic suite checks that each broken variant fails.
`playground/expected.json` holds independent projections. Review any intentional
fixture changes and update the corresponding file hash in `playground/registry.lock`.
Program and lock hashes cover different data. Preserve the canonical fixture attachment unchanged.

## Verification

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
gate. CI uses this mode on every run. To run the full gate in CI, start the
workflow by hand with `load_gate` enabled.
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
