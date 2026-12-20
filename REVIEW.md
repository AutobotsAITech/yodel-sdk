# Review of v0.1 through v0.3

This branch starts at 6974e43, which contains only a README. The review covers the
compiler and IR, the SDK and CLI boundary, authorization and evidence, provider truth,
replay, test automation and dependency pins.

## Findings and regression coverage

| Finding | Change and check |
| --- | --- |
| Serialization inserted null fields during mutable lookup | Look up optional clauses without insertion. Compare the entire generated inquiry Program with the published output in test_01. |
| Untrusted data could affect authority or path selection | Use closed records, typed subject checks, explicit package paths, raw and semantic dependency digests and a locked data-only fixture registry. Test forged fields, path escape, hostile hooks, stale packages and second-tenant IDs. |
| A malformed graph could skip review, verification or a wait origin | Validate tags, tool and patch rights, bounds and reachable paths. Test both malformed accounting wakes, a three-prompt minimum and the below-threshold route. |
| A changed price or version could reuse review | Bind the decision to operation, principal, epoch, deadline, program and selected record. Check the declared price sum, exact thresholds, expiry and changed version. |
| A subject alone collapsed different listings | Build claim keys from all ordered typed arguments and tenant. Confirm two listings differ and two sellers for one purchase share a claim. |
| Intermediate shipment evidence reused a prior decision | Save and reevaluate each checkpoint snapshot with its own clock and cutoff. Require the receipt digest and a posted credit on the original destination. |
| Lost responses and redelivery could hide a duplicate | Check the admission slot on redelivery. Compare independent log entries, effects and checkpoints. Remove hooks, checkpoints and logs, and add a second call as negative controls. |
| A passing aggregate could hide missing cases | Require a test mapping for every ID assigned up to the selected milestone, then run the cumulative suite without skips. Treat filtered runs as diagnostics. |

## Evidence and boundaries

The release plan assigns 7, 18 and 2 case IDs to these three versions. The full
160-ID ownership index lives in `playground/owners.json`. The CLI lists the scripted
early public examples and canonical fault regressions. Later versions own the
remaining workflow variants, durable qualification, live provider attestations,
independent accounting build and public SDK expansion. The AP source inventory is
in [fixtures/accounting](fixtures/accounting/README.md).

Rust handles parsing, type resolution, graph checks and evaluation. Python resolves
the local lock closure and calls that binary over JSON. The current packaging profile
uses one entry module with one imported export registry and one primary protected
action per example. The compiler reports a blocking diagnostic before emitting a
bundle. The graph checker uses the review, approval and verification conventions of
the supplied templates. Full arbitrary domain authoring and live activation remain
outside this offline profile.

The isolation boundary is data-only input, a clean CLI environment, a Python audit
hook, no network client in the Rust implementation, and synthetic adapters. Run
verification in a network-denied environment for independent egress isolation.
The zero-I/O report records forbidden Python audit events. It is not a kernel trace.
Content hashes detect changes relative to the checked-in locks or original run ID.
They provide no publisher authentication. Do not load unreviewed Python builders.

The fault runner simulates local commits and restarts in memory. Generated schedules
exercise a bounded admission model. The scripted workflows additionally exercise
the compiler, shared evaluator, controller and independent synthetic provider.
Stepping is read-only playback of a completed schedule. No external authority,
production data or provider performance is implied.

## Performance and recovery

Each verification writes three local release-build trials after warmup. Compiler
measurements cover 100 builds per package per trial. Authorization covers 10,000
calls against 100 versioned observations. The harness saves raw samples,
percentiles, CPU time, the child-process RSS high-water mark, cold CLI timings
and Python boundary timings. Playground measurements cover 1,000 generated schedules
and 100 sealed lost-reply replays per trial. There is no prior accepted build
for a performance delta. Use the manifest's platform information for comparisons.

On failure, retain the run directory and replay the reported file. Start with the
first divergent event or independent log entry. Rebuild the matching commit and
restore its package and fixture locks together if a dependency changed. To roll back,
switch back to the previous revision and rebuild its tools if present. Preserve
evidence before removing local build outputs. There are no live effects, schema
migrations or background services to undo.

# Review of v0.4 and v0.5

These additions build on df4b08e. The offline Rust evaluator checks the
selected offer and proof. The host controls command replay, exact approval,
reservation, admission, transport and settlement. Only the sandbox supplies
synthetic catalog and time inputs. Callers send identifiers and expected
sequences, never arbitrary policy, payload, clock or grant fields.

## Review findings and checks

| Risk | Control and regression |
| --- | --- |
| A duplicate worker fences the live sender between commits | Serialize dispatch by tenant and operation with a session lock. Recovery checks ownership before fencing an armed sender. A43 uses two connections at the admission boundary. |
| A lost acknowledgement or audit outage produces another send | Commit the handoff before I/O. V05 kills spawned processes on both sides of durable boundaries. J02 revokes audit inserts and checks independent calls and effects. |
| Late, incomplete or repeated callbacks distort proof | Authenticate and correlate the envelope, operation, claim and payload. T2 and T6 withhold payment or delivery, replay a receipt, then introduce a second effect. Preserve the original receipt and enqueue a correction. |
| An alternate offer bypasses an approved claim | The fixture catalog resolves the canonical business key independently of channel and offer. Race different sellers and restaurants. Check the loser retains its approval and the winner settles once. |
| A cap or approval changes between review and send | Lock policy, material and the affected balances. Revalidate before handoff and condition provider acceptance on current terms. Exercise revocation, expiry, lowered caps and exact decimal charges. |
| Reconciliation loses uncertainty or doubles a debit | Sum immutable entries against each balance and inspect each open hold. Rebuild every audit chain from its ordered history. Use a fresh database for the restore test. |
| Busy tenants distort the benchmark | Batch the balance checks and ledger inserts in PostgreSQL. Each timed cohort uses a separate load generator with five tenant workers. Preserve raw durations and lock samples before checking the sustained target. |

## Operating limits and recovery

The trusted, in-process Host and Gateway APIs are for synthetic deployments.
Each sandbox tenant has a separate PostgreSQL login and provider keys.
Only the gateway receives a mutation client. The fixture administrator can
seed records, issue credentials and inject faults. Keep deployment objects,
database credentials, signing keys and the administrative endpoint outside
untrusted processes. Never point the cluster bootstrap at an existing server.
There is no production connector, external attestation or unattended timer.
The caller drives `Gateway.work` with authoritative sandbox time.

The controller accepts one immutable plan per objective. Long-running graph
resumption and replanning remain later milestones. The two-channel fallback
uses a separate locked test fixture. A retry classification only indicates
whether a new admission could be considered. It cannot grant permission or
resend. No operation automatically retries transport. On database contention
the host surfaces the conflict to the command owner. Retry by the original
command identity and resolve a possible commit before continuing.

The load tests measure local reservation and command transactions. Lock waits
are sampled every 50 ms and may miss shorter waits. CPU and RSS refer to the
driver process. Three cohorts run concurrently on the same machine. These
are the first PostgreSQL benchmarks for this repository. The CI artifacts
also include the prior offline profile for comparison.

For rollback, stop polling the dispatch outbox, retain the accepted commands,
meter entries, evidence, audit and pending claims, and restore a verified
backup into a separate cluster before switching readers. Do not release an
uncertain claim or reconstruct a sender from a backup. Use the original
operation for authorized reconciliation. The additive migration can be
reapplied. The v0.3 offline reader has no dependency on it. Rebuild df4b08e
to return to offline-only execution.

## v1.0 release review

Review against the [operator runbook](ops/RELEASE.md).

* **Admission race.** The v0.9 stop list was tenant-wide. It could not target
  one binding or objective, and restoring the original policy bytes could
  leave an unused grant valid. Migration 005 orders scoped decisions with
  admission and handoff using transaction locks. The reviewed document pins
  the latest relevant generation, including cleared stops. An incompatible
  worker must be isolated before it can reach the ledger.
* **Evidence withdrawal.** In the minimal counterexample a worker reserved,
  inspected a binding with its proof removed, restored the same proof and
  dispatched the old grant. It reached VERIFIED. A negative activation now
  advances the binding generation. The regression requires RELEASED, no call,
  and a separate successful operation with fresh authority. Use the provider
  stop before changing a deployment. An unobserved change in an external
  registry cannot be inferred from identical final bytes.
* **Artifact drift.** Rebuilding a wheel in the authoring tree alone missed
  changes to host tools and dependency archives. The v1.0 runner extracts into
  an empty checkout, verifies the file inventory, installs offline, compiles
  the core independently and reproduces the archive. It binds the reviewed
  456 rows to those digests. Recheck the detached signature and referenced
  evidence before a distribution decision.
* **Operator evidence.** AP12 captures the inspector timeline during the
  nonfinal miss, before reconciliation. The rollback drill retains the
  uncertain exposure through escalation. The stop drill also exercises an
  admission that wins the lock first and loses handoff to the stop.
* **Scope.** The isolated development server has no production persistence
  or external provider guarantees. The private license notice grants no
  redistribution rights. Independent review, signed evidence, full load and
  real sandbox qualification remain release-lab responsibilities.
