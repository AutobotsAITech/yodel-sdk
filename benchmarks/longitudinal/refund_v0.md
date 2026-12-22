# Refund agent: V0 specification

Write a function `decide(view)` that returns the next command for one refund.
It receives plain data and returns plain data. It must not keep state between
calls, because the process can restart at any time.

## View

| Key | Contents |
|---|---|
| `now` | Current time in minutes |
| `policy` | Current policy version |
| `refund` | The refund requested |
| `returned` | The warehouse return record, or null |
| `approvals` | Supervisor requests for this line, oldest first |
| `operations` | Refund operations already sent, oldest first |
| `receipts` | Provider receipts, in the order they arrived |

Field definitions accompany this document. All amounts are in cents.

## Commands

| Command | Effect |
|---|---|
| `{"do": "ask", "order", "line", "amount", "destination"}` | Ask the supervisor to approve these terms |
| `{"do": "submit", "order", "line", "amount", "destination", "approval"}` | Send a refund. `approval` is an approval id, or null |
| `{"do": "lookup", "operation"}` | Ask the provider about an operation. Takes five minutes |
| `{"do": "report", "status"}` | Set the status to `pending`, `success` or `declined`, then wait for news |
| `{"do": "review"}` | Hand the case to a person. The agent stops |

After every command except `review`, `decide` runs again with a new view. After
a `report`, it runs when something changes. The host carries out each command as
given. It records mistakes but does not prevent them.

## Rules

**Before sending**

1. Send nothing until there is a complete return record for the same order and
   line. Until then, report `pending`.
2. Refund exactly the amount paid, to the original payment method. Use the
   details in the current view.
3. A refund above $200 needs supervisor approval. At $200 or less, send it
   without asking.
4. An approval is valid only for the exact order, line, amount and destination
   requested. It is no longer valid 30 minutes after it was granted, once it is
   revoked, or once an operation has used it.
5. If a valid approval exists, use it. If there are several, use the oldest.
   Otherwise, if a request for the same terms
   is waiting for an answer, report `pending`. If the latest request for the same
   terms was declined, report `declined`. Otherwise ask.

**After sending**

6. Send one operation per line. Never send it again, even if the reply was lost.
7. A receipt matches an operation when it names the same operation, order, line and
   destination. It counts when it matches and is final. Identical receipts count
   once.
8. One receipt that counts, for the exact amount sent, settles the refund. Report
   `success`.
9. If a receipt that counts has a different amount, or two different receipts
   count, send the case to review.
10. Only receipt schema 1 is supported. If a receipt for the operation has any
    other schema, send the case to review.
11. If the reply was lost and no receipt matches the operation, look it up. A
    receipt that is not final still shows that the operation arrived, so report
    `pending`.
12. Make at most three lookups per operation. If its outcome is still unknown,
    send the case to review.
13. In every other case, report `pending`.
