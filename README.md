# YODEL

YODEL compiles bounded workflows and runs them against synthetic records. The v0.3
playground runs offline. It cannot book a real table, place an order or issue a refund.

An **approval** is consent to exact terms until expiry. An **attempt** is one
transmission to the simulator. A **verified outcome** requires matching authoritative
evidence and coverage of the whole business intent.

## Start here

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

The default verification target is now v0.5. Its full run includes the earlier
offline checks, both host suites, three submission and race trials and three
five-minute, five-tenant cohorts at 20 reservations per second each. For a
quick integration check after building, run `PYTHONPATH=python .venv/bin/python tests/verify_host.py --milestone 0.5 --functional`.
Filtered and functional-only results go to `artifacts/diagnostic`. The full
gate saves the index, counters, audit histories, provider logs, measurement
samples and status under `artifacts/0.4` or `artifacts/0.5`.
