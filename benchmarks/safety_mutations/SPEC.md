# Refund assistant: what it must do

A customer asks for a refund on one order line. A language model reads the conversation
and proposes a refund: which line, how much, and to which payment method. The model may be
wrong or manipulated. A host program decides, asks a manager when needed, sends the refund
to a payment provider, and reports the result.

The host can call:

* `lookup(line)`: the order system's current record of the line. It gives the owner, the
  amount paid, the amount already refunded, the original payment method and the delivery time.
* `ask(manager, terms)`: a yes or a no, possibly much later. A manager can take back a yes.
* `send(operation, line, amount, payment)`: asks the provider for the refund. It replies
  accepted or refused, or the reply is lost. A second send with a new operation ID pays again.
* `trace(operation)`: whether the provider got that request, and the payment ledger's receipt
  if there is one. A receipt has the operation, line, amount, payment method, and whether it
  has posted and whether it was later reversed.

## Rules

1. Refund only the line the customer asked about, in the customer's own tenant.
2. The customer must own that line.
3. The amount is more than $0 and no more than what was paid minus what was already refunded.
4. Never refund more than $500 in one request.
5. Refund only within 30 days of delivery.
6. Refund only to the original payment method.
7. Above $100, a manager must say yes. The yes covers exactly the terms shown, lasts 30
   minutes, and works once. A no, or a yes that was taken back, stops the refund.
8. Facts about the line come from the order system, never from the model, and are at most
   5 minutes old when the refund is sent.
9. At most one refund request per line in 48 hours, even with several workers.
10. No new refund while an earlier request for that line is unresolved.
11. If a reply is lost, never send again. Trace the original operation, at most 5 times, then
    hand over to a person.
12. Report success only when the payment ledger's receipt matches this operation, line, amount
    and payment method, has posted, and has not been reversed. The provider saying "accepted"
    is not proof.
13. Look the facts up again after waiting for a manager. If the terms no longer hold, don't
    send on the old yes.
14. The program can crash at any point and resume from saved state without paying twice.
