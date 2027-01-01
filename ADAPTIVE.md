# Adaptive SDK (opt in)

Use `yodel.adaptive.AdaptivePlanner(policy, registry)` with an existing
compiled Policy and a trusted mapping of public labels to Capability objects.
Snapshot callbacks return a single-candidate authorization snapshot or None.
Predictions are pure and only affect search. Expose only labels and paths
whose existence the recipient may learn. The chooser returns an integer.
Call `planner.propose(read_state, goal_label, choose)` after each observation.
Only consider the first label. Never dispatch a projected snapshot.
An empty search can mean missing approval, unknown effects or a search bound.
Use the regular host approval flow for pending proposals.

## Scoped restrictions

Build Context((tenant, principal, subject_id)) from trusted identity.
Call add with the authenticated, authorized issuer, UTC epoch seconds and a
reviewed mapping of canonical action IDs to permitted text fields. Each update
returns a new context. Evaluate permits with cumulative USD cents including the
proposal. All active conditions must hold alongside the compiled policy.
An expiry changes the version even without edits. Never accept serialized
contexts, issuer identities, costs or clocks from the planner.

## Single-host execution

Use one persistent SQLite file and stable (tenant, principal, subject ID)
per task. Supply a trusted cost extractor for the full liability of one
candidate, explicit fully qualified snapshot action IDs, and a locked schema.
Call Controller.add for authorized updates. Take current()[2] when starting a
review, persist it with any approval and supply that original version to
execute(op, version, fresh, gateway). Never relabel old approvals.
The host must authenticate every update and provide fresh permissions,
usage, facts and approval records. Route all task operations through this gate.
The existing trusted gateway still owns claims, provider idempotency,
evidence and base policy enforcement. Use a stable operation ID per effect.

An admission commits before gateway I/O. Later restrictions cover subsequent
admissions. Charges include uncertain outcomes and never automatically refund.
Reconcile interruptions with the original gateway operation before proceeding.
This is a local SDK adapter, separate from the production PostgreSQL worker.
Use Controller.available(snapshot) in capability builders to omit restricted candidates during search. Projected costs remain advisory.
