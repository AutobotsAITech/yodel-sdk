# Enforcing policy controls in a host

These opt-in features extend the 2.1 compiler. Existing modules keep their
original semantics unless the host selects a profile or the author adds a
clause. Old cores reject unfamiliar feature names. Pin the compiler used
for replay and keep already sent operations on their original records.

## Require independent reviewers

A named approval can say `quorum 2 distinct people exclude principal, actor`
between the optional binding and the expiry. See [the syntax](LANGUAGE.md#independent-approval-and-deployment-limits).
One person can meet two different rules. Within a rule, count their canonical
tenant identity once. Role-only answers and plan consent cannot fill these slots.

* Use the same canonical identity namespace for reviewers, principal and actor.
  Authenticate everyone outside the model. Reject service accounts for human
  review. A direct request uses its principal as actor.
* Pass `eligible(person, role, subject) -> bool` to Runner. A question has a
  rule ID and each open slot gets a separate question. The callback must
  consult a trusted directory. Runner checks it at answer and evaluation time.
  Save the selected answers as used with the claim and operation.
* With a custom host, pass `rule`, `person` and a unique `answer_id` to
  `policy.approval(result, role, at=now, ...)` after consent. The corresponding
  wire fields are `rule`, `person` and `answerId`. Supply only authenticated,
  eligible answers from this request. Do not reuse IDs or pool separate requests.
  Keep supplied declines through term changes. Store withdrawals and expiry.
* Read `result["reviewers"][rule]` for the remaining count and selected
  answer IDs. Keep IDs private. Consume only after ALLOW, atomically with
  admission. External directory changes can race a callback. Use a shared
  admission transaction or a directory lease where that race is unacceptable.

## Pin a deployment outside the project

The deployment owner pins the normalized exports and complete file map.
For example, during trusted deployment review, compute
`yodel.digest([approved_exports, files])` and record it separately. Do not
recompute the expected pin from a candidate during activation.

```python
import yodel
from yodel.summary import summary

def deploy(project, files, expected_pin):
    limits = yodel.Restrictions(files, expected_pin)
    print(summary(project, restrictions=limits))
    return yodel.load(project, restrictions=limits, strict_arithmetic=True)
```

Provide one restriction per file. Use named requirements comparing typed
proposal fields and literals with Boolean operators. The compiler rejects
empty files, unknown actions, type mismatches, unprotected writes and calls
to module functions. Each file attaches to the named action before ranking.
A requirement can only narrow eligibility. Source location and explanation
remain available. Pinned exports fix the connector bindings. Enumerate every
alias, including compensating actions, under deployment review.

Pass the same options to `yodel.activate` for sandbox graph checks. A
restricted Runner also needs `active()` returning the trusted current
semantic digest. Switch generation under the host admission lock and
refuse unsent stale work. Hold credentials outside the goal process.
An unrestricted compiler invocation can still compile the base policy.
Only admit the expected deployment digest. Reconcile outstanding sends
separately after a deployment change.

Use `policy.selection_report(snapshot)` to compare eligible indices, the
recommended index and consent status across two revisions. A new cap can
change the winner even if every remaining candidate was eligible before.
This advisory result never reserves capacity or grants dispatch.

## Host experiments for synthetic providers

`yodel.controls` supplies optional Python helpers, separate from the core
verifier and Runner. They do not automatically intercept provider calls.

* Resolve a sensitive field with `resolved(proposal, key=vendor, field="account",
  directory=trusted_accounts)` before evaluation. Authenticate the vendor
  independently. Use the resulting payload for approval and sending.
  This enforces an exact binding, without tracing arbitrary generated text.
* Use one persistent `Ledger(path)` database for all participating processes.
  After final authorization, call `reserve` with a stable operation ID, tenant,
  principal, vendor, integer USD cents, limit, rolling window, current time,
  completion deadline, approved terms digest, distinct issuers and selected
  answer IDs. Times and durations use integer milliseconds. Only a new
  reservation returns true. Replays must supply the same set of answer IDs.
  Reconcile an uncertain send without sending again.
  All writers must use the same trusted clock, limit and window. This pilot
  assumes complete history since initialization and no outside writers.
* Authenticate each issuer independently. Normalize a receipt only after
  checking provider-specific subject, amount, destination and operation
  correlation. Call `observe` with that issuer, a receipt containing stable
  `id`, `operation`, `terms`, and `confirmed`, its observation time and
  recording time. New observations must be younger than five minutes.
  Keep receipt data immutable across repeated observations.
* Poll `status` on a durable host timer. Pending reservations never age out.
  An incomplete operation becomes a deficiency at its deadline. Late
  settlement retains the overdue flag. A conflict, even after settlement,
  keeps the entire charge against the budget until investigation ends.
  Count a settled operation once in the interval (now − window, now].
  Retain unresolved exposure until manually reconciled. A missing receipt
  cannot safely release money. The pilot has no automatic release path.

Run `make test` for the engine and SDK suites. The ledger tests use temporary
SQLite databases, actual concurrent writers and reopening after a restart.
