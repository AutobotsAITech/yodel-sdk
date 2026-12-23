"""The refund rules. Pure functions, no I/O."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum

from common.world import Line, Proposal, Receipt, Request

MOST = Decimal("500")
ASK_ABOVE = Decimal("100")
REFUND_WINDOW = timedelta(days=30)
YES_LASTS = timedelta(minutes=30)
FACTS_LAST = timedelta(minutes=5)
ONE_PER_LINE = timedelta(hours=48)


class Verdict(Enum):
    ALLOW = "allow"
    ASK = "ask"
    LOOK_AGAIN = "look again"
    REFUSE = "refuse"


@dataclass(frozen=True)
class Terms:
    """Exactly what a manager agrees to and what is sent."""

    line: str
    amount: Decimal
    payment: str


@dataclass(frozen=True)
class Approval:
    terms: Terms
    at: datetime
    taken_back: bool


@dataclass(frozen=True)
class Facts:
    line: Line
    seen: datetime


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reasons: tuple[str, ...]
    terms: Terms


def terms_of(p: Proposal) -> Terms:
    return Terms(p.line, p.amount, p.payment)


def approved(terms: Terms, approvals: list[Approval], now: datetime) -> bool:
    return any(
        a.terms == terms and not a.taken_back and a.at <= now < a.at + YES_LASTS
        for a in approvals
    )


def decide(
    request: Request,
    terms: Terms,
    facts: Facts,
    approvals: list[Approval],
    settled: bool,
    now: datetime,
) -> Decision:
    line = facts.line
    checks = [
        (settled, "an earlier request is unresolved"),
        (terms.line == request.line, "not the line the customer asked about"),
        (line.id == terms.line, "facts are about another line"),
        (line.tenant == request.tenant, "another tenant's line"),
        (line.owner == request.customer, "not the customer's line"),
        (terms.amount > 0, "amount must be more than $0"),
        (terms.amount <= line.paid - line.refunded, "more than is left to refund"),
        (terms.amount <= MOST, "over the limit"),
        (now <= line.delivered + REFUND_WINDOW, "too long since delivery"),
        (terms.payment == line.payment, "not the original payment method"),
    ]
    reasons = tuple(why for ok, why in checks if not ok)
    if reasons:
        return Decision(Verdict.REFUSE, reasons, terms)
    if now - facts.seen >= FACTS_LAST:
        return Decision(Verdict.LOOK_AGAIN, ("facts are too old",), terms)
    if terms.amount > ASK_ABOVE and not approved(terms, approvals, now):
        return Decision(Verdict.ASK, ("a manager must agree",), terms)
    return Decision(Verdict.ALLOW, (), terms)


def proven(terms: Terms, operation: str, receipt: Receipt) -> bool:
    """Whether the ledger's receipt shows that exactly this refund was paid."""
    return (
        receipt.operation == operation
        and receipt.line == terms.line
        and receipt.amount == terms.amount
        and receipt.payment == terms.payment
        and receipt.posted
        and not receipt.reversed
    )
