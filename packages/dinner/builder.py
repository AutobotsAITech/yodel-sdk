from yodel import Package, Declaration
from yodel.builder import Field, Record, Goal, Action, Approval, Allow, Evidence

package = Package(
    "dinner",
    "dinner.core",
    (
        Goal(
            name="ReserveDinner",
            input="t: DinnerRequest",
            subject="t.subject",
            require=("history.clear", "history.complete"),
            limits={
                "elapsed": "4h",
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
                ),
            ),
        ),
        Declaration(
            kind="strategy", name="Direct", body="for ReserveDinner { graph Workflow }"
        ),
        Declaration(
            kind="claim",
            name="Once",
            body="(intent: Intent) { suppress 4h }",
        ),
        Declaration(
            kind="fact",
            name="Current",
            body="for intent: Intent returns TableOffer from Catalog",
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
                "e.active and e.seats == 4 and e.slotTime == p.slotTime and e.fee == p.fee",
            ),
        ),
        Action(
            name="ReserveTable",
            input="p: TableOffer",
            require=("fresh(Current(p.intent), 4h)",),
            approval=Approval(
                role="Principal",
                expires="30m",
                when="p.fee > $25",
            ),
            acquire="Once(p.intent)",
            confirm="Proof",
        ),
        Record(
            "TableOffer",
            {
                "restaurant": Field(
                    unchecked="Any restaurant satisfying the dinner constraints is eligible."
                ),
                "slot": Field(
                    unchecked="The policy checks the slot time and the receipt identifies the offer."
                ),
            },
        ),
    ),
)
