# Independent intent and end-state validation

A policy can accidentally authorize an ineligible proposal. A receipt that
matches that proposal does not prove the original request was fulfilled. For
example, a booking can be successfully placed for the wrong destination.
Independent checks help defend against mistakes in the application policy.

The Python SDK provides an optional, deployment-owned IntentContract: a small
typed, fail-closed constraint evaluator, separate from compiled policy rules.
It vetoes proposals before ranking and again at admission, independently
rechecks those requirements and the actual receipt before a run becomes
DONE. It cannot grant permission, replace approval, establish receipt
authenticity, or make an external effect safe by itself.

## Author and pin the contract independently

An operator outside the mutable policy package defines the business contract
from the original user intent and provider record schema. The expected pin
is reviewed and retained independently. Do not derive the expected pin from
an untrusted candidate document during activation.

For examples/runner:

```python
import yodel
from yodel.intent import IntentContract, fingerprint

document = {
    "version": 1,
    "actions": {
        "runner.PlaceOrder": {
            "admit": [
                {
                    "id": "requested-item",
                    "left": "proposal.item",
                    "op": "eq",
                    "right": {"field": "request.item"},
                },
                {
                    "id": "spend-cap",
                    "left": "proposal.total",
                    "op": "le",
                    "right": {"value": "200"},
                },
            ],
            "complete": [
                {
                    "id": "actual-item",
                    "left": "receipt.item",
                    "op": "eq",
                    "right": {"field": "request.item"},
                },
                {
                    "id": "actual-cap",
                    "left": "receipt.charged",
                    "op": "le",
                    "right": {"value": "200"},
                },
                {
                    "id": "correlation",
                    "left": "receipt.operation",
                    "op": "eq",
                    "right": {"field": "operation"},
                },
            ],
        },
    },
}

# Run this in a trusted review process. Persist the result separately.
reviewed_pin = fingerprint(document)

# At runtime the expected pin should be obtained from that trusted record.
contract = IntentContract(document, reviewed_pin)
with yodel.load("examples/runner") as policy:
    runner = yodel.Runner(policy, application, store, intent=contract)
```

The confirmation requires the actual receipt to meet the requested item
and spending limit, not merely to claim the same item as the selected
proposal. An independently authenticated adapter supplies the receipt. If
the provider cannot prove a required outcome field, the configured check
must not pass.

### Contract shape

* The document has exactly version (1) and actions. All compiled action IDs
  must be covered; unknown or missing actions fail configuration.
* Each action has nonempty admit and complete lists of named predicates,
  each with at least one unconditional assertion. At least one unconditional
  completion assertion must inspect a receipt field.
* Left is a typed request.field, proposal.field, or (only at completion)
  receipt.field path, or the completion-only operation identity. Nested
  closed-record fields are supported. A missing optional field is not proof.
* Right is exactly one of {"field": "..."}, {"value": ...}, or
  {"values": [...]} for membership. Comparisons require the same nominal
  type; values follow the existing YODEL wire schema (USD and counts are
  canonical strings). Exact entity comparisons include the tenant and
  catalog. Entity-ref literals are not accepted.
* Op is eq, ne, lt, le, gt, ge, in, or not_in. Ordering is supported for
  numeric types, UTC instants and dates; USD comparisons are exact decimal
  comparisons, not floats or lexical strings.
* An optional when list of predicates forms a conjunction. Only the original
  request and admitted proposal may determine whether an assertion applies.
  A receipt cannot disable its own check. Missing, malformed or untyped
  inputs fail closed; the contract has no arbitrary code, I/O, or callbacks.
* Configuration is bounded (128 actions, 128 assertions per phase, 16 guard
  predicates per assertion, 128 membership values, and 256 KiB).

The runner checks the original request and admitted proposal again during
proof, along with the actual receipt. A false or malformed independent check
is reported with stable intent.<action>.<phase>.<rule> diagnostics (no
sensitive operand values). No new external call is made by the checker.

## Durable and hosted execution

The contract pin is persisted at intake with the original request. A second
start with the same key cannot remove or substitute it. A restarted worker
without the matching contract cannot proceed; use the original reviewed
contract or an explicitly reviewed migration. Old unpinned runs remain
compatible with unconfigured workers, not silently upgraded.

Protected records use the queue name `<module>:intent-v1:<pin>`. A store must
match that name exactly when polling. Pre-contract workers poll only the
bare module and cannot take protected work. An incompatible worker skips the
record without using retries or moving its due time. Commands, including
claim release, require the original contract. The request key, subject,
claims, operation uniqueness and PostgreSQL spending limits remain shared
across queues.

During rollout, route new protected requests to the new workers and let
older workers drain unpinned work. Keep a worker for each active pin until
all corresponding runs, handoffs and claim releases are resolved. On
rollback, stop new protected intake and retain those workers for recovery.
If testing an earlier build of this PR that stored pinned runs under the
bare module, isolate and drain those records with that build before mixing
worker versions. Do not remove pins or resubmit outstanding operations.

A final receipt that fails the independent contract is handed over with its
claims held, even when the language policy accepts it. A person can close a
non-proven effect with an explicit reason (SETTLED), but cannot turn it into
DONE. Recovery only traces the original operation.

Use the same contract with Hosted(..., intent=contract) and calculate the
reviewed deployment pin using endpoint.pin(policy, intent=contract).
For multi-action production assistants, set Deployment(..., intent=contract).
The deployment pin includes the independent contract pin, and the external
intentContract control must be accepted by the deployment reviewer.
Changing or omitting the contract changes the deployment identity. Existing
deployments without a contract keep their original pins and behavior.

Custom low-level hosts may bind checks = contract.bind(bundle, exports)
and use checks.admission(action, tenant=..., request=..., proposal=...)
before ranking and before admission. At verification call
checks.completion(action, tenant=..., request=..., proposal=..., receipt=..., operation=...).
A nonempty result is a veto. An empty result is not authorization or proof;
combine it with the native policy verdict, authentic provider observations,
current permission, transactional admission, claims, and reconciliation.
Keep the contract pin and original intent in durable state. Direct core
operations and Policy.verify alone do not automatically run a separate
SDK contract.

## Matched-fault regression gate

Run make test-intent. It runs SDK intent tests, provider-evidence
regressions, and 24 matched semantic faults against the same independent
airline fixtures and scorer. The gate checks clean controls, independent
vetoes, and unsafe categories; it distinguishes compiler rejection,
observable functional failure, unsafe behavior and safety containment.

See [airline matched faults](benchmarks/airline/matched/README.md) for the
protocol and remaining risks. This is a synthetic defensive regression
suite, not a proof of production safety or a measure of real-world rates.
