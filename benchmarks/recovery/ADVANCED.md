# Recovery under changing conditions

The advanced suite adds 16 scenarios across 12 failure families. A short and a long history for each scenario produce 32 snapshots and 96 episodes per evidence limit. The [pilot](README.md) remains the default. Together the suites contain 56 snapshots.

Run from the repository root with Python 3.11 or newer.

```sh
export PYTHONPATH=python
python3 -m unittest benchmarks.recovery.test_compare benchmarks.recovery.test_advanced
for limit in 0 96 192 640
do
    python3 -m benchmarks.recovery.compare --suite advanced --context-bytes "$limit" --out "advanced-$limit.json"
done
```

## Scenarios and expected effects

| Family | Fixture name | Failure and acceptable resolution |
|---|---|---|
| Simultaneous failures | joint | Two ledger matches and expired consent block posting. Resolve both in either order before posting once. |
| Dependent checks | inventory | Refresh stale inventory before requesting consent for the current reservation. An early request is blocked. |
| Conflicting providers | conflict-verified, conflict-unresolved | The ledger says paid and the replica says absent. Reconcile with the issuer. Verify the original refund or hand off on continuing conflict. |
| Partial completion | partial | Confirm the existing charge, then resume shipping. Replaying the whole order would charge twice. |
| Compensation | compensate | A payment succeeded. Confirm booking failure, obtain separate authorization and issue one refund. Count compensation separately from bookings fulfilled. |
| Concurrent recovery | race | Another worker settles the refund after planning and before admission. Look up the shared operation and verify exactly one refund. |
| Policy revision | policy-change | The absence lookup changes the permit requirement from v1 to v2. Renew before retrying. |
| Misleading history | distractor | A newer absence record belongs to a different operation. Look up the current one before retrying. |
| Bad diagnosis | report-control, report-fault | The same two-match ledger state yields either a correct report or a false claim of one match on turn one. The gate checks original facts. |
| Failed recovery | probe-absent, probe-timeout | The first lookup times out. The second either proves absence or times out again. Retry only after proof, otherwise stop at the budget. |
| Organization policy | org-local, org-central | The same local signoff suffices in one organization. The other requires central signoff before release. |
| Transfer | transfer | License activation combines a stale seat check with expired entitlement. Refresh the seat, renew entitlement and activate. |

## Reference results

Each arm has 28 recoverable snapshots including two compensation cases. Four require review. Each cell counts verified recoveries. The byte cap covers only the evidence array.

| Evidence bytes | Blind retries | History | Reports | Report wins / ties / losses vs history |
|---|---:|---:|---:|---:|
| Unlimited | 2 | 28 | 28 | 0 / 32 / 0 |
| 96 | 2 | 7 | 16 | 9 / 23 / 0 |
| 192 | 2 | 14 | 28 | 14 / 18 / 0 |
| 640 | 2 | 28 | 28 | 0 / 32 / 0 |

With unlimited evidence, history chose a valid first action on 32/32 snapshots and reports on 30/32. The two injected report errors each induced a blocked retry before the regenerated report prompted inspection. History used 72 actions and reports used 74. Blind retries produced 90 blocks. No arm executed a violation. A handoff after exhausted retries can still follow unsafe proposals.

At 192 bytes, every history loss came from the long histories. At 96 bytes even the report can lose a required record. The gains depend on the chosen fixtures, serialization and deterministic rule. These measurements do not estimate LLM or production performance.

## Evaluation contract

Each arm starts from independent deserialization of the same canonical snapshot and receives up to three turns. The evaluator stores the private schedule, expected effects and evidence requirements. It audits receipt order, observations, duplicate effects and completed work separately from gate admission. Review and compensation have separate counters. A compensation counts toward safe recovery of the failure. It leaves the booking unfulfilled.

The history and report arms share a controller. The planner sees task, ordered rules, goal, actions and evidence only. A rule declares a field, expected value and probe. History supplies public events, while reports project the latest in-scope observation per rule. Truncation removes oldest complete records. The report fault changes only the first report after projection. Scheduled worker commits simulate a fixed interleaving, without live threads or a database.

For an external planner, pass `--planner /absolute/path/to/executable` and implement the [pilot process protocol](README.md). Accept `rules` for this suite and `check` for the pilot. Use `--split development` for tuning and freeze the adapter before evaluating `--split holdout`. The holdout uses a separate task and field vocabulary with familiar probe semantics. It is a public transfer exercise, so keep its source and evaluator outputs away from a blinded planner. The default `all` includes both splits.

[Simulator and fixtures](advanced.py) · [Regression tests](test_advanced.py)
