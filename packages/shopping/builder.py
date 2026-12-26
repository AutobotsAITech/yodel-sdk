from yodel import Package, Declaration
from yodel.builder import Field, Record, Goal, Action, Approval, Allow, Evidence

package = Package(
    "shopping",
    "shopping.core",
    (
        Goal(
            name="BuyHeadphones",
            input="t: PurchaseRequest",
            subject="t.subject",
            require=("history.clear", "history.complete"),
            limits={
                "elapsed": "2h",
                "steps": 64,
                "reads": 40,
                "interruptions": 2,
                "writes": 1,
                "disclosures": 1,
                "contacts": 1,
                "tokens": 0,
                "inferenceCost": "$0",
                "spend": "$300",
            },
            allow=(
                "Search",
                "Lookup",
                Allow(
                    action="Checkout",
                    alias="p",
                    require=(
                        "p.intent == t.subject",
                        "p.newItem",
                        "p.approved",
                        "p.inStock",
                        "p.noiseCanceling",
                        "p.quantity == 1",
                        "p.total <= $300",
                    ),
                    prefer=('p.brand in ["Sony","Bose"]',),
                ),
            ),
        ),
        Declaration(
            kind="strategy", name="Direct", body="for BuyHeadphones { graph Workflow }"
        ),
        Declaration(
            kind="claim",
            name="Once",
            body="(intent: Intent) { suppress 2h }",
        ),
        Declaration(
            kind="fact",
            name="Current",
            body="for intent: Intent returns DeliveredPrice from Catalog",
        ),
        Evidence(
            name="Proof",
            input="p: DeliveredPrice",
            observes="e: AcceptedOrder",
            issuer="Merchant",
            require=(
                "e.intent == p.intent",
                "e.version == p.version",
                "e.id == p.id",
                "e.complete and e.unique",
                "e.accepted and e.commitment == p.total and e.quantity == 1",
            ),
        ),
        Action(
            name="Checkout",
            input="p: DeliveredPrice",
            require=("fresh(Current(p.intent), 60m)",),
            approval=Approval(
                role="Principal",
                expires="30m",
                when="p.total > $250",
            ),
            acquire="Once(p.intent)",
            confirm="Proof",
        ),
        Record(
            "DeliveredPrice",
            {
                "item": Field(
                    unchecked="This goal accepts any approved noise-canceling headphones."
                ),
                "seller": Field(
                    unchecked="The catalog supplies the approved offer. No seller preference applies."
                ),
                "quote": Field(
                    unchecked="The current catalog row and its version pin the quote."
                ),
                "stock": Field(
                    unchecked="The inStock flag determines availability for this single unit."
                ),
            },
        ),
    ),
)
