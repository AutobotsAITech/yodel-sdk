"""Write each policy's exports from one description of the types.

A module imports one package and a package can't take types from another, so this
is what keeps the wallet the same in all four. Run it after changing a type. Rules
and steps are in `module.yodel` and don't need it.
"""

import json
from pathlib import Path

import yodel as y
from yodel.project import relock

ROOT = Path(__file__).resolve().parent
PROOF = "AtomicGuard AuthoritativeProof IntentCoverage OperationLookup".split()

POLICIES = dict(
    trip=dict(
        goal="BookTrip",
        entities=["Trip", "Person"],
        role="Traveler",
        issuers=dict(
            Airline="Fare",
            Hotels="Room",
            Documents="Passport",
            Household="Money",
            Bookings="Booking",
            Merchants="Reversal",
            Payments="Credit",
        ),
        writes=dict(
            BookFlight=dict(sent=["flight", "travelers"], spend="total"),
            BookStay=dict(sent=["hotel", "checkIn", "checkOut"], spend="total"),
            CancelFlight=dict(sent=["booking"], liability="fee"),
            CancelStay=dict(sent=["booking"], liability="fee"),
        ),
        agent=True,
        order=["total", "id"],
        enums=dict(Response=["Ignore", "Tell", "Rebook"]),
        records=dict(
            Request=dict(
                trip="EntityRef<Trip>",
                traveler="EntityRef<Person>",
                origin="Text",
                destination="Text",
                depart="Date",
                back="Date",
                travelers="Int64",
                limit="USD",
                undoLimit="USD",
            ),
            Fare=dict(
                id="Text",
                trip="EntityRef<Trip>",
                flight="Text",
                origin="Text",
                destination="Text",
                day="Date",
                departs="Instant",
                arrives="Instant",
                stops="Int64",
                travelers="Int64",
                international="Bool",
                refundable="Bool",
                base="USD",
                fees="USD",
                total="USD",
            ),
            Room=dict(
                id="Text",
                trip="EntityRef<Trip>",
                hotel="Text",
                city="Text",
                checkIn="Date",
                checkOut="Date",
                sleeps="Int64",
                rating="Decimal",
                refundable="Bool",
                base="USD",
                fees="USD",
                total="USD",
            ),
            Passport=dict(person="EntityRef<Person>", expires="Instant"),
            Booking=dict(
                operation="Text",
                trip="EntityRef<Trip>",
                offer="Text",
                charged="USD",
                confirmed="Bool",
            ),
            Reversal=dict(
                id="Text",
                trip="EntityRef<Trip>",
                booking="Text",
                description="Text",
                paid="USD",
                fee="USD",
                refund="USD",
                until="Instant",
            ),
            Credit=dict(
                operation="Text",
                trip="EntityRef<Trip>",
                booking="Text",
                net="USD",
                posted="Bool",
            ),
            FlightStatus=dict(cancelled="Bool", delay="Duration", slack="Duration"),
        ),
    ),
    shopping=dict(
        goal="BuyThings",
        entities=["Errand", "Person"],
        role="Buyer",
        issuers=dict(Shops="Cart", Household="Money", Orders="Order"),
        writes=dict(PlaceOrder=dict(sent=["seller", "lines"], spend="total")),
        agent=True,
        order=["total", "id"],
        enums={},
        records=dict(
            Request=dict(
                errand="EntityRef<Errand>",
                buyer="EntityRef<Person>",
                items="List<Text>",
                limit="USD",
                needBy="Instant",
            ),
            Line=dict(item="Text", quantity="Int64", price="USD"),
            Cart=dict(
                id="Text",
                errand="EntityRef<Errand>",
                seller="Text",
                rating="Decimal",
                known="Bool",
                lines="List<Line>",
                shipping="USD",
                tax="USD",
                total="USD",
                arrives="Instant",
                subscription="Bool",
            ),
            Order=dict(
                operation="Text",
                errand="EntityRef<Errand>",
                cart="Text",
                charged="USD",
                accepted="Bool",
            ),
        ),
    ),
    calendar=dict(
        goal="ArrangeTime",
        entities=["Event", "Person"],
        role="Owner",
        issuers=dict(Calendar="Day", Events="Entry"),
        writes=dict(
            AddEvent=dict(sent=["title", "starts", "ends", "guests"]),
            MoveEvent=dict(sent=["title", "starts", "ends", "guests"]),
        ),
        agent=False,
        order=["starts", "id"],
        reversible=True,
        enums={},
        records=dict(
            Span=dict(starts="Instant", ends="Instant"),
            Request=dict(
                event="EntityRef<Event>",
                owner="EntityRef<Person>",
                title="Text",
                length="Duration",
                windows="List<Span>",
                guests="List<Text>",
                fixed="Bool",
            ),
            Slot=dict(
                id="Text",
                event="EntityRef<Event>",
                owner="EntityRef<Person>",
                title="Text",
                starts="Instant",
                ends="Instant",
                guests="List<Text>",
            ),
            Block=dict(event="Text", starts="Instant", ends="Instant"),
            Day=dict(owner="EntityRef<Person>", blocks="List<Block>"),
            Entry=dict(
                operation="Text",
                event="EntityRef<Event>",
                starts="Instant",
                ends="Instant",
                guests="List<Text>",
                saved="Bool",
            ),
        ),
    ),
    aftercare=dict(
        goal="UndoPurchase",
        entities=["Purchase", "Person"],
        role="Owner",
        issuers=dict(Merchants="Reversal", Payments="Credit"),
        writes=dict(
            CancelBooking=dict(sent=["purchase"]),
            ReturnItem=dict(sent=["purchase"]),
        ),
        agent=False,
        order=["fee", "id"],
        enums={},
        records=dict(
            Request=dict(
                purchase="EntityRef<Purchase>",
                owner="EntityRef<Person>",
                feeLimit="USD",
            ),
            Reversal=dict(
                id="Text",
                purchase="EntityRef<Purchase>",
                owner="EntityRef<Person>",
                description="Text",
                paid="USD",
                fee="USD",
                refund="USD",
                until="Instant",
            ),
            Credit=dict(
                operation="Text",
                purchase="EntityRef<Purchase>",
                net="USD",
                posted="Bool",
            ),
        ),
    ),
)
MONEY = dict(owner="EntityRef<Person>", remaining="USD")


def build(name: str) -> y.Data:
    p = POLICIES[name]
    pkg = y.Package(name, root=ROOT)
    ex = pkg.exports
    for entity in p["entities"]:
        pkg.entity(entity)
    ex.update(roles=[p["role"]], authorities=["Act", "Read"])
    for enum, members in p["enums"].items():
        ex["enums"][pkg.register(enum)] = members
    for record, fields in p["records"].items():
        pkg.define(record, fields)
    if "Money" in p["issuers"].values():
        pkg.define("Money", MONEY)
    pkg.define("History", dict(clear="Bool", verified="Bool"))
    for issuer, ty in p["issuers"].items():
        pkg.fact(issuer, ty)

    subject = next(iter(p["records"]["Request"].values()))
    for read in ("Look", "Lookup"):
        ex["readActions"][pkg.register(read)] = dict(
            input=subject,
            observes="State",  # The workflow makes this type.
            effect=["internal", "read"],
            profile="ReadOnly",
            maxAttempts="1",
            retries="0",
            onUnknown="stop",
            authority="Read",
            cost=dict(reads="1", steps="1"),
        )
    for action, w in p["writes"].items():
        undo = "reversible" if p.get("reversible") else "irreversible"
        amounts = {k: w[k] for k in ("spend", "liability") if k in w}
        pkg.manifest(
            action + "Provider",
            dict(
                mode="SIMULATION_ONLY",
                profile="SingleAttempt",
                effect=["external", undo, "write"],
                requires=[f"{name}.core.{c}" for c in PROOF],
                implementations={"Synthetic" + action: f"{name}.{action}"},
                costs=dict(writes="1", steps="1"),
                permittedFields=w["sent"],
            )
            | (dict(amounts=amounts) if amounts else {}),
        )
    pkg.outcome(p["goal"], tuple(p["order"]))

    if p["agent"]:
        # All the chooser sees: what was asked and the offers the rules accept.
        pkg.define("Shortlist", dict(wish="Text", offers="List<Text>"))
        pkg.define("Pick", dict(id="Text"))
        pkg.staff(
            y.AgentSpec(
                id="Chooser",
                version="1.0.0",
                runner="StructuredRunner",
                model="concierge.choose.v1",
                prompt="choose.txt",
                parameters={"temperature": "0"},
                input="Shortlist",
                output="Pick",
                projection=("wish", "offers"),
                limits=y.Limits(turns=1, tokens=2000, seconds=30),
            )
        )
    return y.decode(y.canonical(ex))


def main() -> None:
    for name in POLICIES:
        root = ROOT / name
        text = json.dumps(build(name), indent=2, sort_keys=True) + "\n"
        (root / "exports.json").write_text(text)
        (root / "yodel.toml").write_text(
            f'id = "{name}"\nversion = "1.0.0"\nmodules = ["module.yodel"]\n'
            'features = []\nsdk = ">=0.1,<0.2"\n'
        )
        print(name, relock(root)["changed"] and "changed" or "same")


if __name__ == "__main__":
    main()
