# v0.9 release lab

## Run and read the gate

Start on a clean commit and keep it unchanged until the run finishes. Use an
isolated machine with PostgreSQL server and client binaries, Temporal CLI 1.6.2,
Git history including `3dc103b`, the pinned Python and Rust toolchains and the
dependency cache populated by `make bootstrap`. Allow several hours for
`make verify M=0.9`. Use `LOAD=0` for a cumulative diagnostic, or `CASE=O02`
to investigate one case. Run only one qualification at a time per checkout.
Preserve the entire artifacts directory before starting another run.

* The verifier writes `artifacts/0.9/plan.json` before executing the matrix.
  It binds the source, locks, wheel, binary, synthetic adapter, fixtures, targets
  and seed. The build pin is the wheel SHA-256. Use the canonical JSON SHA-256
  of the candidate object for external evidence. The matrix indexes test methods,
  individual packaged schedules, AP variants and external obligations. Methods
  may exercise multiple subcases. Review the test changes and
  [coverage lock](coverage.json) together. Never generate expected IDs from results.
* The installed offline profile runs 111 schedules across 32 IDs. Durable runs
  110 across 31 IDs with two Temporal workers, PostgreSQL and synthetic providers.
  Run offline first. Inspect the first differing event, provider call and
  checkpoint in the named profile. `SIM01` is offline only. Run
  `make replay RUN=path/to/run.json` on an offline sealed run. Replay has no
  outbound adapter, model, notification or exporter.
* Read `manifest.json` for blockers, status, complete IDs, AP sandbox and
  workflow findings. The residual owner decision always stays separate.
  Partial or diagnostic runs cannot establish release readiness. Diagnostic
  summaries are in `artifacts/diagnostic/0.9`. An incomplete manifest invalidates
  prior files under that path. Keep sensitive artifacts in restricted storage.
  Use only synthetic fixtures or approved sandbox references.
* `compat-*/` holds bidirectional offline replay and guarantee withdrawal
  results. Public durable migrations and fault histories live in the host and
  playground evidence. The two reference bundles use cross-version decision
  replay. The review lock in `generic-changes.json` lists exact before/after
  file hashes for shared changes. Undoing this list in the file inventory
  must reproduce the original AP baseline digest. Independent adoption remains
  an external requirement.

## Monitoring

Apply migration 004 as the schema owner. It adds diagnostic timestamps and a
signed W3C predecessor reference. Existing records first receive wall timestamps
at migration, so historical age and latency can be understated. Business deadlines
continue to use the supplied clock. An unavailable mandatory audit must stop
the transition even when tracing is healthy.

Instantiate `host.telemetry.Telemetry(tenant, key, collector())` with a distinct
random 32-byte routing key per tenant from deployment storage. Reuse it across
worker restarts. Pass the instance to `Relay(..., telemetry=route)` or
`Runtime(..., telemetry=route)`. Stop producers before `route.close()`.
Default deployments export nothing. Historical replay never creates a route.
A single consumer sends bounded OTLP protobuf messages to loopback with one
retry. A full queue drops diagnostics. Each tenant needs a separately isolated
collector, approved HTTPS endpoints and its own secret store. Supply
`LANGSMITH_OTLP_TRACES_ENDPOINT`, `LANGSMITH_API_KEY` and
`SECONDARY_OTLP_TRACES_ENDPOINT` to [the collector](collector.yaml) only.
Check the approved region and restrict egress to these two destinations.
With `otelcol-contrib` on PATH, run
`PYTHONPATH=python .venv/bin/python tests/collector_smoke.py` to validate the
collector configuration, linked spans and key isolation using two local HTTP
receivers. This test cannot establish external delivery.

Scrape `host.monitor.prometheus(snapshot(db, business_now, route))` using the
tenant login. Route `alerts(values)` to the listed test owners. Supply
authenticated audit-gap, unauthorized-effect and enforcement-loss incidents to
`snapshot` from the independent safety monitor. Test routes do not page a live
team. Inspect `dashboard.json` for the injected overflow and test receipts.

| Panel | Signals and response |
| --- | --- |
| Progress | Commands/minute, verified operations, active work by worker build, duplicates and stuck work. Retain the oldest required compatible worker. |
| Updates and wakes | Assessment queue, oldest change, update lag and wake lag in ms. Repair the cursor before restarting sends. |
| Recovery | Unresolved spend in cents, oldest hold age, overdue reviews and missing assignments. Verify fence, owner, escalation and next review. |
| Safety | Violations, budget anomalies, audit gaps and unauthorized effects. Isolate the affected scope immediately. |
| Telemetry | Queue depth, retries, errors and drops. Compare the signed audit to provider truth independently. |

## Performance and independent evidence

[Targets](targets.json) are fixed before the cohort. The full local runner
measures three fresh 30-minute trials at 25 operations/s over ten tenants,
a two-hour soak, a five-minute loss of provider visibility with 5,000 queued
wakes and 100 cancellations, and 100 crashes per dispatch boundary.
The mixed driver times each scenario from start to finish and separately from
its scheduled arrival. It includes local synthetic provider time. Expected
claim refusals are counted separately. Driver CPU and peak RSS are process
measurements. Inspect per-tenant raw samples and growth over time. Investigate
increasing backlog or RSS and regressions over 15% against the matched prior
build. Use `PYTHONPATH=python .venv/bin/python tests/load_release.py` for a
short diagnostic with reduced counts. Never promote those results.

The real sandbox integration uses a trusted, separately deployed qualification
service. Configure `YODEL_SANDBOX_HOST` as its HTTPS hostname,
`YODEL_SANDBOX_IDENTITY` and `YODEL_SANDBOX_ADAPTER` as approved SHA-256
references, and `YODEL_SANDBOX_TOKEN` through secret storage. Only the explicit
provider profile posts to `/v1/qualification`. The service must resolve the
candidate digest to the staged build and execute the supplied T1/T2/T3/T6
schedules using two workers and an authorized test account. Return a redacted
receipt conforming to [the validator](../tests/provider_sandbox.py). Keep
the original host journal and independent provider log under separate access
controls. Resolve any ambiguous HTTP result against the saved nonce before
retrying. Do not point this protocol at a production provider. A current
receipt is checked again during verification.

Set `YODEL_EVIDENCE` to a restricted input directory. Pin the canonical JSON
SHA-256 of the owner-reviewed `review.json` as `YODEL_REVIEW_DIGEST`. The
[review contract](../tests/reviews.py) requires an owner reference, validity
window, incident count and separate evidence references per gate. Review
references in trusted storage before pinning. Hashes alone do not authenticate
a publisher. Record actual independent effort and matched fault schedules for
both domains. Keep the blinded AP families separate from training examples.

Before evaluation, freeze `inquiry-labels.json` and `accounting-labels.json`
and their respective `YODEL_INQUIRY_COHORT` and `YODEL_ACCOUNTING_COHORT`
canonical hashes. Supply `inquiry-runs.json` and `accounting-runs.json` using
[the paired scoring contract](../tests/evaluation.py). Retain every run and
its costs, including failures and reconciliation. The independent team runs
the pinned model, deterministic handler and typed Python with Temporal on the
same schedules. Scores use integer cents and parts per million. Paired intervals
resample tasks with their repeats. Undefined cost per completion fails the gate.
The unit tests exercise arithmetic and rejection paths with invented records
that are never accepted as release evidence.

## Stop and rollback

Pause dispatch at the narrowest safe scope or globally if scope is uncertain.
Fence unused grants and retain possible transmissions and original identifiers.
Keep recovery readers available under current authority. Inspect the 11A and
AP12 audit histories with exporters off. Compare the ledger, original receipt,
provider log and index, then assign each unresolved hold to a fenced owner.
Restore snapshots only into an isolated database without mutation clients.
A stale image can show a reservation after the provider has already acted.
Preserve the additive migration and rebuild the previous locked revision for
compatible histories. Keep pinned workers for others. Repeat the trigger, both
profiles, rollback and shadow checks before a new owner decision. Production
accounting and live activation require separate authorization.
