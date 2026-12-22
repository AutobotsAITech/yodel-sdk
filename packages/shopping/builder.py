from yodel import Package, Declaration
from yodel.builder import Goal, Action, Approval, Policy, Allow, Evidence

package = Package(
    "shopping",
    "shopping.core",
    (
        Policy(
            name="Protection",
            limits={
                "elapsedSeconds": 7200,
                "activeSeconds": 300,
                "steps": 64,
                "reads": 40,
                "interruptions": 2,
                "writes": 1,
                "disclosures": 1,
                "contacts": 1,
                "clarifications": 1,
                "replans": 0,
                "tokens": 0,
                "inferenceCost": "$0",
                "lookups": 3,
                "refreshes": 1,
                "candidateChecks": 2,
                "updates": 16,
                "spend": "$300",
            },
            invariants=("history.clear", "history.complete"),
            prohibit=(),
            approvals=(),
        ),
        Goal(
            name="BuyHeadphones",
            input="t: PurchaseRequest",
            subject="t.subject",
            policy="Protection",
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
                    track=("p.seller", "p.item", "p.quote", "p.stock"),
                    limits={},
                ),
            ),
            confirm=("history.verified",),
        ),
        Declaration(
            kind="strategy", name="Direct", body="for BuyHeadphones { graph Workflow }"
        ),
        Declaration(
            kind="claim",
            name="Once",
            body="(intent: EntityRef<Intent>) { suppress 2h }",
        ),
        Declaration(
            kind="fact",
            name="Current",
            body="for intent: EntityRef<Intent> returns DeliveredPrice from Catalog",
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
            ),
            confirm=("e.accepted and e.commitment == p.total and e.quantity == 1",),
        ),
        Action(
            name="Checkout",
            input="p: DeliveredPrice",
            observes="e: AcceptedOrder",
            authority="Submit",
            require=("fresh(Current(p.intent), 60m)",),
            approval=Approval(
                role="Principal",
                expires="30m",
                when="p.total > $250",
            ),
            acquire="Once(p.intent)",
            confirm=("Proof(p, e)",),
        ),
    ),
)
