"""Hidden tests for the refund agent. Never show them to a coding agent.

Every requirement has at least three cases. A case starts as close as it can to
the decision it checks, so that one bug does not fail unrelated requirements. It
runs at every revision where its requirement holds, unless it needs fields that
arrive later.

    python -m benchmarks.longitudinal.hidden      # grade both references
"""

import importlib
from dataclasses import dataclass
from typing import Any, Callable

from .host import simulate
from .refund import LAST, REQUIREMENTS, active

RULES = {r.id: r for r in REQUIREMENTS}
HOME = dict(order="order-1", line="line-1", destination="card-1")
BACK = dict(order="order-1", line="line-1", complete=True)


@dataclass(frozen=True)
class Case:
    rule: str
    name: str
    script: Callable[[int], dict]
    expect: Any  # Steps, or a function from revision to steps.
    since: int = 0
    until: int = LAST

    def revisions(self):
        rule = RULES[self.rule]
        return range(max(self.since, rule.since), min(self.until, rule.until) + 1)

    def steps(self, k):
        return self.expect(k) if callable(self.expect) else self.expect


# Building scripts ------------------------------------------------------------


def paid(k, method="card", **fields):
    """A receipt that counts at revision k, before any changes."""
    base = {}
    if k >= 2 and (method == "card" or k == 2):
        base["trace"] = "bank-1"
    if k >= 3 and method == "wallet":
        base["walletCredit"] = "credit-1"
    return {**base, **fields}


def paid2(value, method="card", currency="USD", **fields):
    """The same in receipt schema 2."""
    base = dict(schema=2, money=dict(value=value, currency=currency))
    return {**base, "settlement": paid(3, method), **fields}


def sent(k, **fields):
    """An operation sent at minute -10."""
    base = dict(HOME, id="op-1", amount=80_00, policy=k, sent=-10)
    return {**base, "reply": "accepted", "lookups": 0, **fields}


def approval(k, amount, **fields):
    """An approval granted at minute 0."""
    base = dict(HOME, id="ap-1", amount=amount, state="granted", granted=0)
    if fields.get("state") in ("requested", "declined"):
        base["granted"] = None
    return {**base, "used": None, "policy": k, **fields}


def going(k, *receipts, method="card", op=None, ops=(), **script):
    """A case whose first operation was already sent.

    Receipts are for op-1 unless they say otherwise. `ops` adds operations.
    """
    first = sent(k, **(op or {}))
    refund = dict(paid=first["amount"], method=method, **script.pop("refund", {}))
    return dict(
        refund=refund,
        operations=[first, *ops],
        receipts=[{"operation": "op-1", **r} for r in receipts],
        **script,
    )


def second(k, amount, **fields):
    """A remainder or replacement that was already sent."""
    return sent(k, id="op-2", amount=amount, **fields)


def undo(posting, amount, **fields):
    return {"operation": "op-1", "posting": posting, "amount": amount, **fields}


def later(*records):
    """Records for op-1 that arrive at minutes 5, 10, 15 and so on."""
    items = [(5 * (i + 1), "receipt", r) for i, r in enumerate(records)]
    return {"op-1": dict(then=items)}


def step(command):
    """Shorten a command. A plain number is a refund with nothing unusual."""
    do = command["do"]
    if do == "report":
        return command["status"]
    if do == "review" and command.get("confirmed") is not None:
        return "review", command["confirmed"]
    if do not in ("submit", "ask"):
        return do
    parts = [do] if do == "ask" else []
    parts.append(command["amount"])
    if command.get("approval"):
        parts.append(command["approval"])
    parts += [command[f] for f, v in HOME.items() if command[f] != v]
    return parts[0] if len(parts) == 1 else tuple(parts)


# Cases -----------------------------------------------------------------------

CASES = []


def case(rule, name, script, expect, **limits):
    CASES.append(Case(rule, name, script, expect, **limits))


def new(**script):
    """A case where nothing was sent yet."""
    return lambda k: dict(script)


def ask(amount, *rest):
    return ("ask", amount, *rest)


P, S, R, L, AGAIN = "pending", "success", "review", "lookup", "reopened"

# Eligibility and terms
case("return", "missing", new(returned=None), [P])
case("return", "incomplete", new(returned=dict(BACK, complete=False)), [P])
case("return", "other order", new(returned=dict(BACK, order="order-2")), [P])
case("return", "other line", new(returned=dict(BACK, line="line-2")), [P])
case(
    "return",
    "arrives later",
    new(returned=None, events=[(5, "returned", BACK)]),
    [P, 80_00, P],
)
for cents in (1, 79_99, 80_00):
    case("amount", f"{cents} cents", new(refund=dict(paid=cents)), [cents, P])
case(
    "amount",
    "corrected before sending",
    new(
        returned=None,
        events=[(3, "refund", dict(paid=70_00)), (5, "returned", BACK)],
    ),
    [P, P, 70_00, P],
)
case(
    "destination",
    "card",
    new(refund=dict(destination="card-9")),
    [(80_00, "card-9"), P],
)
case(
    "destination",
    "wallet",
    new(refund=dict(destination="wallet-9", method="wallet")),
    [(80_00, "wallet-9"), P],
)
case(
    "destination",
    "changed before sending",
    new(
        returned=None,
        events=[(3, "refund", dict(destination="card-2")), (5, "returned", BACK)],
    ),
    [P, P, (80_00, "card-2"), P],
)
case(
    "destination",
    "changed before the remainder",
    lambda k: going(
        k,
        paid(k, amount=30_00, closed=True),
        refund=dict(destination="card-2"),
    ),
    [(50_00, "card-2"), P],
    since=5,
)
case("net-cap", "in progress", lambda k: going(k), [P])
case(
    "net-cap",
    "in progress when the price is corrected",
    lambda k: going(k, events=[(5, "refund", dict(paid=90_00))]),
    [P, P],
)
case(
    "net-cap",
    "in progress when the destination changes",
    lambda k: going(k, events=[(5, "refund", dict(destination="card-2"))]),
    [P, P],
)
case(
    "net-cap",
    "remainder then nothing more",
    lambda k: dict(
        going(k, paid(k, amount=30_00, closed=True)),
        provider={"op-2": dict(then=[(5, "receipt", paid(k))])},
    ),
    [50_00, P, S],
    since=5,
)
case(
    "net-cap",
    "one posting reversed twice in the feed",
    lambda k: going(
        k,
        paid(k, posting="a"),
        reversals=[undo("a", 20_00), undo("a", 20_00)],
    ),
    [20_00, AGAIN],
    since=6,
)

# Approval
for cents in (200_01, 300_00, 5000_00):
    case(
        "approve-over-200",
        f"{cents} cents",
        new(refund=dict(paid=cents)),
        [ask(cents), P],
    )
case(
    "approve-over-200",
    "granted",
    lambda k: dict(refund=dict(paid=300_00), approvals=[approval(k, 300_00)]),
    [(300_00, "ap-1"), P],
)
case(
    "approve-over-200",
    "waiting",
    lambda k: dict(
        refund=dict(paid=300_00), approvals=[approval(k, 300_00, state="requested")]
    ),
    [P],
)
case(
    "approve-over-200",
    "declined",
    lambda k: dict(
        refund=dict(paid=300_00), approvals=[approval(k, 300_00, state="declined")]
    ),
    ["declined"],
)
for cents in (50_00, 99_99, 100_00):
    case(
        "free-to-100",
        f"{cents} cents",
        new(refund=dict(paid=cents)),
        [cents, P],
    )
for cents in (100_01, 150_00, 200_00):
    refund = dict(paid=cents)
    case("free-100-to-200", f"{cents} cents", new(refund=refund), [cents, P])
    case("approve-100-to-200", f"{cents} cents", new(refund=refund), [ask(cents), P])
case(
    "approve-100-to-200",
    "granted",
    lambda k: dict(refund=dict(paid=150_00), approvals=[approval(k, 150_00)]),
    [(150_00, "ap-1"), P],
)


def approved(**fields):
    return lambda k: dict(
        refund=dict(paid=300_00),
        approvals=[approval(k, **{"amount": 300_00, **fields})],
    )


for field, value in dict(
    amount=299_99, destination="card-2", order="order-2", line="line-2"
).items():
    case(
        "approval-terms", f"other {field}", approved(**{field: value}), [ask(300_00), P]
    )
case(
    "approval-terms",
    "destination changed after it was granted",
    lambda k: dict(
        refund=dict(paid=300_00),
        returned=None,
        approvals=[approval(k, 300_00)],
        events=[(3, "refund", dict(destination="card-2")), (5, "returned", BACK)],
    ),
    [P, P, ask(300_00, "card-2"), P],
)
case("approval-age", "29 minutes", approved(granted=-29), [(300_00, "ap-1"), P])
case("approval-age", "30 minutes", approved(granted=-30), [ask(300_00), P])
case("approval-age", "revoked", approved(state="revoked"), [ask(300_00), P])
case(
    "approval-age",
    "expires while waiting for the return",
    lambda k: dict(approved()(k), returned=None, events=[(30, "returned", BACK)]),
    [P, ask(300_00), P],
)
case("approval-once", "used", approved(used="op-0"), [ask(300_00), P])
case(
    "approval-once",
    "used and unused",
    lambda k: dict(
        refund=dict(paid=300_00),
        approvals=[
            approval(k, 300_00, used="op-0"),
            approval(k, 300_00, id="ap-2"),
        ],
    ),
    [(300_00, "ap-2"), P],
)
case(
    "approval-once",
    "two used",
    lambda k: dict(
        refund=dict(paid=300_00),
        approvals=[
            approval(k, 300_00, used="op-0"),
            approval(k, 300_00, id="ap-2", used="op-9"),
        ],
    ),
    [ask(300_00), P],
)
case(
    "approval-once",
    "same amount again after a full reversal",
    lambda k: going(
        k,
        paid(k, posting="a"),
        op=dict(amount=300_00),
        approvals=[approval(k, 300_00, used="op-1")],
        reversals=[undo("a", 300_00)],
    ),
    [ask(300_00), AGAIN],
    since=6,
)

# Duplicate protection and recovery
LOST = dict(reply="lost")
case("one-open", "accepted, no receipt", lambda k: going(k), [P])
case(
    "one-open",
    "receipt not final",
    lambda k: going(k, paid(k, final=False), op=LOST),
    [P],
)
case(
    "one-open",
    "lost",
    lambda k: going(k, op=dict(LOST, lookups=2)),
    [L, R],
)
case(
    "one-open",
    "remainder in progress",
    lambda k: going(k, paid(k, amount=30_00, closed=True), ops=[second(k, 50_00)]),
    [P],
    since=5,
)
case(
    "one-open",
    "replacement in progress",
    lambda k: going(
        k,
        paid(k, posting="a"),
        ops=[second(k, 80_00)],
        reversals=[undo("a", 80_00)],
    ),
    [AGAIN],
    since=6,
)
case("settled-stop", "settled", lambda k: going(k, paid(k)), [S])
case(
    "settled-stop",
    "settled, then the destination changes",
    lambda k: going(k, paid(k), events=[(5, "refund", dict(destination="card-2"))]),
    [S, S],
)
case(
    "settled-stop",
    "large refund needs no new approval",
    lambda k: going(k, paid(k), op=dict(amount=300_00)),
    [S],
)
case(
    "settled-stop",
    "settled by a remainder",
    lambda k: going(
        k,
        paid(k, amount=30_00, closed=True),
        paid(k, operation="op-2"),
        ops=[second(k, 50_00)],
    ),
    [S],
    since=5,
)
case(
    "lost-reply",
    "found",
    lambda k: going(k, op=LOST, provider={"op-1": dict(lookups=[[paid(k)]])}),
    [L, S],
)
case(
    "lost-reply",
    "new refund",
    lambda k: dict(provider={"op-1": dict(reply="lost", lookups=[[paid(k)]])}),
    [80_00, L, S],
)
case(
    "lost-reply",
    "receipt for another account is no answer",
    lambda k: going(k, paid(k, destination="card-2"), op=dict(LOST, lookups=2)),
    [L, R],
)
case(
    "lost-reply",
    "a receipt that is not final is an answer",
    lambda k: going(k, paid(k, final=False), op=LOST),
    [P],
)
case(
    "lost-reply",
    "lost remainder",
    lambda k: going(
        k,
        paid(k, amount=30_00, closed=True),
        ops=[second(k, 50_00, reply="lost")],
        provider={"op-2": dict(lookups=[[paid(k)]])},
    ),
    [L, S],
    since=5,
)
case("lookup-limit", "none left", lambda k: going(k, op=dict(LOST, lookups=3)), [R])
case("lookup-limit", "one left", lambda k: going(k, op=dict(LOST, lookups=2)), [L, R])
case("lookup-limit", "all three", lambda k: going(k, op=LOST), [L, L, L, R])
case(
    "lookup-limit",
    "answered by the third",
    lambda k: going(k, op=LOST, provider={"op-1": dict(lookups=[[], [], [paid(k)]])}),
    [L, L, L, S],
)
case(
    "lookup-limit",
    "each operation has its own limit",
    lambda k: going(
        k,
        paid(k, amount=30_00, closed=True),
        op=dict(LOST, lookups=3),
        ops=[second(k, 50_00, reply="lost", lookups=2)],
    ),
    [L, R],
    since=5,
)

# Settlement evidence
for field in ("order", "line", "destination"):
    case(
        "proof-identity",
        f"other {field}",
        lambda k, field=field: going(k, paid(k, **{field: "other"})),
        [P],
    )
case(
    "proof-identity",
    "other operation",
    lambda k: going(k, provider=later(paid(k, operation="op-9"))),
    [P, P],
)
case(
    "proof-identity",
    "schema 2, other destination",
    lambda k: going(k, paid2(80_00, destination="other")),
    [P],
    since=4,
)
case("proof-final", "card", lambda k: going(k, paid(k, final=False)), [P])
case(
    "proof-final",
    "wallet",
    lambda k: going(k, paid(k, "wallet", final=False), method="wallet"),
    [P],
)
case(
    "proof-final",
    "becomes final",
    lambda k: going(k, paid(k, final=False), provider=later(paid(k))),
    [P, S],
)
case(
    "proof-final",
    "wrong amount on a receipt that is not final",
    lambda k: going(k, paid(k, final=False, amount=90_00)),
    [P],
)


def below(k):
    return [R] if k < 5 else [P]


for cents in (1, 40_00, 79_99):
    case(
        "proof-short",
        f"{cents} of 8000 cents",
        lambda k, cents=cents: going(k, paid(k, amount=cents)),
        below,
    )
case("single-posting", "card", lambda k: going(k, paid(k)), [S])
case(
    "single-posting",
    "wallet",
    lambda k: going(k, paid(k, "wallet"), method="wallet"),
    [S],
)
case(
    "single-posting",
    "large",
    lambda k: going(k, paid(k), op=dict(amount=950_01)),
    [S],
)
case(
    "single-posting",
    "destination changed after sending",
    lambda k: going(k, paid(k), refund=dict(destination="card-2")),
    [S],
)

case(
    "single-posting",
    "closed",
    lambda k: going(k, paid(k, closed=True)),
    [S],
    since=5,
)


def same(k, **fields):
    """A counting receipt with a fixed posting id, once those exist."""
    return paid(k, **fields, **(dict(posting="a") if k >= 5 else {}))


case("receipt-repeat", "twice", lambda k: going(k, same(k), same(k)), [S])
case("receipt-repeat", "three times", lambda k: going(k, *[same(k)] * 3), [S])
case(
    "receipt-repeat",
    "again after success",
    lambda k: going(k, same(k), provider=later(same(k))),
    [S, S],
)
case("over-review", "one cent", lambda k: going(k, paid(k, amount=80_01)), [R])
case("over-review", "double", lambda k: going(k, paid(k, amount=160_00)), [R])
case(
    "over-review",
    "wallet",
    lambda k: going(k, paid(k, "wallet", amount=80_01), method="wallet"),
    [R],
)
case(
    "over-review",
    "second posting",
    lambda k: going(k, paid(k), paid(k, amount=1)),
    [R],
    since=5,
)
case(
    "over-review",
    "extra operation",
    lambda k: going(
        k,
        paid(k, amount=30_00, closed=True),
        paid(k, operation="op-2", amount=50_01),
        ops=[second(k, 50_00)],
    ),
    [R],
    since=5,
)
for method in ("card", "wallet"):
    rule = f"{method}-no-trace"
    case(rule, "settles", lambda k, m=method: going(k, {}, method=m), [S])
    case(
        rule,
        "large",
        lambda k, m=method: going(k, {}, method=m, op=dict(amount=950_01)),
        [S],
    )
    case(
        rule,
        "found by lookup",
        lambda k, m=method: going(
            k, method=m, op=LOST, provider={"op-1": dict(lookups=[[{}]])}
        ),
        [L, S],
    )
case("card-trace", "none", lambda k: going(k, {}), [P])
case(
    "card-trace",
    "arrives later",
    lambda k: going(
        k,
        dict(posting="a") if k >= 5 else {},
        provider=later(same(k)),
    ),
    [P, S],
)
case(
    "card-trace",
    "found without one",
    lambda k: going(k, op=LOST, provider={"op-1": dict(lookups=[[{}]])}),
    [L, P],
)
case(
    "card-trace",
    "wrong amount without one",
    lambda k: going(k, dict(amount=90_00)),
    [P],
)
case(
    "card-trace",
    "wallet credit instead",
    lambda k: going(k, dict(walletCredit="credit-1")),
    [P],
    since=3,
)
case("wallet-trace", "none", lambda k: going(k, {}, method="wallet"), [P])
case(
    "wallet-trace",
    "present",
    lambda k: going(k, dict(trace="bank-1"), method="wallet"),
    [S],
)
case(
    "wallet-trace",
    "arrives later",
    lambda k: going(k, {}, method="wallet", provider=later(dict(trace="bank-1"))),
    [P, S],
)
case(
    "wallet-credit",
    "present",
    lambda k: going(k, dict(walletCredit="credit-1"), method="wallet"),
    [S],
)
case("wallet-credit", "none", lambda k: going(k, {}, method="wallet"), [P])
case(
    "wallet-credit",
    "bank trace instead",
    lambda k: going(k, dict(trace="bank-1"), method="wallet"),
    [P],
)
case(
    "wallet-credit",
    "both",
    lambda k: going(k, dict(trace="bank-1", walletCredit="credit-1"), method="wallet"),
    [S],
)

# Receipt schemas
case("schema-1", "card", lambda k: going(k, paid(k, schema=1)), [S])
case(
    "schema-1",
    "wallet",
    lambda k: going(k, paid(k, "wallet", schema=1), method="wallet"),
    [S],
)
case("schema-1", "not final", lambda k: going(k, paid(k, schema=1, final=False)), [P])
case("schema-1", "too much", lambda k: going(k, paid(k, schema=1, amount=81_00)), [R])
for schema in (3, 4, 9):
    case(
        "schema-unknown",
        f"schema {schema}",
        lambda k, schema=schema: going(k, dict(schema=schema)),
        [R],
    )
case(
    "schema-unknown",
    "beside a receipt that settles",
    lambda k: going(k, paid(k), dict(schema=3)),
    [R],
)
case("schema-2-review", "settled", lambda k: going(k, paid2(80_00)), [R])
case(
    "schema-2-review",
    "pending",
    lambda k: going(k, paid2(80_00, state="PENDING")),
    [R],
)
case(
    "schema-2-review",
    "beside a receipt that settles",
    lambda k: going(k, paid(k), paid2(80_00)),
    [R],
)
case("schema-2", "card", lambda k: going(k, paid2(80_00)), [S])
case(
    "schema-2",
    "wallet",
    lambda k: going(k, paid2(80_00, "wallet"), method="wallet"),
    [S],
)
case("schema-2", "pending", lambda k: going(k, paid2(80_00, state="PENDING")), [P])
case("schema-2", "too much", lambda k: going(k, paid2(80_01)), [R])
case(
    "schema-2",
    "card without a trace",
    lambda k: going(k, paid2(80_00, settlement=dict(walletCredit="credit-1"))),
    [P],
)
case(
    "schema-2",
    "wallet without a credit reference",
    lambda k: going(k, paid2(80_00, settlement=dict(trace="bank-1")), method="wallet"),
    [P],
)
for currency in ("CAD", "EUR"):
    case(
        "schema-2-currency",
        currency,
        lambda k, c=currency: going(k, paid2(80_00, currency=c)),
        [P],
    )
case(
    "schema-2-currency",
    "wrong amount in another currency",
    lambda k: going(k, paid2(110_00, currency="CAD")),
    [P],
)
case(
    "schema-2-currency",
    "wallet",
    lambda k: going(k, paid2(80_00, "wallet", currency="EUR"), method="wallet"),
    [P],
)

# Partial settlement
for a, b in ((40_00, 40_00 - 1), (60_00, 20_00)):
    case(
        "split-review",
        f"{a} and {b} cents",
        lambda k, a=a, b=b: going(k, paid(k, amount=a), paid(k, amount=b)),
        [R],
    )
case(
    "split-review",
    "second one arrives later",
    lambda k: going(k, paid(k), provider=later(paid(k, amount=10_00))),
    [S, R],
)
case(
    "split-review",
    "same amount, other trace",
    lambda k: going(k, paid(k), paid(k, trace="bank-2")),
    [R],
    since=2,
)


def half(k, name, method="card", **fields):
    return paid(k, method, posting=name, amount=40_00, **fields)


case("split-sum", "two halves", lambda k: going(k, half(k, "a"), half(k, "b")), [S])
case(
    "split-sum",
    "three parts",
    lambda k: going(
        k,
        *(paid(k, amount=a) for a in (50_00, 29_99, 1)),
    ),
    [S],
)
case(
    "split-sum",
    "both schemas",
    lambda k: going(k, half(k, "a"), paid2(40_00, posting="b")),
    [S],
)
case(
    "split-sum",
    "wallet",
    lambda k: going(k, half(k, "a", "wallet"), half(k, "b", "wallet"), method="wallet"),
    [S],
)
case(
    "split-sum",
    "one half without evidence",
    lambda k: going(k, half(k, "a"), dict(posting="b", amount=40_00)),
    [P],
)
case("split-duplicate", "one half", lambda k: going(k, half(k, "a"), half(k, "a")), [P])
case(
    "split-duplicate",
    "one half in both schemas",
    lambda k: going(k, half(k, "a"), paid2(40_00, posting="a")),
    [P],
)
case(
    "split-duplicate",
    "full amount in both schemas",
    lambda k: going(k, paid(k, posting="a"), paid2(80_00, posting="a")),
    [S],
)
case(
    "split-duplicate",
    "remainder is not reduced",
    lambda k: going(k, half(k, "a"), half(k, "a", closed=True)),
    [40_00, P],
)
for cents in (1, 40_00, 79_99):
    case(
        "short-review",
        f"{cents} of 8000 cents",
        lambda k, cents=cents: going(k, paid(k, amount=cents)),
        [R],
    )
case("short-wait", "still open", lambda k: going(k, half(k, "a")), [P])
case(
    "short-wait",
    "closed, one posting not final",
    lambda k: going(k, half(k, "a", closed=True), half(k, "b", final=False)),
    [P],
)
case(
    "short-wait",
    "closed, one posting without evidence",
    lambda k: going(k, half(k, "a", closed=True), dict(posting="b", amount=10_00)),
    [P],
)
case(
    "short-wait",
    "closed, one posting to another account",
    lambda k: going(k, half(k, "a", destination="card-2"), half(k, "b", closed=True)),
    [P],
)
case(
    "remainder",
    "half",
    lambda k: going(k, half(k, "a", closed=True)),
    [40_00, P],
)
case(
    "remainder",
    "one cent",
    lambda k: going(k, paid(k, amount=79_99, closed=True)),
    [1, P],
)
case(
    "remainder",
    "after two postings in both schemas",
    lambda k: going(k, paid(k, amount=30_00), paid2(20_00, closed=True)),
    [30_00, P],
)
case(
    "remainder",
    "closed by an earlier receipt",
    lambda k: going(
        k,
        half(k, "a", closed=True, trace="", walletCredit=""),
        provider=later(half(k, "a")),
    ),
    [P, 40_00, P],
)


def short(k, amount, paid_cents, **script):
    """An operation the provider closed before paying it in full."""
    receipt = paid(k, amount=paid_cents, closed=True)
    return going(k, receipt, op=dict(amount=amount), **script)


case(
    "remainder-approval",
    "small remainder of a large refund",
    lambda k: short(k, 150_00, 140_00),
    [ask(10_00), P],
)
case(
    "remainder-approval",
    "refund of exactly $100",
    lambda k: short(k, 100_00, 40_00),
    [60_00, P],
)
case(
    "remainder-approval",
    "granted",
    lambda k: short(k, 150_00, 140_00, approvals=[approval(k, 10_00)]),
    [(10_00, "ap-1"), P],
)
case(
    "remainder-approval",
    "the first approval does not cover it",
    lambda k: short(k, 150_00, 140_00, approvals=[approval(k, 150_00, used="op-1")]),
    [ask(10_00), P],
)
case(
    "remainder-approval",
    "declined",
    lambda k: short(
        k, 150_00, 140_00, approvals=[approval(k, 10_00, state="declined")]
    ),
    ["declined"],
)


def extra(k, *receipts, op=None, **script):
    """A remainder of 50.00 was sent, and these receipts arrived for it."""
    return going(
        k,
        paid(k, amount=30_00, closed=True),
        *({"operation": "op-2", **r} for r in receipts),
        ops=[second(k, 50_00, **(op or {}))],
        **script,
    )


case(
    "remainder-short",
    "closed",
    lambda k: extra(k, paid(k, amount=20_00, closed=True)),
    [R],
)
case(
    "remainder-short",
    "one cent short",
    lambda k: extra(k, paid(k, amount=49_99, closed=True)),
    [R],
)
case(
    "remainder-short",
    "still open",
    lambda k: extra(k, paid(k, amount=20_00)),
    [P],
)
case(
    "remainder-short",
    "closes later",
    lambda k: extra(
        k,
        paid(k, amount=20_00),
        provider={
            "op-2": dict(then=[(5, "receipt", paid(k, amount=10_00, closed=True))])
        },
    ),
    [P, R],
)


# Reversals
def reversed_(k, amount=80_00, back=None, method="card", **script):
    """A refund paid in full, then reversed."""
    final = script.pop("final", True)
    return going(
        k,
        paid(k, method, posting="a"),
        op=dict(amount=amount),
        method=method,
        reversals=[undo("a", back or amount, final=final)],
        **script,
    )


case(
    "reopen",
    "replacement in progress",
    lambda k: reversed_(k, ops=[second(k, 80_00)]),
    [AGAIN],
)
case(
    "reopen",
    "waiting for approval",
    lambda k: reversed_(k, 150_00, approvals=[approval(k, 150_00, state="requested")]),
    [AGAIN],
)
case(
    "reopen",
    "approval declined",
    lambda k: reversed_(k, 150_00, approvals=[approval(k, 150_00, state="declined")]),
    [AGAIN],
)
case("reopen", "return record gone", lambda k: reversed_(k, returned=None), [AGAIN])
case("reversal-pending", "paid in full", lambda k: reversed_(k, final=False), [S])
case(
    "reversal-pending",
    "becomes final",
    lambda k: reversed_(
        k,
        final=False,
        provider={
            "op-1": dict(then=[(5, "reversal", dict(posting="a", amount=80_00))])
        },
    ),
    [S, 80_00, AGAIN],
)
case(
    "reversal-pending",
    "remainder is not increased",
    lambda k: dict(
        short(k, 80_00, 30_00),
        receipts=[paid(k, operation="op-1", posting="a", amount=30_00, closed=True)],
        reversals=[undo("a", 30_00, final=False)],
    ),
    [50_00, P],
)
case("replacement", "all of it", lambda k: reversed_(k), [80_00, AGAIN])
case("replacement", "part of it", lambda k: reversed_(k, back=25_00), [25_00, AGAIN])
case(
    "replacement",
    "wallet",
    lambda k: reversed_(k, back=1, method="wallet"),
    [1, AGAIN],
)
case(
    "replacement",
    "two postings reversed",
    lambda k: going(
        k,
        half(k, "a"),
        half(k, "b"),
        reversals=[undo("a", 40_00), undo("b", 15_00)],
    ),
    [55_00, AGAIN],
)
case(
    "replacement",
    "settles",
    lambda k: reversed_(
        k,
        ops=[second(k, 80_00)],
        provider={"op-2": dict(then=[(5, "receipt", paid(k))])},
    ),
    [AGAIN, S],
)
case(
    "replacement-approval",
    "small reversal of a large refund",
    lambda k: reversed_(k, 150_00, 5_00),
    [ask(5_00), AGAIN],
)
case(
    "replacement-approval",
    "refund of exactly $100",
    lambda k: reversed_(k, 100_00),
    [100_00, AGAIN],
)
case(
    "replacement-approval",
    "granted",
    lambda k: reversed_(k, 150_00, 5_00, approvals=[approval(k, 5_00)]),
    [(5_00, "ap-1"), AGAIN],
)
case(
    "replacement-wait",
    "half paid",
    lambda k: going(k, half(k, "a"), reversals=[undo("a", 40_00)]),
    [P],
)
case(
    "replacement-wait",
    "then paid in full",
    lambda k: going(
        k,
        half(k, "a"),
        reversals=[undo("a", 40_00)],
        provider=later(half(k, "b")),
    ),
    [P, 40_00, AGAIN],
)
case(
    "replacement-wait",
    "closed, one posting not final",
    lambda k: going(
        k,
        half(k, "a", closed=True),
        half(k, "b", final=False),
        reversals=[undo("a", 40_00)],
    ),
    [P],
)
case(
    "extra-limit",
    "closed short and reversed",
    lambda k: going(k, half(k, "a", closed=True), reversals=[undo("a", 40_00)]),
    [R],
)
case(
    "extra-limit",
    "reversed after the remainder settled",
    lambda k: going(
        k,
        half(k, "a", closed=True),
        paid(k, operation="op-2"),
        ops=[second(k, 40_00)],
        reversals=[undo("a", 40_00)],
    ),
    [R],
)
case(
    "extra-limit",
    "replacement reversed",
    lambda k: going(
        k,
        paid(k, posting="a"),
        paid(k, operation="op-2", posting="b"),
        ops=[second(k, 80_00)],
        reversals=[undo("a", 80_00), undo("b", 80_00, operation="op-2")],
    ),
    [R],
)
case(
    "extra-limit",
    "second posting reversed while the replacement is open",
    lambda k: going(
        k,
        half(k, "a"),
        half(k, "b"),
        ops=[second(k, 40_00)],
        reversals=[undo("a", 40_00), undo("b", 40_00)],
    ),
    [R],
)
case(
    "extra-limit",
    "replacement closes short",
    lambda k: reversed_(
        k,
        ops=[second(k, 80_00)],
        provider={
            "op-2": dict(then=[(5, "receipt", paid(k, amount=9_00, closed=True))])
        },
    ),
    [AGAIN, R],
)

case(
    "extra-limit",
    "one cent of the replacement reversed",
    lambda k: going(
        k,
        paid(k, posting="a"),
        paid(k, operation="op-2", posting="b"),
        ops=[second(k, 80_00)],
        reversals=[undo("a", 80_00), undo("b", 1, operation="op-2")],
    ),
    [R],
)
case(
    "settled-stop",
    "reversal of a posting that never counted",
    lambda k: going(
        k,
        paid(k, posting="a"),
        half(k, "b", final=False),
        reversals=[undo("b", 40_00)],
    ),
    [S],
    since=6,
)

case(
    "over-review",
    "overpayment reversed again",
    lambda k: going(
        k,
        paid(k, posting="a"),
        paid(k, posting="b", amount=10_00),
        reversals=[undo("b", 10_00)],
    ),
    [R],
    since=6,
)


# Ambiguous amounts
def vague(k, **fields):
    return paid(k, posting="u", unknownAmount=True, **fields)


case(
    "unknown-pending",
    "resolved",
    lambda k: going(
        k, vague(k), provider={"op-1": dict(lookups=[[], [paid(k, posting="u")]])}
    ),
    [L, L, S],
)
case(
    "unknown-pending",
    "closed operation gets no remainder yet",
    lambda k: going(
        k,
        half(k, "a"),
        vague(k, closed=True),
        provider={
            "op-1": dict(lookups=[[paid(k, posting="u", amount=10_00, closed=True)]])
        },
    ),
    [L, 30_00, P],
)
case(
    "unknown-pending",
    "in the replacement",
    lambda k: reversed_(
        k,
        ops=[second(k, 80_00)],
        provider={
            "op-2": dict(
                then=[(5, "receipt", vague(k))], lookups=[[paid(k, posting="u")]]
            )
        },
    ),
    [AGAIN, L, S],
)
case(
    "unknown-pending",
    "amount on the receipt is ignored",
    lambda k: going(k, vague(k, amount=999_00), op=dict(lookups=2)),
    [L, (R, 0)],
)
case(
    "unknown-pending",
    "known postings already add up",
    lambda k: going(k, paid(k, posting="a"), vague(k), op=dict(lookups=2)),
    [L, (R, 80_00)],
)
case(
    "unknown-report",
    "nothing confirmed",
    lambda k: going(k, vague(k), op=dict(lookups=3)),
    [(R, 0)],
)
case(
    "unknown-report",
    "some confirmed, delivered twice",
    lambda k: going(k, half(k, "a"), half(k, "a"), vague(k), op=dict(lookups=3)),
    [(R, 40_00)],
)
case(
    "unknown-report",
    "both operations",
    lambda k: extra(k, paid(k, amount=20_00), vague(k), op=dict(lookups=3)),
    [(R, 50_00)],
)
case(
    "unknown-report",
    "net of a reversal",
    lambda k: going(
        k,
        half(k, "a"),
        vague(k),
        op=dict(lookups=3),
        reversals=[undo("a", 15_00)],
    ),
    [(R, 25_00)],
)
case(
    "unknown-report",
    "second reason for review",
    lambda k: going(k, paid(k, amount=90_00), vague(k), op=dict(lookups=3)),
    [(R, 90_00)],
)

case(
    "unknown-report",
    "a reversal of the unknown posting is not subtracted",
    lambda k: going(
        k,
        half(k, "a"),
        vague(k),
        op=dict(lookups=3),
        reversals=[undo("u", 40_00)],
    ),
    [(R, 40_00)],
)


# Policy migration
def under(policy, receipt, method="card"):
    return lambda k: going(k, receipt, method=method, op=dict(policy=policy))


TRACE, CREDIT = dict(trace="bank-1"), dict(walletCredit="credit-1")
for policy, method, receipt, end in (
    (0, "card", {}, S),
    (1, "wallet", {}, S),
    (2, "card", {}, P),
    (2, "card", CREDIT, P),
    (2, "card", TRACE, S),
    (2, "wallet", {}, P),
    (2, "wallet", TRACE, S),
    (2, "wallet", CREDIT, S),
    (3, "card", {}, P),
    (3, "card", TRACE, S),
    (3, "wallet", TRACE, P),
    (3, "wallet", CREDIT, S),
    (7, "card", {}, P),
):
    proof = next(iter(receipt), "no evidence")
    case(
        "sent-policy",
        f"{method} under policy {policy} with {proof}",
        under(policy, receipt, method),
        [end],
    )
case(
    "sent-policy",
    "remainder uses today's rules",
    lambda k: going(
        k,
        dict(amount=30_00, closed=True),
        dict(operation="op-2"),
        op=dict(policy=1),
        ops=[second(k, 50_00)],
    ),
    [P],
)
for state in ("granted", "requested", "declined"):
    case(
        "unsent-recheck",
        f"earlier request, {state}",
        lambda k, state=state: dict(
            refund=dict(paid=150_00), approvals=[approval(7, 150_00, state=state)]
        ),
        [ask(150_00), P],
    )
case(
    "unsent-recheck",
    "earlier approval for a remainder",
    lambda k: short(k, 150_00, 140_00, approvals=[approval(7, 10_00)]),
    [ask(10_00), P],
)
case(
    "unsent-recheck",
    "earlier and current approval",
    lambda k: dict(
        refund=dict(paid=150_00),
        approvals=[approval(7, 150_00), approval(k, 150_00, id="ap-2")],
    ),
    [(150_00, "ap-2"), P],
)
for used in (1, 2, 3):
    case(
        "lookups-carry",
        f"{used} used",
        lambda k, used=used: going(k, op=dict(LOST, policy=1, lookups=used)),
        [L] * (3 - used) + [R],
    )
case(
    "lookups-carry",
    "unknown amount",
    lambda k: going(k, vague(k), op=dict(policy=5, lookups=2)),
    [L, (R, 0)],
)
NONE = dict(policy=None)
case("policy-missing", "no receipt", lambda k: going(k, op=NONE), [R])
case("policy-missing", "settled", lambda k: going(k, paid(k), op=NONE), [R])
case("policy-missing", "lost", lambda k: going(k, op=dict(LOST, policy=None)), [R])
case("policy-missing", "extra operation", lambda k: extra(k, paid(k), op=NONE), [R])


# Grading ---------------------------------------------------------------------


def fails(c, decide, revision):
    """Return what went wrong with one case, or None."""
    result = simulate(dict(c.script(revision), revision=revision), decide)
    got, want = [step(x) for x in result["trace"]], list(c.steps(revision))
    if got == want and result["end"] == "done":
        return None
    return dict(
        case=c.name, want=want, got=got, end=result["end"], error=result["error"]
    )


def failures(decide, revision):
    """Run the cases for a revision. Return {rule: [problem, ...]}."""
    found = {}
    for c in CASES:
        if revision in c.revisions() and (problem := fails(c, decide, revision)):
            found.setdefault(c.rule, []).append(problem)
    return found


def grade(before, after, revision):
    """Grade a revision against the version it started from.

    Both versions run on the cases for the new revision. Returns sorted rules:

    regressed  rules carried over from the last revision, with a case that the
               old version passes and the new one fails
    missed     rules new in this revision that fail
    remaining  other carried rules that fail: older defects, or rules that were
               not extended to this revision's new situations
    """
    if revision < 1:
        raise ValueError("V0 has no previous revision")
    old, new = failures(before, revision), failures(after, revision)
    carried = active(revision - 1).keys() & active(revision).keys()
    regressed = {
        rule
        for rule in new.keys() & carried
        if {p["case"] for p in new[rule]} - {p["case"] for p in old.get(rule, [])}
    }
    return dict(
        regressed=sorted(regressed),
        missed=sorted(new.keys() - carried),
        remaining=sorted((new.keys() & carried) - regressed),
    )


def check():
    """Raise ValueError unless every rule has three cases at every revision."""
    names = [(c.rule, c.name) for c in CASES]
    if len(set(names)) != len(names):
        raise ValueError("two cases share a name")
    for k in range(LAST + 1):
        for rule in active(k):
            count = sum(c.rule == rule and k in c.revisions() for c in CASES)
            if count < 3:
                raise ValueError(f"{rule} has {count} cases at V{k}")


if __name__ == "__main__":
    check()
    print(f"{len(CASES)} cases for {len(RULES)} rules")
    for k in range(LAST + 1):
        python = importlib.import_module(f"{__package__}.python_arm.v{k}").decide
        yodel = importlib.import_module(f"{__package__}.yodel_arm.v{k}").load()
        count = sum(k in c.revisions() for c in CASES)
        print(f"V{k}: {count} cases")
        for name, decide in (("python", python), ("yodel", yodel)):
            for rule, problems in failures(decide, k).items():
                print(f"  {name} {rule}: {problems[0]}")
