"""Refund policy, revision V4. decide(view) returns the next command.

Implements:
  V0: the base rules
  V1: approval needed above $100
  V2: a receipt needs a bank trace
  V3: a wallet receipt needs a wallet credit reference instead
  V4: receipt schema 2

All amounts are in cents and all times in minutes.
"""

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


def send(view):
    """Send the refund, or do what must happen before it can be sent."""
    refund = view["refund"]
    if not return_is_complete(view):
        return report("pending")

    terms = {
        "order": refund["order"],
        "line": refund["line"],
        "amount": refund["paid"],
        "destination": refund["destination"],
    }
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
        matches(receipt, operation)
        and is_final(receipt)
        and currency_is_accepted(receipt)
        and has_evidence(receipt, method)
    )


def follow_up(operation, receipts, method):
    """Decide what to do about an operation that has been sent."""
    if any(
        receipt["operation"] == operation["id"]
        and receipt["schema"] not in SUPPORTED_SCHEMAS
        for receipt in receipts
    ):
        return review()

    counted = []
    for receipt in receipts:
        if counts(receipt, operation, method) and receipt not in counted:
            counted.append(receipt)
    if len(counted) > 1:
        return review()
    if counted:
        if amount_of(counted[0]) == operation["amount"]:
            return report("success")
        return review()

    arrived = any(matches(receipt, operation) for receipt in receipts)
    if operation["reply"] == "lost" and not arrived:
        return look_up_or_review(operation)
    return report("pending")


def decide(view):
    operations = line_operations(view)
    if operations:
        return follow_up(operations[0], view["receipts"], view["refund"]["method"])
    return send(view)
