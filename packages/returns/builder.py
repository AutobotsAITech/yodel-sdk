from yodel import Package, Declaration
from yodel.builder import Field, Record, Goal, Action, Approval, Allow, Evidence

package = Package(
    "returns",
    "returns.core",
    (
        Goal(
            name="ReturnShoes",
            input="t: OrderLine",
            subject="t.subject",
            require=("history.clear", "history.complete"),
            limits={
                "elapsed": "336h",
                "steps": 64,
                "reads": 40,
                "interruptions": 2,
                "writes": 1,
                "disclosures": 1,
                "contacts": 1,
                "tokens": 0,
                "inferenceCost": "$0",
            },
            allow=(
                "Search",
                "Lookup",
                Allow(
                    action="OpenReturn",
                    alias="p",
                    require=(
                        "p.intent == t.subject",
                        "p.eligible",
                        "p.original",
                        "p.refund == $80",
                    ),
                ),
            ),
        ),
        Declaration(
            kind="strategy", name="Direct", body="for ReturnShoes { graph Workflow }"
        ),
        Declaration(
            kind="claim",
            name="Once",
            body="(intent: Intent) { suppress 14d }",
        ),
        Declaration(
            kind="fact",
            name="Current",
            body="for intent: Intent returns ReturnOption from Catalog",
        ),
        Evidence(
            name="Proof",
            input="p: ReturnOption",
            observes="e: PostedRefund",
            issuer="PaymentLedger",
            require=(
                "e.intent == p.intent",
                "e.version == p.version",
                "e.id == p.id",
                "e.complete and e.unique",
                "e.posted and e.original and e.net == $80 and e.payment == p.payment and e.line == p.line",
            ),
        ),
        Action(
            name="OpenReturn",
            input="p: ReturnOption",
            require=("fresh(Current(p.intent), 48h)",),
            approval=Approval(
                role="Principal",
                expires="30m",
                when="p.fee > $0",
            ),
            acquire="Once(p.intent)",
            confirm="Proof",
        ),
        Record(
            "ReturnOption",
            {
                "order": Field(
                    unchecked="The subject identifies the return and the receipt must match the line and payment."
                ),
            },
        ),
    ),
)
