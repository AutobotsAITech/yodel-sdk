# YODEL playground and operations guide

Start with the [quickstart](../README.md#quickstart). Run checkout commands
from the repository root after `make bootstrap`. To use the local launcher
as `yodel` in this shell, run `export PATH="$PWD:$PATH"`.

## Start with a short policy

Use the [short form](../examples/purchase/simple.yodel) to specify the item, spending
limit, approval threshold and delivery preference. From a built checkout, run

```sh
./yodel init shortorders --template simple
./yodel check shortorders --strict
./yodel review shortorders
./yodel test shortorders
./yodel expand shortorders > shortorders/expanded.yodel
```

The review shows what the buyer must approve, what the shop receives, which
receipt counts and what the host must enforce. The expanded file is an ordinary
policy. Compare it with `module.yodel` before adopting it for custom rules.
The installed CLI uses `yodel` in place of `./yodel`.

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

Start with the [SDK guide](../SDK.md) and [accounting builder](../packages/accounting.ap/builder.py)
to see how to define agents, their inputs and outputs, and the workflow graph
in Python. For a smaller example, compare the [shopping rules](../packages/shopping/module.yodel)
with the [approval scenarios](../examples/purchase-sources/scenarios.test) of a similar policy. Builders are trusted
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
it is certainly looser or tighter. See the [SDK guide](../SDK.md) for the Python APIs. Passing a validated snapshot to
the SDK is a trusted host operation. User fields go through intake. No command
returns a dispatch grant.

The tests that inject faults, such as a lost reply, are in
[`python/yodel/faults.py`](../python/yodel/faults.py). What each demo should do at every step is in
[`python/yodel/oracle.py`](../python/yodel/oracle.py). Test decisions with
[`scenarios.test`](../LANGUAGE.md#test-what-a-policy-decides).
`playground/expected.json` holds independent projections. Review any intentional
fixture changes and update the corresponding file hash in `playground/registry.lock`.
Program and lock hashes cover different data. Preserve the canonical fixture attachment unchanged.

## Run durable workflows on PostgreSQL and Temporal

The offline playground needs no database. The sandbox host runs the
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

Each invocation starts a private PostgreSQL cluster and a Unix socket
provider in a temporary directory. Runs with `--case` and all `returns`
runs also start a disposable Temporal server on loopback. The sandbox
removes these resources on exit. The fixtures supply the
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

Apply the migrations in `migrations/` in numeric order. The tables are scoped by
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

The [SDK guide](../SDK.md) covers scaffolding, sealing, the minimal host
integration and operator inspection. The engineering references cover
[marketplace inquiry](../fixtures/inquiry/module.yodel), [accounting](../packages/accounting.ap/README.md)
and an [isolated refund write](../packages/refund/module.yodel).

## Airline disruption benchmark

The [airline benchmark](../benchmarks/airline/README.md) runs YODEL, an
independent Python worker and a prompt-only Claude agent on the same simulated
disruptions, scored by one evaluator. Run a controlled smoke test offline or
opt in to budgeted Claude planning. `--model` selects Haiku 4.5 (the default),
Haiku 5.5, Sonnet 5.5 or Opus 5.5. The study scripts for adversarial planners,
injection, mutation, differential testing, faults, over-blocking and rule
authoring live in the same directory. The controlled studies make no API calls.

[`kill_random.py`](../benchmarks/durability/kill_random.py) crashes the durable
gateway on a disposable PostgreSQL and checks the provider's record for
duplicates. The [τ-bench retail port](../benchmarks/taubench/run.py) needs a
separate τ-bench clone and paid API access.

## Workflow authoring benchmark

Run `make benchmark-concurrent` after bootstrap to replay Claude Sonnet's
concurrent workflows offline, or `make benchmark` to include prior batches.
The [benchmark report](../benchmarks/workflows/README.md) compares native YODEL
and Python on matching receipts to overlapping writes, recovering after
restarts and coordinating dependent commits and releases.

## Verification and release

Run these checks after `make bootstrap` with the sandbox prerequisites above. On macOS,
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

The [release guide](../ops/RELEASE.md) covers the Linux archive, offline install,
the PostgreSQL and Temporal profile, performance tasks, security reporting
and rollback. The [qualification runbook](../ops/README.md) covers the evidence
contracts, monitoring and the optional `provider-sandbox` profile, which needs
an external qualification service. Report vulnerabilities as described in the
[security policy](../SECURITY.md).
