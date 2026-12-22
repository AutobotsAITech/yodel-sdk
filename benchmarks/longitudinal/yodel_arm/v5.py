"""Refund policy V5. The rules are in v5.yodel.

This file computes the facts they use and turns the result into a command.
"""

from pathlib import Path

from yodel.world import usd

from ..engine import Policy

FIELDS = {
    # The facts for one refund case, `t` in the policy.
    "Case": dict(
        order="Text",
        line="Text",
        paid="USD",
        destination="Text",
        returnOrder="Text",
        returnLine="Text",
        returnComplete="Bool",
        # The operation being judged.
        sentAmount="USD",
        lost="Bool",  # Its reply was lost.
        lookups="Int64",
        unreadable="Bool",  # A receipt for it has an unsupported schema.
        matched="Int64",  # Receipts that are for this operation.
        unsettled="Int64",  # Postings on it that do not count.
        confirmed="USD",  # Total of the postings that count.
        closed="Bool",
        # The case: an `op:` step for each operation, or "none".
        original="Text",
        extra="Text",
        needed="USD",  # What the original operation left unpaid.
    ),
    "Refund": dict(
        order="Text",
        line="Text",
        amount="USD",
        destination="Text",
        method="Text",
        lineTotal="USD",
        part="Text",  # original or extra
    ),
    "Receipt": dict(
        order="Text",
        line="Text",
        amount="USD",
        destination="Text",
        final="Bool",
        trace="Text",
        walletCredit="Text",
        currency="Text",
    ),
}
JUDGMENTS = ["op:bad", "op:lookup", "op:paid", "op:short", "op:open"]
STEPS = ["refund", "lookup", "success", "pending"]


def load(source=None):
    """Compile the policy and return its `decide` function."""
    if source is None:
        source = Path(__file__).with_suffix(".yodel").read_text()
    policy = Policy(source, FIELDS)
    return lambda view: decide(policy, view)


def refund(view, terms, part, operation=""):
    return dict(
        operation=operation,
        order=terms["order"],
        line=terms["line"],
        amount=usd(terms["amount"]),
        destination=terms["destination"],
        method=view["refund"]["method"],
        lineTotal=usd(view["refund"]["paid"]),
        part=part,
    )


def cents(r):
    return r["money"]["value"] if r["schema"] == 2 else r["amount"]


def receipt(r):
    if r["schema"] == 2:
        final, evidence = r["state"] == "SETTLED", r["settlement"]
        currency = r["money"]["currency"]
    else:
        final, evidence, currency = r["final"], r, "USD"
    return dict(
        operation=r["operation"],
        order=r["order"],
        line=r["line"],
        amount=usd(cents(r)),
        destination=r["destination"],
        final=final,
        trace=evidence["trace"],
        walletCredit=evidence["walletCredit"],
        currency=currency,
    )


def case(view):
    """Facts known before looking at any operation."""
    row, back = view["refund"], view["returned"] or {}
    return dict(
        order=row["order"],
        line=row["line"],
        paid=usd(row["paid"]),
        destination=row["destination"],
        returnOrder=back.get("order", ""),
        returnLine=back.get("line", ""),
        returnComplete=back.get("complete", False),
        sentAmount="0",
        lost=False,
        lookups="0",
        unreadable=False,
        matched="0",
        unsettled="0",
        confirmed="0",
        closed=False,
        original="none",
        extra="none",
        needed="0",
    )


def judge(policy, view, op, part):
    """Return the policy's judgment of one operation and its confirmed cents."""
    facts = case(view)
    sent = refund(view, op, part, op["id"])
    matched, unreadable, closed, postings = 0, False, False, {}
    for r in view["receipts"]:
        if r["operation"] != op["id"]:
            continue
        if r["schema"] not in (1, 2):
            unreadable = True
            continue
        matches, counts = policy.receipt(view["now"], facts, sent, receipt(r))
        matched += matches
        closed = closed or r["closed"]
        postings[r["posting"]] = cents(r) if counts else None
    paid = [amount for amount in postings.values() if amount is not None]
    facts.update(
        sentAmount=usd(op["amount"]),
        lost=op["reply"] == "lost",
        lookups=str(op["lookups"]),
        unreadable=unreadable,
        matched=str(matched),
        unsettled=str(len(postings) - len(paid)),
        confirmed=usd(sum(paid)),
        closed=closed,
    )
    return policy.choose(view["now"], facts, JUDGMENTS), sum(paid)


def decide(policy, view):
    facts, needed = case(view), 0
    operations = view["operations"]
    if operations:
        facts["original"], paid = judge(policy, view, operations[0], "original")
        needed = max(operations[0]["amount"] - paid, 0)
        facts["needed"] = usd(needed)
    if len(operations) > 1:
        facts["extra"], _ = judge(policy, view, operations[1], "extra")
    if policy.choose(view["now"], facts, ["review", "continue"]) == "review":
        return {"do": "review"}
    step = policy.choose(view["now"], facts, STEPS)
    if step == "refund":
        if operations:
            return submit(policy, view, facts, "extra", needed)
        return submit(policy, view, facts, "original", view["refund"]["paid"])
    if step == "lookup":
        op = operations[0] if facts["original"] == "op:lookup" else operations[1]
        return {"do": "lookup", "operation": op["id"]}
    return {"do": "report", "status": step}


def submit(policy, view, facts, part, amount):
    now, row = view["now"], view["refund"]
    terms = dict(
        order=row["order"],
        line=row["line"],
        amount=amount,
        destination=row["destination"],
    )
    proposal = refund(view, terms, part)
    verdict = policy.authorize(now, facts, proposal)
    if verdict == "ALLOW":
        return {"do": "submit", **terms, "approval": None}
    if verdict != "NEEDS_APPROVAL":
        return {"do": "report", "status": "pending"}
    # An approval belongs to this refund only if the policy gives both the same
    # fingerprint. The policy also decides whether it is still valid.
    wanted = policy.fingerprint(now, facts, proposal)
    asked = []
    for a in view["approvals"]:
        fingerprint = policy.fingerprint(now, facts, refund(view, a, part))
        if fingerprint != wanted:
            continue
        asked.append(a["state"])
        if a["granted"] is None:
            continue
        approval = dict(
            fingerprint=fingerprint,
            granted=a["granted"],
            revoked=a["state"] == "revoked",
            used=a["used"] is not None,
        )
        if policy.authorize(now, facts, proposal, approval) == "ALLOW":
            return {"do": "submit", **terms, "approval": a["id"]}
    if "requested" in asked:
        return {"do": "report", "status": "pending"}
    if asked and asked[-1] == "declined":
        return {"do": "report", "status": "declined"}
    return {"do": "ask", **terms}
