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
