"""Refund policy, revision V8. decide(view) returns the next command.

Implements:
  V0: the base rules
  V1: approval needed above $100
  V2: a receipt needs a bank trace
  V3: a wallet receipt needs a wallet credit reference instead
  V4: receipt schema 2
  V5: several postings per operation, and one remainder operation
  V6: reversals, and one replacement operation
  V7: postings whose amount is unknown
  V8: refunds in progress move to the current policy

All amounts are in cents and all times in minutes.
"""

from dataclasses import dataclass

APPROVAL_THRESHOLD = 10_000  # a refund above this needs approval
APPROVAL_LIFETIME = 30  # an approval is dead once it is this old
MAX_LOOKUPS = 3  # per operation
SUPPORTED_SCHEMAS = (1, 2)


def report(status):
    return {"do": "report", "status": status}


def review(confirmed=None):
    command = {"do": "review"}
    if confirmed is not None:
        command["confirmed"] = confirmed
    return command


def look_up_or_review(operation):
    if operation["lookups"] < MAX_LOOKUPS:
        return {"do": "lookup", "operation": operation["id"]}
    return review()


def return_is_complete(view):
    refund, returned = view["refund"], view["returned"]
    return (
        returned is not None
        and returned["order"] == refund["order"]
        and returned["line"] == refund["line"]
        and bool(returned["complete"])
    )


def is_valid(approval, now):
    """Terms are checked separately, in send()."""
    return (
        approval["state"] == "granted"
        and approval["granted"] is not None
        and now - approval["granted"] < APPROVAL_LIFETIME
        and approval["used"] is None
    )


def counts_today(approval, current_policy):
    """A request made under an earlier (or unknown) policy is ignored entirely."""
    policy = approval.get("policy")
    return policy is not None and policy >= current_policy


def send(view, amount, waiting="pending"):
    """Send `amount`, or do what must happen before it can be sent.

    `waiting` is the status to report while nothing can be sent. A reopened
    refund stays reopened until its replacement settles, even if the
    supervisor declines the replacement.
    """
    refund = view["refund"]
    if not return_is_complete(view):
        return report(waiting)

    terms = {
        "order": refund["order"],
        "line": refund["line"],
        "amount": amount,
        "destination": refund["destination"],
    }
    # The threshold applies to the line's full refund, not to this amount.
    if refund["paid"] <= APPROVAL_THRESHOLD:
        return {"do": "submit", **terms, "approval": None}

    same_terms = [
        approval
        for approval in view["approvals"]
        if all(approval[key] == value for key, value in terms.items())
        and counts_today(approval, view["policy"])
    ]
    valid = [a for a in same_terms if is_valid(a, view["now"])]
    if valid:
        return {"do": "submit", **terms, "approval": valid[0]["id"]}
    if any(a["state"] == "requested" for a in same_terms):
        return report(waiting)
    if same_terms and same_terms[-1]["state"] == "declined":
        return report("declined" if waiting == "pending" else waiting)
    return {"do": "ask", **terms}


def line_operations(view):
    refund = view["refund"]
    return [
        operation
        for operation in view["operations"]
        if operation["order"] == refund["order"] and operation["line"] == refund["line"]
    ]


def matches(receipt, operation):
    """True when the receipt names exactly the operation that was sent."""
    return (
        receipt["operation"] == operation["id"]
        and receipt["order"] == operation["order"]
        and receipt["line"] == operation["line"]
        and receipt["destination"] == operation["destination"]
    )


def is_final(receipt):
    if receipt["schema"] == 2:
        return receipt["state"] == "SETTLED"
    return bool(receipt["final"])


def amount_of(receipt):
    if receipt["schema"] == 2:
        return receipt["money"]["value"]
    return receipt["amount"]


def currency_is_accepted(receipt):
    """Schema 1 has no currency. Schema 2 must be in USD."""
    return receipt["schema"] != 2 or receipt["money"]["currency"] == "USD"


def has_evidence(receipt, method, policy):
    """Apply the evidence rule of the policy the operation was sent under."""
    if policy <= 1:
        return True  # a final receipt was enough
    source = (receipt.get("settlement") or {}) if receipt["schema"] == 2 else receipt
    if policy == 2:
        # Any method needed a trace, but wallets never get one.
        credit = method == "wallet" and source.get("walletCredit")
        return bool(source.get("trace") or credit)
    key = "walletCredit" if method == "wallet" else "trace"
    return bool(source.get(key))


def counts(receipt, operation, method):
    return (
        receipt["schema"] in SUPPORTED_SCHEMAS
        and matches(receipt, operation)
        and is_final(receipt)
        and not receipt.get("unknownAmount")
        and currency_is_accepted(receipt)
        and has_evidence(receipt, method, operation["policy"])
    )


@dataclass(frozen=True)
class Evidence:
    """What the receipts say about one operation."""

    paid: int  # total of the postings that count
    reversed: int  # total of the final reversals of those postings
    complete: bool  # closed by the provider, and every posting counts
    arrived: bool  # some receipt matches the operation
    unsupported: bool  # some receipt has an unsupported schema
    unknown: bool  # some posting has an unknown amount

    @property
    def net(self):
        return self.paid - self.reversed


def latest_postings(receipts):
    """Keep the last receipt of each posting.

    A receipt from before postings had ids stands for itself, and identical
    copies of it count once.
    """
    latest = {}
    for receipt in receipts:
        posting = receipt.get("posting")
        key = repr(sorted(receipt.items())) if posting is None else (posting,)
        latest[key] = receipt
    return list(latest.values())


def total_reversed(reversals, operation, postings):
    """Add up the final reversals of these postings, at most one for each."""
    amounts: dict[str, int] = {}
    for reversal in reversals:
        if (
            reversal["final"]
            and reversal["operation"] == operation["id"]
            and reversal["posting"] in postings
        ):
            amounts.setdefault(reversal["posting"], reversal["amount"])
    return sum(amounts.values())


def assess(operation, view):
    method = view["refund"]["method"]
    receipts = [r for r in view["receipts"] if r["operation"] == operation["id"]]
    postings = latest_postings(receipts)
    counted = [r for r in postings if counts(r, operation, method)]
    return Evidence(
        paid=sum(amount_of(r) for r in counted),
        reversed=total_reversed(
            view["reversals"], operation, {r.get("posting") for r in counted}
        ),
        complete=any(r.get("closed") for r in receipts)
        and len(counted) == len(postings),
        arrived=any(matches(r, operation) for r in receipts),
        unsupported=any(r["schema"] not in SUPPORTED_SCHEMAS for r in receipts),
        unknown=any(
            r["schema"] in SUPPORTED_SCHEMAS and r.get("unknownAmount")
            for r in postings
        ),
    )


def decide(view):
    operations = line_operations(view)
    if not operations:
        return send(view, view["refund"]["paid"])
    if len(operations) > 2:
        return review()  # only an original and one extra operation are allowed
    if any(operation.get("policy") is None for operation in operations):
        return review()

    evidence = [assess(operation, view) for operation in operations]
    sent = list(zip(operations, evidence))
    original = evidence[0]
    due = operations[0]["amount"]
    net = sum(found.net for found in evidence)

    if any(found.unknown and op["lookups"] >= MAX_LOOKUPS for op, found in sent):
        return review(confirmed=net)
    if any(found.unsupported for found in evidence):
        return review()
    if net > due or any(found.paid > op["amount"] for op, found in sent):
        return review()

    paid_in_full = original.paid == due
    original_is_done = paid_in_full or original.complete
    if original_is_done and not paid_in_full and original.reversed:
        return review()  # it would need both a remainder and a replacement
    if len(operations) == 2:
        extra, extra_evidence = sent[1]
        uncovered = original_is_done and original.net + extra["amount"] < due
        if uncovered or extra_evidence.reversed:
            return review()  # the line would need another operation

    for operation, found in sent:
        if found.unknown:
            return look_up_or_review(operation)
    if net == due:
        return report("success")

    for operation, found in sent:
        if operation["reply"] == "lost" and not found.arrived:
            return look_up_or_review(operation)

    # Once paid in full, a refund that is not settled now must have been reversed.
    status = "reopened" if paid_in_full else "pending"
    if len(operations) == 2:
        if extra_evidence.complete:
            return review()  # the extra operation closed short
        return report(status)
    if original_is_done:
        return send(view, due - net, waiting=status)
    return report(status)
