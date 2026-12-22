from yodel import Package, Declaration
from yodel.builder import Goal, Action, Approval, Policy, Allow, Evidence

package = Package(
    "returns",
    "returns.core",
    (
        Policy(
            name="Protection",
            limits={
                "elapsedSeconds": 1209600,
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
            },
            invariants=("history.clear", "history.complete"),
            prohibit=(),
            approvals=(),
            scope="objective",
        ),
        Goal(
            name="ReturnShoes",
            input="t: OrderLine",
            subject="t.subject",
            policy="Protection",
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
                    prefer=(),
                    track=("p.order", "p.line", "p.payment"),
                    limits={},
                ),
            ),
            confirm=("history.verified",),
        ),
        Declaration(
            kind="strategy", name="Direct", body="for ReturnShoes { graph Workflow }"
        ),
        Declaration(
            kind="claim",
            name="Once",
            body="(intent: EntityRef<Intent>) { suppress 1209600s }",
        ),
        Declaration(
            kind="fact",
            name="Current",
            body="for intent: EntityRef<Intent> returns ReturnOption from Catalog",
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
            ),
            confirm=(
                "e.posted and e.original and e.net == $80 and e.payment == p.payment and e.line == p.line",
            ),
        ),
        Action(
            name="OpenReturn",
            input="p: ReturnOption",
            observes="e: PostedRefund",
            effects=("disclose", "external", "irreversible", "write"),
            authority="Submit",
            require=("fresh(Current(p.intent), 48h)",),
            approval=Approval(
                role="Principal",
                expires="30m",
                when="p.fee > $0",
            ),
            acquire="Once(p.intent)",
            capabilities=(
                "AtomicGuard",
                "AuthoritativeProof",
                "IntentCoverage",
                "OperationLookup",
            ),
            confirm=("Proof(p, e)",),
            profile="SingleAttempt",
        ),
        Declaration(kind="connector", name="Provider", body="{ manifest Contract }"),
        Declaration(
            kind="binding",
            name="OpenReturn",
            body="{ connector Provider implementation Synthetic }",
        ),
    ),
)
