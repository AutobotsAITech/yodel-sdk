from yodel import Package, Declaration
from yodel.builder import Goal, Action, Approval, Policy, Allow, Evidence

package = Package(
    "dinner",
    "dinner.core",
    (
        Policy(
            name="Protection",
            limits={
                "elapsedSeconds": 14400,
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
            name="ReserveDinner",
            input="t: DinnerRequest",
            subject="t.subject",
            policy="Protection",
            allow=(
                "Search",
                "Lookup",
                Allow(
                    action="ReserveTable",
                    alias="p",
                    require=(
                        "p.intent == t.subject",
                        "p.available",
                        "p.seats >= 4",
                        "p.miles <= 5.0",
                        'p.slotTime >= instant "2027-01-09T03:00:00Z"',
                        'p.slotTime < instant "2027-01-09T04:00:00Z"',
                    ),
                    prefer=("p.italian", "p.outdoor"),
                    track=("p.restaurant", "p.slot"),
                    limits={},
                ),
            ),
            confirm=("history.verified",),
        ),
        Declaration(
            kind="strategy", name="Direct", body="for ReserveDinner { graph Workflow }"
        ),
        Declaration(
            kind="claim",
            name="Once",
            body="(intent: EntityRef<Intent>) { suppress 14400s }",
        ),
        Declaration(
            kind="fact",
            name="Current",
            body="for intent: EntityRef<Intent> returns TableOffer from Catalog",
        ),
        Evidence(
            name="Proof",
            input="p: TableOffer",
            observes="e: Reservation",
            issuer="Restaurant",
            require=(
                "e.intent == p.intent",
                "e.version == p.version",
                "e.id == p.id",
                "e.complete and e.unique",
            ),
            confirm=(
                "e.active and e.seats == 4 and e.slotTime == p.slotTime and e.fee == p.fee",
            ),
        ),
        Action(
            name="ReserveTable",
            input="p: TableOffer",
            observes="e: Reservation",
            effects=("disclose", "external", "irreversible", "write"),
            authority="Submit",
            require=("fresh(Current(p.intent), 4h)",),
            approval=Approval(
                role="Principal",
                expires="30m",
                when="p.fee > $25",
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
            name="ReserveTable",
            body="{ connector Provider implementation Synthetic }",
        ),
    ),
)
