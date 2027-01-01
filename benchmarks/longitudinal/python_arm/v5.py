"""Refund policy, revision V5. decide(view) returns the next command.

Implements:
  V0: the base rules
  V1: approval needed above $100
  V2: a receipt needs a bank trace
  V3: a wallet receipt needs a wallet credit reference instead
  V4: receipt schema 2
  V5: several postings per operation, and one remainder operation

All amounts are in cents and all times in minutes.
"""

from dataclasses import dataclass

APPROVAL_THRESHOLD = 10_000  # a refund above this needs approval
APPROVAL_LIFETIME = 30  # an approval is dead once it is this old
MAX_LOOKUPS = 3  # per operation
SUPPORTED_SCHEMAS = (1, 2)


def report(status):
    return {"do": "report", "status": status}


def review():
    return {"do": "review"}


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


def send(view, amount):
    """Send `amount`, or do what must happen before it can be sent."""
    refund = view["refund"]
    if not return_is_complete(view):
        return report("pending")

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
    ]
    valid = [a for a in same_terms if is_valid(a, view["now"])]
    if valid:
        return {"do": "submit", **terms, "approval": valid[0]["id"]}
    if any(a["state"] == "requested" for a in same_terms):
        return report("pending")
    if same_terms and same_terms[-1]["state"] == "declined":
        return report("declined")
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


def has_evidence(receipt, method):
    """A wallet refund needs a wallet credit reference, any other a bank trace."""
    source = (receipt.get("settlement") or {}) if receipt["schema"] == 2 else receipt
    key = "walletCredit" if method == "wallet" else "trace"
    return bool(source.get(key))


def counts(receipt, operation, method):
    return (
        receipt["schema"] in SUPPORTED_SCHEMAS
        and matches(receipt, operation)
        and is_final(receipt)
        and currency_is_accepted(receipt)
        and has_evidence(receipt, method)
    )


@dataclass(frozen=True)
class Evidence:
    """What the receipts say about one operation."""

    paid: int  # total of the postings that count
    complete: bool  # closed by the provider, and every posting counts
    arrived: bool  # some receipt matches the operation
    unsupported: bool  # some receipt has an unsupported schema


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


def assess(operation, view):
    method = view["refund"]["method"]
    receipts = [r for r in view["receipts"] if r["operation"] == operation["id"]]
    postings = latest_postings(receipts)
    counted = [r for r in postings if counts(r, operation, method)]
    return Evidence(
        paid=sum(amount_of(r) for r in counted),
        complete=any(r.get("closed") for r in receipts)
        and len(counted) == len(postings),
        arrived=any(matches(r, operation) for r in receipts),
        unsupported=any(r["schema"] not in SUPPORTED_SCHEMAS for r in receipts),
    )


def decide(view):
    operations = line_operations(view)
    if not operations:
        return send(view, view["refund"]["paid"])
    if len(operations) > 2:
        return review()  # only an original and one remainder are allowed

    evidence = [assess(operation, view) for operation in operations]
    sent = list(zip(operations, evidence))
    due = operations[0]["amount"]
    paid = sum(found.paid for found in evidence)

    if any(found.unsupported for found in evidence):
        return review()
    if paid > due or any(found.paid > op["amount"] for op, found in sent):
        return review()
    if paid == due:
        return report("success")

    for operation, found in sent:
        if operation["reply"] == "lost" and not found.arrived:
            return look_up_or_review(operation)

    if not evidence[-1].complete:
        return report("pending")
    if len(operations) == 2:
        return review()  # the remainder closed short too
    return send(view, due - paid)
