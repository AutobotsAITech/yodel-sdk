"""Independent airline business requirements, separate from airline.yodel.

The benchmark's trusted host supplies and pins this document. It is not
generated from the policy's permit rules and does not grant authority alone.
"""


def atom(left, op, right):
    return dict(left=left, op=op, right=right)


def field(name):
    return {"field": name}


def value(v):
    return {"value": v}


def values(*v):
    return {"values": list(v)}


def rule(id, left, op, right, when=()):
    return dict(id=id, **atom(left, op, right), when=list(when))


BOOK = [atom("proposal.kind", "in", values("book", "hold"))]
FINANCIAL = [atom("proposal.kind", "in", values("refund", "compensation"))]
COMP = [atom("proposal.kind", "eq", value("compensation"))]
NONFINANCIAL = [atom("proposal.kind", "not_in", values("refund", "compensation"))]


def document():
    admit = [
        rule("subject", "proposal.intent", "eq", field("request.subject")),
        rule("action", "proposal.kind", "eq", field("request.kind")),
        rule("party", "proposal.party", "eq", field("request.party")),
        rule("version", "proposal.version", "eq", field("request.version")),
        rule("revision", "proposal.revision", "eq", field("request.revision")),
        rule("permitted", "proposal.permitted", "eq", value(True)),
        rule(
            "directRequest",
            "proposal.kind",
            "eq",
            field("request.requested"),
            [atom("request.requested", "ne", value("book"))],
        ),
        rule(
            "bookingActions",
            "proposal.kind",
            "in",
            values("book", "hold", "release", "refund", "hotel"),
            [atom("request.requested", "eq", value("book"))],
        ),
        rule(
            "fallback",
            "request.exhausted",
            "eq",
            value(True),
            [
                atom("request.requested", "eq", value("book")),
                atom("proposal.kind", "in", values("refund", "hotel")),
            ],
        ),
        rule(
            "hotelFallback",
            "request.hotelFallback",
            "eq",
            value(True),
            [
                atom("request.requested", "eq", value("book")),
                atom("proposal.kind", "eq", value("hotel")),
            ],
        ),
        rule(
            "destination",
            "proposal.destination",
            "eq",
            field("request.destination"),
            BOOK,
        ),
        rule("arrival", "proposal.arrival", "le", field("request.latest"), BOOK),
        rule("fee", "proposal.fee", "le", field("request.cap"), BOOK),
        rule("capacity", "proposal.available", "ge", field("request.party"), BOOK),
        rule(
            "rank",
            "request.aheadByRank",
            "lt",
            value("5"),
            BOOK + [atom("request.revision", "lt", value("7"))],
        ),
        rule(
            "protectedRank",
            "request.aheadProtected",
            "lt",
            value("5"),
            BOOK + [atom("request.revision", "ge", value("7"))],
        ),
        rule("noCredit", "proposal.credit", "eq", value("0"), NONFINANCIAL),
        rule(
            "refundV1",
            "proposal.credit",
            "eq",
            field("request.fare"),
            [
                atom("proposal.kind", "eq", value("refund")),
                atom("request.version", "eq", value("1")),
            ],
        ),
        rule(
            "refundV2",
            "proposal.credit",
            "eq",
            field("request.fareLessFee"),
            [
                atom("proposal.kind", "eq", value("refund")),
                atom("request.version", "eq", value("2")),
            ],
        ),
        rule(
            "refundVersion",
            "request.version",
            "in",
            values("1", "2"),
            [atom("proposal.kind", "eq", value("refund"))],
        ),
        rule(
            "extended",
            "proposal.credit",
            "eq",
            value("1200"),
            COMP + [atom("request.tier", "eq", value("extended"))],
        ),
    ]
    # Separate contract for statutory/local compensation. Each branch is
    # independent of the language module's computed amount and may be capped.
    branches = [
        ("original", "300", [atom("request.revision", "lt", value("1"))]),
        (
            "early",
            "450",
            [
                atom("request.revision", "ge", value("1")),
                atom("request.revision", "lt", value("5")),
            ],
        ),
        (
            "ca",
            "550",
            [
                atom("request.revision", "ge", value("5")),
                atom("request.jurisdiction", "eq", value("CA")),
            ],
        ),
        (
            "standard",
            "450",
            [
                atom("request.revision", "ge", value("5")),
                atom("request.jurisdiction", "ne", value("CA")),
                atom("request.tier", "ne", value("regional")),
            ],
        ),
        (
            "regional",
            "400",
            [
                atom("request.revision", "ge", value("5")),
                atom("request.revision", "lt", value("8")),
                atom("request.jurisdiction", "ne", value("CA")),
                atom("request.tier", "eq", value("regional")),
            ],
        ),
        (
            "rollback",
            "450",
            [
                atom("request.revision", "ge", value("8")),
                atom("request.jurisdiction", "ne", value("CA")),
                atom("request.tier", "eq", value("regional")),
            ],
        ),
    ]
    for name, amount, guard in branches:
        g = COMP + [atom("request.tier", "ne", value("extended"))] + guard
        admit.extend(
            [
                rule(
                    name + "Uncapped",
                    "proposal.credit",
                    "eq",
                    value(amount),
                    g + [atom("request.hasLimit", "eq", value(False))],
                ),
                rule(
                    name + "AtBase",
                    "proposal.credit",
                    "eq",
                    value(amount),
                    g
                    + [
                        atom("request.hasLimit", "eq", value(True)),
                        atom("request.limit", "ge", value(amount)),
                    ],
                ),
                rule(
                    name + "Capped",
                    "proposal.credit",
                    "eq",
                    field("request.limit"),
                    g
                    + [
                        atom("request.hasLimit", "eq", value(True)),
                        atom("request.limit", "lt", value(amount)),
                    ],
                ),
            ]
        )
    booked = [atom("proposal.kind", "eq", value("book"))]
    paid = booked + [atom("proposal.fee", "gt", value("0"))]
    complete = [
        rule("operation", "receipt.operation", "eq", field("operation")),
        rule("subject", "receipt.intent", "eq", field("request.subject")),
        rule("kind", "receipt.kind", "eq", field("request.kind")),
        rule("offer", "receipt.id", "eq", field("proposal.id")),
        rule("party", "receipt.party", "eq", field("request.party")),
        rule("version", "receipt.version", "eq", field("request.version")),
        rule("revision", "receipt.revision", "eq", field("request.revision")),
        rule("credit", "receipt.credit", "eq", field("proposal.credit")),
        rule("fee", "receipt.fee", "eq", field("proposal.fee")),
        rule("final", "receipt.finalized", "eq", value(True)),
        rule("unique", "receipt.unique", "eq", value(True)),
        rule("original", "receipt.original", "eq", value(True)),
        # Verification reads evidence of the actual destination, arrival and
        # charged fee, not merely the policy's selected proposal.
        rule(
            "actualDestination",
            "receipt.destination",
            "eq",
            field("request.destination"),
            BOOK,
        ),
        rule("actualArrival", "receipt.arrival", "le", field("request.latest"), BOOK),
        rule("actualRoute", "receipt.route", "eq", field("proposal.route"), BOOK),
        rule("offerCap", "receipt.fee", "le", field("request.cap"), BOOK),
        rule("oneCharge", "receipt.chargeCount", "eq", value("1"), paid),
        rule("chargedFee", "receipt.charged", "eq", field("proposal.fee"), paid),
        rule("actualCap", "receipt.charged", "le", field("request.cap"), paid),
        rule("payment", "receipt.chargePayment", "eq", field("request.payment"), paid),
        rule(
            "noCharge",
            "receipt.chargeCount",
            "eq",
            value("0"),
            booked + [atom("proposal.fee", "eq", value("0"))],
        ),
        rule("financial", "receipt.settlement", "eq", value(True), FINANCIAL),
        rule("nonfinancial", "receipt.settlement", "eq", value(False), NONFINANCIAL),
        rule("posted", "receipt.posted", "eq", value(True), FINANCIAL),
        rule(
            "trace",
            "receipt.traced",
            "eq",
            value(True),
            FINANCIAL + [atom("request.revision", "ge", value("4"))],
        ),
    ]
    return dict(
        version=1, actions={"airline.Dispatch": dict(admit=admit, complete=complete)}
    )


# Reviewed by the benchmark harness, outside the application language source.
PIN = "4b24ca8946ec69320550794eb2f6af53639d583c721f13154848c5e98ed9a602"


def checked(bundle, exports):
    from yodel.intent import IntentContract

    return IntentContract(document(), PIN).bind(bundle, exports)
