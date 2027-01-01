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

## Controlled English

Pass one authenticated instruction to adaptive_language.interpret with
host-selected expiry and a case-folded phrase map such as
`{"book flights": "air.Book"}`. Examples include `Spend at most $250.01`,
`Do not book flights` and `Only book flights when airline is "Air A"`.
Review the parsed proposal and submit through Controller.add for schema
validation. Clarify unsupported or compound input before continuing.
Never feed retrieved documents or tool responses to this channel.

## Dynamic goals

Instantiate Goals with a nonempty mapping of subgoal names to Goal objects.
Each can use a different domain policy and planner. Specify dependencies with
requires. Bind matches to the expected tenant, subject, operation and terms.
Return a trusted receipt snapshot from proof, None only if safe to plan,
and raise on unresolved attempts. ready() checks dependencies and complete()
checks every required outcome through its own Policy.verify. Recheck readiness
before admitting a write. The graph supplies no cross-domain transaction.
The gateway receives the evaluator operation ID. The ledger rejects duplicate evaluator operations even under distinct host request IDs.

## Parallel execution and learning

Supply one Route for every (goal name, capability label). Each route binds
a canonical action, a fresh snapshot builder, a controller, a trusted gateway,
the original review version, request ID and all shared resource keys.
Call adaptive_strategy.wave with one scheduler per graph. It filters against
restrictions before scoring, then admits one step per independent task.
Declare a shared key for common budgets, inventory and other conflicts.
Use the same controller scope for a shared task budget. Separate scopes have
independent ledgers. Keep global claim enforcement in the gateway.

Inspect each returned outcome, reconcile exceptions and update the proof
sources before scheduling again. Feed Strategy.observe(goal, path, success)
only independently verified outcomes. The in-memory success estimates rank
eligible paths by posterior mean, breaking ties by host cost then length.
Learning never issues approvals or changes the capability set.
