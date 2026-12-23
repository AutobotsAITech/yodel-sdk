"""What each policy looks up, proposes and says. Every rule stays in its module."""

from datetime import timedelta
from decimal import Decimal
from typing import Protocol

from yodel import Data, Request, digest
from yodel.policy import stamp

from world import World, parse, ref


def money(text: str) -> str:
    return f"${Decimal(text):,.2f}"


def when(instant: str, world: World) -> str:
    return parse(instant).astimezone(world.zone).strftime("%a %b %-d, %-I:%M %p")


class Book(Protocol):
    """What the customer asked for and what was booked, from the desk's own records."""

    def task(self, id: str) -> Data: ...

    def bookings(self, trip: str) -> list[str]: ...


class Area:
    """One policy's side of the outside world. `p` is a task's own parameters."""

    policy: str
    # How long a request may take, and how long to wait between two looks at it.
    days = 2
    pace = timedelta(minutes=1)
    # The fact that holds what a customer can choose from.
    offers: str

    def request(self, world: World, p: Data) -> Data:
        raise NotImplementedError

    def look(self, world: World, fact: str, key: Data, book: "Book") -> list[Data]:
        """What the outside says about one key. `book` knows what was asked for."""
        raise NotImplementedError

    def options(self, r: Request, facts: dict[str, list[Data]]) -> list[Data]:
        return facts[self.offers]

    def say(self, world: World, c: Data) -> str:
        raise NotImplementedError

    def refund(self, c: Data) -> str:
        """What a cancellation gives back."""
        fee = f", keeping back {money(c['fee'])}" if c["fee"] != "0" else ""
        return f"{c['description']}, refunding {money(c['refund'])}{fee}"


class Trip(Area):
    policy = "trip"
    offers = "Fares"

    def request(self, world: World, p: Data) -> Data:
        keys = "origin destination depart back travelers limit undoLimit".split()
        return dict(
            trip=ref("Trip", p["trip"]),
            traveler=ref("Person", p["person"]),
            **{k: p[k] for k in keys},
        )

    def look(self, world: World, fact: str, key: Data, book: "Book") -> list[Data]:
        if fact == "Profile":
            return [dict(person=key, expires=stamp(world.passport))]
        if fact == "Wallet":
            return [dict(owner=key, remaining=world.remaining())]
        if fact == "Terms":
            found = {b: world.terms(b) for b in book.bookings(key["id"])}
            return [dict(t, trip=key, booking=b) for b, t in found.items() if t]
        asked = dict(book.task(key["id"]), trip=key)
        return world.fares(asked) if fact == "Fares" else world.rooms(asked)

    def options(self, r: Request, facts: dict[str, list[Data]]) -> list[Data]:
        if r.action == "BookFlight":
            return [f for f in facts["Fares"] if f["day"] == r.context["day"]]
        if r.action == "BookStay":
            return facts["Rooms"]
        return [t for t in facts["Terms"] if t["booking"] == r.context["booking"]]

    def say(self, world: World, c: Data) -> str:
        if "refund" in c:
            return self.refund(c)
        back = "refundable" if c["refundable"] else "nonrefundable"
        if "flight" in c:
            many = c["stops"] + " stops"
            stops = {"0": "nonstop", "1": "1 stop"}.get(c["stops"], many)
            return (
                f"{c['flight']} {c['origin']} to {c['destination']}, "
                f"{when(c['departs'], world)}, {stops}, {back}, {money(c['total'])}"
            )
        return (
            f"{c['hotel']} in {c['city']}, {c['checkIn']} to {c['checkOut']}, "
            f"rated {c['rating']}, {back}, {money(c['total'])}"
        )


class Shopping(Area):
    policy = "shopping"
    offers = "Carts"

    def request(self, world: World, p: Data) -> Data:
        return dict(
            errand=ref("Errand", p["id"]),
            buyer=ref("Person", p["person"]),
            items=p["items"],
            limit=p["limit"],
            needBy=p["needBy"],
        )

    def look(self, world: World, fact: str, key: Data, book: "Book") -> list[Data]:
        if fact == "Wallet":
            return [dict(owner=key, remaining=world.remaining())]
        return world.carts(dict(book.task(key["id"]), errand=key))

    def say(self, world: World, c: Data) -> str:
        items = ", ".join(x["item"] for x in c["lines"])
        new = "" if c["known"] else ", a shop you haven't used"
        return (
            f"{items} from {c['seller']}{new}, "
            f"by {when(c['arrives'], world)}, {money(c['total'])}"
        )


class Calendar(Area):
    policy = "calendar"
    offers = "Agenda"

    def request(self, world: World, p: Data) -> Data:
        keys = "title length windows guests fixed".split()
        return dict(
            event=ref("Event", p["id"]),
            owner=ref("Person", p["person"]),
            **{k: p[k] for k in keys},
        )

    def look(self, world: World, fact: str, key: Data, book: "Book") -> list[Data]:
        blocks = sorted(world.blocks, key=lambda b: (b["starts"], b["event"]))
        return [dict(owner=key, blocks=blocks)]

    def options(self, r: Request, facts: dict[str, list[Data]]) -> list[Data]:
        """Every half hour in the windows. The policy says which are free."""
        length = timedelta(milliseconds=int(r["length"]))
        found = []
        for w in r["windows"]:
            at, end = parse(w["starts"]), parse(w["ends"])
            while at + length <= end:
                found.append(
                    dict(
                        # The calendar knows an event by its title.
                        id=r["title"],
                        event=r["event"],
                        owner=r["owner"],
                        title=r["title"],
                        starts=stamp(at),
                        ends=stamp(at + length),
                        guests=r["guests"],
                    )
                )
                at += timedelta(minutes=30)
        return found

    def say(self, world: World, c: Data) -> str:
        guests = f", inviting {', '.join(c['guests'])}" if c["guests"] else ""
        return f"{c['title']}, {when(c['starts'], world)}{guests}"


class Aftercare(Area):
    policy = "aftercare"
    offers = "Terms"
    days = 30
    # Money can take weeks to arrive.
    pace = timedelta(days=1)

    def request(self, world: World, p: Data) -> Data:
        return dict(
            purchase=ref("Purchase", p["purchase"]),
            owner=ref("Person", p["person"]),
            feeLimit=p["limit"],
        )

    def look(self, world: World, fact: str, key: Data, book: "Book") -> list[Data]:
        found = world.terms(key["id"])
        if not found:
            return []
        # The merchant says who bought it, and not whoever is asking.
        owner = ref("Person", world.buyer(key["id"]))
        return [dict(found, purchase=key, owner=owner)]

    def say(self, world: World, c: Data) -> str:
        return self.refund(c)


AREAS: dict[str, Area] = dict(
    trip=Trip(), shopping=Shopping(), calendar=Calendar(), aftercare=Aftercare()
)
# What a task is called, its policy and the action it may propose.
TASKS = dict(
    flight=("trip", "BookFlight", "Book"),
    stay=("trip", "BookStay", "Book"),
    undo_flight=("trip", "CancelFlight", "Cancel"),
    undo_stay=("trip", "CancelStay", "Cancel"),
    buy=("shopping", "PlaceOrder", "Order"),
    add_event=("calendar", "AddEvent", "Add"),
    move_event=("calendar", "MoveEvent", "Move"),
    cancel=("aftercare", "CancelBooking", "Cancel"),
    return_item=("aftercare", "ReturnItem", "Return"),
)


def key(c: Data) -> str:
    """Tell one offer from another when a customer asks for a different one."""
    return digest([c["id"], c.get("starts")])
