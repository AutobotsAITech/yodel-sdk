> **Later rulings.** An independent agent wrote these notes and this reference
> from the V0 spec and tickets alone. After comparing it with the YODEL reference
> we settled the entries below, and changed the documents and code to match.
>
> - **3:** use the oldest valid approval.
> - **17:** once closed, always closed. A final receipt never loses details.
> - **28:** closed short and also reversed goes to manual review.
> - **20, 38:** kept as written here. The YODEL reference was changed.
> - **45:** a wallet credit reference also settles these refunds.

# Ambiguities in V0_SPEC.md and REVISIONS.md

Each entry gives the first revision it affects, an example, the readings
considered, and the one implemented. Unless stated, the choice carries forward.
Entries marked **[key]** can plausibly change a decision in realistic cases.

## Before sending

**1. V0. When does an approval expire?** Granted at minute 100, now is 130.
Readings: still valid at exactly 30 minutes, or not. Implemented: invalid at 30,
valid at 29. "No longer valid 30 minutes after it was granted" includes minute 30.

**2. V0. Small refund with a valid approval.** Paid $150 at V0, and a granted
approval for the exact terms exists. Readings: `approval: null` (rule 3, "send it
without asking"), or use the approval (rule 5, "if a valid approval exists, use
it"). Implemented: null. Rule 5 describes how to get an approval that rule 3 needs.

**3. V0. Several valid approvals.** a1 and a2 are both granted, unused and in date
for the same terms. Readings: oldest or newest. Implemented: the last in the list.
The documents are silent. The agent itself never asks while one is valid, so this
should appear only in hand-made views. A comparison should accept either id.

**4. V0. A waiting request followed by a declined one.** Requests: a1 requested, a2
declined. Readings: `pending` (any waiting request) or `declined` (latest wins).
Implemented: `pending`, because rule 5 tests for a waiting request first.

**5. V0. A declined request followed by a later one that expired, was used or was
revoked.** Implemented: ask again, because the latest request was not declined.

**6. V0. Granted state with `granted` null.** Implemented: not valid. Its age cannot
be checked.

## After sending, one receipt per operation

**7. V0. Does "matches the operation" in rule 11 mean the id only, or all four
names? [key]** The reply was lost, and a receipt names op1 but another
destination. Readings: (a) id only, so it arrived, report `pending`; (b) operation,
order, line and destination as in rule 7, so look it up. Implemented: (b), since
rule 7 is the only definition of naming the operation. With an accepted reply,
both give `pending`.

**8. V0. Does a non-final receipt with an unsupported schema trigger review?**
Implemented: yes, even next to a receipt that settles the refund. Rule 10 says "a
receipt for the operation", with no other condition. I match it by operation id
only, because the other fields of an unknown schema cannot be relied on. From V5
this includes a receipt that a later one with the same posting id replaced.

**9. V0. Return record missing after sending.** An operation exists and `returned`
is null. Implemented: ignored, since rule 1 is under "Before sending". Extra
operations at V5 and V6 are new sends, so rule 1 is checked again for them.

**10. V0. Operations for another line, or too many operations.** Implemented:
operations whose order or line differs from the refund are ignored. With two
operations at V0 to V4 (never produced by this agent), the oldest is followed. The
alternative is review. From V5, three or more go to review.

**11. V0. `refund.paid` or `refund.destination` changes after sending.** Implemented:
the operation as sent decides settlement and the amount still due (rules 7 and 8).
A new extra operation uses the current destination (rule 2). The approval threshold
uses the current `refund.paid`.

**12. V2. A final receipt with a wrong amount and no trace.** Sent 5000, receipt says
6000 with an empty trace. Readings: review (rule 9) or `pending`. Implemented:
`pending`, because rule 9 applies only to receipts that count. The same applies to
two receipts where only one has evidence.

**13. V2. Lost reply, matching receipt with no trace.** Implemented: `pending`, no
lookup. The receipt shows that the operation arrived.

**14. V2, V3. Operations already in progress when the rule changes.** Implemented:
the evidence rules of the running revision apply to every operation until V8. No
ticket before V8 says otherwise.

**15. V4. A currency other than USD.** Implemented: the receipt does not count, so
`pending`, not review. At V5 it also blocks a remainder, and such a refund can wait
forever.

**16. V4. The same payment reported in schema 1 and in schema 2.** Readings:
identical, or two different receipts. Implemented at V4: different, so review.
"Identical" means equal in every field. From V5 the posting id resolves this.

## V5: postings and remainder

**17. How a later receipt "updates" the earlier one. [key]** p1 arrives final for
5000, then again as not final. Readings: replace the whole receipt, or never let a
final receipt be undone. Implemented: replace it completely, including `closed`.
So if p1 said closed and its update says open, the operation is open again unless
another posting says closed. The other reading is "once closed, always closed".

**18. Scope of posting ids.** op1 and op2 both have a posting p1. Implemented: ids are
unique within one operation. `reversal` names both, which suggests this.

**19. Who can say "closed".** p1 has closed true, and p2 arrives later with closed
false. Implemented: closed if any current posting of the operation says so. Order
does not matter between different postings.

**20. "Every posting on it counts". [key]** op1 is closed, with 4000 counting and
another posting without a trace, or naming another destination. Implemented: wait
with `pending`. A posting is "on" the operation if it names its id.

**21. Full amount reached while another posting does not count yet.** 5000 of 5000
counts, and a further posting is not final. Implemented: `success`. "Settled when
the postings that count add up to its amount." It goes to review if the further
posting later counts.

**22. Remainder closed, but one of its postings does not count.** Readings: review
(closed short) or `pending`. Implemented: `pending`, the same test as for the
original. "Also closes short" suggests the same condition.

**23. Remainder approval declined.** Implemented: `declined`, by rule 5, although
part of the money was already sent.

**24. Threshold boundary for extra operations.** "The line's full refund" is read as
`refund.paid`. At exactly $100, no approval is needed for any extra operation.

**25. Receipts without a posting id.** "Every receipt has one from now on", but
receipts from before V5 may lack it. Implemented: each distinct one is its own
posting, and identical copies count once.

## V6: reversals and replacement

**26. Replacement approval declined. [key]** Paid $300, fully reversed, and the
request for the replacement is declined. Readings: `declined` (rule 5) or
`reopened`. Implemented: `reopened`. "Keep reporting reopened until the replacement
settles" is the newer and more specific rule. The same choice applies while waiting
for the approval or for a return record.

**27. "Report it as reopened and submit". [key]** decide returns one command and the
view does not hold the last reported status. Readings: report first, or act first.
Implemented: ask or submit at once, and report `reopened` whenever there is nothing
to do. When no approval is needed, the submit comes before the first `reopened`
report. Reporting first would repeat forever, as nothing in the view would change.

**28. Closed short, and also reversed. [key]** Sent 5000. Postings 3000 and 1000
count, the 3000 is reversed, and the operation is closed. Readings: (a) one extra
operation for all that is owed, 4000; (b) a remainder of 1000, then review for the
reversal; (c) review now, because it needs both a remainder and a replacement.
Implemented: (a), with `pending` as status since it was never paid in full. The
ticket says to wait until closed, which only makes sense if something follows, and
one operation can cover both.

**29. When is another operation "needed"? [key]** A replacement of 3000 is in flight
and another 2000 on op1 is reversed; or a final reversal hits op2 while op2 is still
open. Readings: review now, or when op2 has been paid or closed. Implemented: now.
No event can remove the need, and the "still open" sentence is about the original
operation only.

**30. Overpaid, then reversed.** Sent 5000, two postings of 5000 count, one is
reversed. Readings: review (gross) or `success` (net). Implemented: review. "If the
postings add up to more" has no exception for reversals.

**31. Reversal of a posting that does not count, or that has no receipt yet.**
Readings: subtract it anyway, or ignore it. Implemented: ignored until the posting
counts, because it was never added. "A posting can be reversed after it settles."

**32. Several final reversals of one posting.** Implemented: the first final one
counts, at its own amount, since a posting "can be reversed only once". The amount
is not compared with the posting's amount.

**33. Reopened for a refund that was completed with a remainder.** op1 paid 3000 and
closed, op2 paid 2000, then a posting is reversed. Implemented: review without
reporting `reopened`, because the line would need a third operation.

## V7: unknown amounts

**34. "Keep reporting as before and look the operation up again". [key]** Only one
command is possible per call. Implemented: return the lookup at once, up to three.
No report is sent in between, so the previous status stands.

**35. Known total already correct, plus an unknown posting. [key]** Sent 5000, p1
counts for 5000, p2 is unknown. Readings: `success` (V5: the postings that count add
up) or lookup. Implemented: lookup, then review with confirmed 5000. The ticket sets
no exception, and p2 may be an overpayment. For the same reason, an unknown posting
delays a replacement.

**36. Unknown amount on a receipt that could not count anyway. [key]** The posting is
not final, has no trace, or names another destination. Readings: wait as before, or
look it up. Implemented: look it up. The ticket names only the unknown amount.

**37. A known amount becomes unknown.** p1 counted for 2000, then a later receipt for
p1 has unknownAmount. Implemented: the amount is unknown now and is left out of
`confirmed`. This follows entry 17. The other reading keeps 2000 as confirmed.

**38. Which reviews carry `confirmed`? [key]** Implemented: only when an amount is
still unknown after three lookups. It is then set even if another reason for review
exists, such as overpayment or an unsupported schema, except a missing policy at V8.
A lost operation with no receipt after three lookups gives a plain review. If
lookups remain and there is another reason for review, it is a plain review now. A
confirmed amount of zero is included as 0.

**39. What `confirmed` holds.** Implemented: postings that count, over both
operations, minus final reversals of those postings (entry 31).

## V8: migration

**40. Do old requests that are waiting or declined still matter? [key]** A policy 7
request for the same terms is waiting, or was declined. Readings: (a) only grants
are cancelled; (b) every request from an earlier policy is ignored. Implemented:
(b), so ask again. The documents call the whole request record an approval. Reading
(a) would leave a refund waiting for an answer that could not be used.

**41. Approval with a null policy.** Implemented: ignored. It cannot be shown to be
from the current policy.

**42. Approvals for extra operations. [key]** op1 was sent at policy 5 and an
unused approval for its remainder was granted at policy 5. Implemented: ask again.
A remainder or replacement not yet submitted is "a refund not yet sent".

**43. What "evidence rules" covers. [key]** op1 was sent under policy 0 and gets a
schema 2 receipt, or two postings. Readings: all of the old policy (then schema 2
goes to review, and two receipts go to review), or only which receipts have enough
evidence. Implemented: only the trace and wallet credit requirement. Schema 2,
posting totals, remainders, reversals and lookups follow today's rules.

**44. USD for policies 0 and 1. [key]** op1 was sent under policy 0, and a settled
schema 2 receipt is in EUR. Readings: it counts ("needed only a final receipt"), or
not. Implemented: it does not count. USD is part of how V4 defines a schema 2
receipt, and its value is otherwise not an amount in this refund's currency.

**45. Wallet operation sent under policy 2. [key]** V3 says wallets never get a bank
trace, and V8 requires one for policy 2 with every method. Implemented literally:
the refund stays `pending`, possibly forever, and a wallet credit reference does not
help. This looks like a problem in the policy itself. Someone should confirm it.

**46. Missing policy.** Implemented: review as soon as any operation of the line has
no policy, even if it would otherwise be settled. It is a plain review, because
which receipts count is not known, so neither is `confirmed`.

**47. Extra operations mix policies.** op1 at policy 0, op2 at policy 8. Implemented:
each is judged by its own recorded policy.

## Not handled

A refund with `paid` equal to 0 is not discussed. From V5, once an operation of 0 is
sent, it reports `success` with no receipt, as an empty sum is 0. V0 to V4 wait for
a receipt.
