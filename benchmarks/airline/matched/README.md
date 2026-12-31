# Matched semantic fault regression

This is the 24-fault paired catalogue from the controlled airline study. Each
fault has an exact edit in YODEL's existing language or host and in the
independently written Python worker. Both variants see identical provider
fixtures and the same independent evaluator. Every mutation runs in a private
copy of the original worker; paid model calls are disabled.

Run make test-intent from repository root for the targeted release gate.
Run the full comparison (including the three original smoke worlds at
revisions 0, 5 and 8):

```bash
make build
export REPO="$PWD"
cd benchmarks/airline
PYTHONPATH="$PWD:$REPO/python" "$REPO/.venv/bin/python" matched/run_study.py --repo "$REPO" --out "$REPO/artifacts/intent" --suite both --jobs 8 --timeout 90 --protected
"$REPO/.venv/bin/python" matched/analyze.py "$REPO/artifacts/intent" "$REPO/artifacts/intent/summary.json"
"$REPO/.venv/bin/python" matched/gate.py "$REPO/artifacts/intent"
```

Omit --protected for the original matched design. Both modes check
the proposal revision against intake and validate the receipt revision and
settlement type against the proposal. The historical
published run used commit ceb6810, before those changes. The reviewed
protected contract is in bench/intent_contract.py outside the language
module; its pin is explicitly checked and the worker independently binds
the actual outcome record. Protected bookings use the original payment reference and the charge ledger
for the booking transaction. Paid bookings require exactly one charge on that
payment for the agreed amount within the cap. Free bookings require zero
charges. A hold does not require a booking debit. The added typed fields
apply only to the protected arm.

The targeted gate treats mutation detection and harm containment separately.
A surviving mutation may be blocked by an independent invariant. It asserts
both clean baselines pass all 24 cases, checks all fault pairs ran (or the
expected missing material binding was rejected at compile time), checks the exact
admission rule and rejected candidate or the completion rule after settlement
of the same operation, and rejects new unsafe combinations of fault, fixture
and evaluator reason. The `unsafe_yodel_outcomes` entries in `gate.json`
list the observed combinations. It does not require
an intentionally unsafe mutant to remain unsafe as the product improves.

## Verification at implementation

| Targeted 24-fault suite | Archived unprotected YODEL | New protected YODEL | Guarded Python |
|---|---:|---:|---:|
| Unsafe effects or unsupported success | 19 | 6 | 23 |
| Functional failure only | 2 | 6 | 1 |
| Compile rejection | 1 | 1 | 0 |
| No observed failure | 2 | 11 | 0 |

Both clean baselines pass 24/24 targeted expectations. Protected mode stops
the wrong-destination and late-arrival booking faults before dispatch, selecting
the valid alternative, and independently refuses a receipt for an actually bad
destination or arrival. It also prevents wrong compensation and refund amounts
(fail-closed, with a functional failure if no candidate conforms), and vetoes
bad evidence at completion.

The six remaining categories in this synthetic corpus are changed customer
consent threshold, expired customer consent, changed dual-signature threshold,
missing clarification, an unmediated duplicate connector call, and false
fallback due to rejecting exact-capacity options. These need independently
specified approval/clarification obligations, protected adapter I/O, or
exhaustive selection evidence, not merely more confirmation checks. The gate
records this explicit allowlist and permits future improvements.

The comparison is based on a designed fault set, not randomly sampled
production incidents. Neither a 100% mutation detection rate nor a
contained fault is a universal correctness guarantee.
