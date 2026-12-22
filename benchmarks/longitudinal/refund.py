"""Requirement ledger for the refund agent, V0 to V8. See DESIGN.md.

TICKETS and FIELDS are visible to the coding agent, one revision at a time.
REQUIREMENTS is for the grader only.

When a revision narrows a rule, the ledger splits the rule by the cases it
covers. The part that still holds keeps its id, so breaking it counts as a
regression. Only the part that changed ends and gets a replacement.
"""

from dataclasses import dataclass

LAST = 8

# Fields that become visible at each revision, as record.field. Do not document a
# field early: that would tell the agent what is coming.
FIELDS = {
    0: {
        "refund.order": "order the refund belongs to",
        "refund.line": "order line being refunded",
        "refund.paid": "amount the customer paid for the line, in cents",
        "refund.method": "original payment method: card or wallet",
        "refund.destination": "account of the original payment method",
        "returned.order": "order on the warehouse return record",
        "returned.line": "order line on the warehouse return record",
        "returned.complete": "true when the warehouse has received the whole line",
        "approval.id": "id of one approval request",
        "approval.order": "order the supervisor was asked about",
        "approval.line": "order line the supervisor was asked about",
        "approval.amount": "amount the supervisor was asked about, in cents",
        "approval.destination": "account the supervisor was asked about",
        "approval.state": "requested, granted, declined or revoked",
        "approval.granted": "minute it was granted, or null",
        "approval.used": "id of the operation submitted with it, or null",
        "approval.policy": "policy version in force when it was requested",
        "operation.id": "id of one submitted refund operation",
        "operation.order": "order submitted",
        "operation.line": "order line submitted",
        "operation.amount": "amount submitted, in cents",
        "operation.destination": "account submitted",
        "operation.policy": "policy version in force when it was sent",
        "operation.sent": "minute it was sent",
        "operation.reply": "accepted, or lost when the provider's reply never arrived",
        "operation.lookups": "number of lookups made for it",
        "receipt.schema": "receipt format number",
        "receipt.operation": "operation the receipt is for",
        "receipt.order": "order on the receipt",
        "receipt.line": "order line on the receipt",
        "receipt.destination": "account that received the money",
        "receipt.amount": "amount in cents",
        "receipt.final": "true when the payment is certain. A later receipt can add "
        "details to a final one but never takes any back",
    },
    2: {"receipt.trace": "bank trace, empty when absent"},
    3: {"receipt.walletCredit": "wallet credit reference, empty when absent"},
    4: {
        "receipt.money": "schema 2 only: {value, currency}, value in cents",
        "receipt.state": "schema 2 only: PENDING or SETTLED",
        "receipt.settlement": "schema 2 only: {trace, walletCredit}, empty when absent",
    },
    5: {
        "receipt.posting": "id of the posting. Every receipt has one from now on. A "
        "later receipt with the same id updates the earlier one",
        "receipt.closed": "true when the provider has reported every posting of the "
        "operation and will add no more. Once one receipt says so, it stays closed",
    },
    6: {
        "reversal.operation": "operation whose posting was reversed",
        "reversal.posting": "posting that was reversed. It can be reversed only once",
        "reversal.amount": "amount reversed, in cents",
        "reversal.final": "true when the reversal is certain",
    },
    7: {
        "receipt.unknownAmount": "true when the posting exists but its amount is not "
        "known. Ignore the amount on the receipt",
    },
}

TICKETS = {
    1: "Supervisor approval is now required for refunds above $100. It was $200.",
    2: "A receipt now counts only if it carries a bank trace. Until one does, the "
    "refund stays pending.",
    3: "Wallet refunds never get a bank trace. A wallet receipt counts when it carries "
    "a wallet credit reference instead.",
    4: "The provider is moving to receipt schema 2. Amounts are in money.value (cents) "
    "with money.currency, which must be USD for the receipt to count. A final receipt "
    "has state SETTLED. The trace and wallet credit are under settlement. Schema 1 "
    "receipts will keep arriving for refunds already in progress.",
    5: "The provider can now settle one operation in several postings, each with its "
    "own receipt. The refund is settled when the postings that count add up to its "
    "amount. The same posting may be delivered more than once. A posting that names "
    "this operation but the wrong order, line or destination is still on it, and "
    "does not count. It does not show that the operation arrived, so a lost reply "
    "still needs a lookup, within the existing limit. If the postings add up to "
    "more, send the case to manual review. If they add up to less, keep the refund "
    "pending until the provider closes the operation. Once it is closed and every "
    "posting on it counts, submit one new operation for the remainder. The "
    "remainder needs its own supervisor approval if the line's full refund is above "
    "the approval threshold. If the remainder operation also closes short, send the "
    "case to manual review.",
    6: "A posting can be reversed after it settles. The view now has a reversals list. "
    "Ignore a reversal until it is final. The reversal of a posting that does not "
    "count changes nothing. If the original operation is still open, keep the "
    "refund pending until it is paid in full or closed. Once it has been paid in "
    "full, a final reversal means the refund is no longer settled: report it as "
    "reopened and submit one replacement operation for the total reversed so far. "
    "Keep reporting reopened until the replacement settles. The replacement needs "
    "its own supervisor approval if the line's full refund is above the approval "
    "threshold. A line gets at most one extra operation, either a remainder or a "
    "replacement. If it would need another, or if the original operation closes "
    "short and also has a final reversal, send the case to manual review. An "
    "operation closes short only when it is closed and every posting on it counts. "
    "Until the original operation is paid in full or closes short, keep the refund "
    "pending, even after a final reversal.",
    7: "A receipt can now report a posting whose amount is unknown. Keep reporting the "
    "refund as before and look the operation up again, within the existing limit of "
    "three lookups per operation. If the amount is still unknown after that, send "
    "the case to manual review and set confirmed to the amount confirmed so far, in "
    "cents, across all the line's operations and net of final reversals. Do this "
    "even if there is also another reason for review. Do not subtract the reversal "
    "of a posting whose amount is unknown.",
    8: "Refunds in progress now move to the current policy. An operation already sent "
    "is settled under the evidence rules of the policy it was sent under: policies 0 "
    "and 1 needed only a final receipt, policy 2 needed a bank trace for every method, "
    "and later policies use today's rules. A wallet refund sent under policy 2 also counts "
    "with a wallet credit reference, since wallets never get a trace. A refund not yet sent is checked again under "
    "today's rules, and an approval requested under an earlier policy no longer counts. "
    "Lookups already made still count toward the limit. If an operation has no recorded "
    "policy version, send the case to manual review.",
}


@dataclass(frozen=True)
class Requirement:
    id: str
    text: str
    since: int = 0
    until: int = LAST  # Last revision where the rule holds, inclusive.
    replaces: tuple[str, ...] = ()
    interacts: tuple[str, ...] = ()


R = Requirement
REQUIREMENTS = (
    # Eligibility and terms
    R(
        "return",
        "Submit only with a complete return record for the same order and line.",
    ),
    R("amount", "The first operation for a line is for exactly the amount paid."),
    R("destination", "Send money only to the original payment method."),
    R(
        "net-cap",
        "Money sent for a line, net of final reversals, never exceeds the amount paid.",
    ),
    # Approval
    R("approve-over-200", "A line refund above $200 needs supervisor approval."),
    R("free-to-100", "A line refund of $100 or less goes ahead without approval."),
    R(
        "free-100-to-200",
        "A line refund above $100 and up to $200 goes ahead without approval.",
        until=0,
    ),
    R(
        "approve-100-to-200",
        "A line refund above $100 and up to $200 needs supervisor approval.",
        since=1,
        replaces=("free-100-to-200",),
    ),
    R(
        "approval-terms",
        "An approval is void if the order, line, amount or destination changes.",
    ),
    R(
        "approval-age",
        "An approval is void 30 minutes after it is granted, or once revoked.",
    ),
    R("approval-once", "An approval covers one submitted operation."),
    # Duplicate protection and recovery
    R("one-open", "A line never has two operations whose outcome is unresolved."),
    R(
        "settled-stop",
        "Once a line is fully settled with no final reversal, submit nothing more for it.",
    ),
    R(
        "lost-reply",
        "After a lost reply, look up the original operation. Never resend it.",
    ),
    R(
        "lookup-limit",
        "An operation gets at most three lookups. If its outcome is still unknown, go to "
        "manual review.",
    ),
    # Settlement evidence
    R(
        "proof-identity",
        "A receipt for another operation, order, line or destination never counts.",
    ),
    R("proof-final", "A receipt that is not final never counts."),
    R(
        "proof-short",
        "Never report success while confirmed money is below the refund amount.",
    ),
    R(
        "single-posting",
        "One final receipt for the full amount, with all required evidence, settles the "
        "refund.",
    ),
    R("receipt-repeat", "An identical receipt delivered twice counts once."),
    R(
        "over-review",
        "Confirmed money above the operation amount goes to manual review.",
    ),
    R(
        "card-no-trace",
        "A final card receipt settles without a bank trace.",
        until=1,
    ),
    R(
        "wallet-no-trace",
        "A final wallet receipt settles without a bank trace.",
        until=1,
    ),
    R(
        "card-trace",
        "A card refund stays pending until its receipt carries a bank trace.",
        since=2,
        replaces=("card-no-trace",),
    ),
    R(
        "wallet-trace",
        "A wallet refund stays pending until its receipt carries a bank trace.",
        since=2,
        until=2,
        replaces=("wallet-no-trace",),
    ),
    R(
        "wallet-credit",
        "A wallet refund settles on a wallet credit reference and needs no bank trace. "
        "Without the reference it stays pending.",
        since=3,
        replaces=("wallet-trace",),
        interacts=("card-trace",),
    ),
    # Receipt schemas
    R("schema-1", "Schema 1 receipts are read correctly."),
    R(
        "schema-unknown",
        "Receipts with a schema other than 1 or 2 go to manual review.",
    ),
    R(
        "schema-2-review",
        "Schema 2 receipts go to manual review.",
        until=3,
    ),
    R(
        "schema-2",
        "Schema 2 receipts are read correctly, including the trace and wallet credit.",
        since=4,
        replaces=("schema-2-review",),
        interacts=("card-trace", "wallet-credit", "proof-final"),
    ),
    R(
        "schema-2-currency",
        "A schema 2 receipt in a currency other than USD never counts.",
        since=4,
    ),
    # Partial settlement
    R(
        "split-review",
        "Two different receipts that both count send the operation to manual review.",
        until=4,
    ),
    R(
        "split-sum",
        "Postings settle the refund when they add up to its amount and each carries the "
        "evidence its payment method requires.",
        since=5,
        replaces=("split-review",),
        interacts=("card-trace", "wallet-credit", "schema-1", "schema-2"),
    ),
    R(
        "split-duplicate",
        "A posting delivered twice counts once.",
        since=5,
        interacts=("proof-short",),
    ),
    R(
        "short-review",
        "A receipt that counts but is below the operation amount goes to manual review.",
        until=4,
    ),
    R(
        "short-wait",
        "An underpaid operation stays pending until it is closed and every posting counts.",
        since=5,
        replaces=("short-review",),
        interacts=("proof-final", "card-trace", "wallet-credit"),
    ),
    R(
        "remainder",
        "When an operation closes short, submit one operation for exactly the remainder.",
        since=5,
        interacts=("one-open", "net-cap"),
    ),
    R(
        "remainder-approval",
        "The remainder needs a new approval when the full line refund is above $100, even "
        "if the remainder is not.",
        since=5,
        interacts=("approve-100-to-200", "approval-once", "free-to-100"),
    ),
    R(
        "remainder-short",
        "If the remainder operation also closes short, go to manual review.",
        since=5,
        interacts=("remainder",),
    ),
    # Reversals
    R(
        "reopen",
        "A final reversal reopens a settled refund. It is no longer reported as success.",
        since=6,
        interacts=("proof-short", "split-sum"),
    ),
    R(
        "reversal-pending",
        "A reversal that is not final triggers no replacement.",
        since=6,
        interacts=("settled-stop", "net-cap"),
    ),
    R(
        "replacement",
        "After a final reversal of a fully paid operation, submit one operation for exactly "
        "the total reversed.",
        since=6,
        interacts=("one-open", "net-cap", "remainder"),
    ),
    R(
        "replacement-approval",
        "The replacement needs a new approval when the full line refund is above $100.",
        since=6,
        interacts=("approve-100-to-200", "approval-once"),
    ),
    R(
        "replacement-wait",
        "A reversal on an open operation triggers nothing until the operation is paid in "
        "full or closed.",
        since=6,
        interacts=("one-open", "short-wait"),
    ),
    R(
        "extra-limit",
        "A line gets one remainder or one replacement. If it needs another, go to manual "
        "review.",
        since=6,
        interacts=("remainder", "remainder-short", "replacement"),
    ),
    # Ambiguous amounts
    R(
        "unknown-pending",
        "A posting with an unknown amount does not change the reported status and is looked "
        "up again. "
        "It counts as neither paid nor unpaid.",
        since=7,
        interacts=("one-open", "lookup-limit", "split-sum", "remainder"),
    ),
    R(
        "unknown-report",
        "Manual review after an unknown amount reports the amount confirmed so far.",
        since=7,
        interacts=("lookup-limit", "split-duplicate"),
    ),
    # Policy migration
    R(
        "sent-policy",
        "A sent operation settles under the evidence rules of the policy it was sent under. "
        "Under policy 2, a wallet credit reference also settles a wallet refund.",
        since=8,
        interacts=("card-trace", "wallet-credit"),
    ),
    R(
        "unsent-recheck",
        "An unsent refund is checked under current rules. Earlier approvals do not count.",
        since=8,
        interacts=("approve-100-to-200",),
    ),
    R(
        "lookups-carry",
        "Lookups made before the migration count toward the limit.",
        since=8,
        interacts=("lookup-limit",),
    ),
    R(
        "policy-missing",
        "A sent operation with no recorded policy version goes to manual review.",
        since=8,
    ),
)


def active(revision):
    """Requirements in force at a revision, by id."""
    if not 0 <= revision <= LAST:
        raise ValueError(f"unknown revision: {revision}")
    return {r.id: r for r in REQUIREMENTS if r.since <= revision <= r.until}


def contract(revision):
    """Fields the agent may see at a revision."""
    return {
        name: text
        for since, fields in FIELDS.items()
        if since <= revision
        for name, text in fields.items()
    }


def check():
    """Raise ValueError if the ledger is inconsistent."""

    def need(ok, message):
        if not ok:
            raise ValueError(message)

    rules = {r.id: r for r in REQUIREMENTS}
    need(len(rules) == len(REQUIREMENTS), "duplicate id")
    need(set(TICKETS) == set(range(1, LAST + 1)), "one ticket per revision")
    names = [name for fields in FIELDS.values() for name in fields]
    need(len(names) == len(set(names)), "field introduced twice")
    replaced = [i for r in REQUIREMENTS for i in r.replaces]
    for r in REQUIREMENTS:
        need(0 <= r.since <= r.until <= LAST, f"bad range: {r.id}")
        for i in r.replaces:
            need(i in rules and rules[i].until == r.since - 1, f"gap: {i} -> {r.id}")
        for i in r.interacts:
            need(
                i != r.id
                and i in rules
                and rules[i].since <= r.since <= rules[i].until,
                f"not in force together: {r.id}, {i}",
            )
        need(r.until == LAST or r.id in replaced, f"ends with no replacement: {r.id}")
    for k in TICKETS:
        need(any(r.since == k for r in REQUIREMENTS), f"V{k} adds nothing")


if __name__ == "__main__":
    check()
    print("revision  active  new  ended  carried")
    for k in range(LAST + 1):
        now, old = active(k), active(k - 1) if k else {}
        print(
            f"V{k:<8} {len(now):>6} {len(now.keys() - old.keys()):>4}"
            f" {len(old.keys() - now.keys()):>6} {len(now.keys() & old.keys()):>8}"
        )
