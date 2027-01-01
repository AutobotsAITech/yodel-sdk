"""Refund policy V4. The rules are in v4.yodel.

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
        sent="Bool",  # An operation exists.
        sentAmount="USD",
        lost="Bool",  # Its reply was lost.
        lookups="Int64",
        unreadable="Bool",  # A receipt for it has an unsupported schema.
        matched="Int64",  # Different receipts that are for this operation.
        counted="Int64",  # Those that also count.
        confirmed="USD",  # Total of the receipts that count.
    ),
    "Refund": dict(
        order="Text", line="Text", amount="USD", destination="Text", method="Text"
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
STEPS = ["refund", "review", "success", "lookup", "pending"]


def load(source=None):
    """Compile the policy and return its `decide` function."""
    if source is None:
        source = Path(__file__).with_suffix(".yodel").read_text()
    policy = Policy(source, FIELDS)
    return lambda view: decide(policy, view)


def refund(terms, method, operation=""):
    return dict(
        operation=operation,
        order=terms["order"],
        line=terms["line"],
        amount=usd(terms["amount"]),
        destination=terms["destination"],
        method=method,
    )


def case(view):
    """Facts known before looking at any receipt."""
    row, back = view["refund"], view["returned"] or {}
    op = view["operations"][0] if view["operations"] else None
    return dict(
        order=row["order"],
        line=row["line"],
        paid=usd(row["paid"]),
        destination=row["destination"],
        returnOrder=back.get("order", ""),
        returnLine=back.get("line", ""),
        returnComplete=back.get("complete", False),
        sent=op is not None,
        sentAmount=usd(op["amount"] if op else 0),
        lost=op is not None and op["reply"] == "lost",
        lookups=str(op["lookups"] if op else 0),
        unreadable=False,
        matched="0",
        counted="0",
        confirmed="0",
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


def add_receipts(policy, view, facts):
    op = view["operations"][0]
    sent = refund(op, view["refund"]["method"], op["id"])
    seen, matched, counted, confirmed = [], 0, 0, 0
    for r in view["receipts"]:
        if r["operation"] != op["id"] or r in seen:
            continue
        seen.append(r)
        if r["schema"] not in (1, 2):
            facts["unreadable"] = True
            continue
        record = receipt(r)
        matches, counts = policy.receipt(view["now"], facts, sent, record)
        matched += matches
        counted += counts
        confirmed += cents(r) if counts else 0
    facts.update(matched=str(matched), counted=str(counted), confirmed=usd(confirmed))


def decide(policy, view):
    facts = case(view)
    if view["operations"]:
        add_receipts(policy, view, facts)
    step = policy.choose(view["now"], facts, STEPS)
    if step == "refund":
        return submit(policy, view, facts)
    if step == "review":
        return {"do": "review"}
    if step == "lookup":
        return {"do": "lookup", "operation": view["operations"][0]["id"]}
    return {"do": "report", "status": step}


def submit(policy, view, facts):
    now, row = view["now"], view["refund"]
    terms = dict(
        order=row["order"],
        line=row["line"],
        amount=row["paid"],
        destination=row["destination"],
    )
    proposal = refund(terms, row["method"])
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
        fingerprint = policy.fingerprint(now, facts, refund(a, row["method"]))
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
