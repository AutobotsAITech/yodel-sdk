"""Synthetic airlines, hotels, shops, a calendar and a bank. Nothing here is real."""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from yodel import USD, Data
from yodel.policy import stamp

START = datetime(2027, 3, 1, 15, tzinfo=timezone.utc)
TENANT = "home"


def ref(kind: str, id: str) -> Data:
    return dict(id=id, type=kind, tenant=TENANT, catalog="concierge")


def parse(instant: str) -> datetime:
    return datetime.fromisoformat(instant)


def usd(value: Decimal | str | int) -> str:
    return str(USD(Decimal(value)))


# flight, stops, leaves at (UTC), hours, base, fees, refundable
FARES = [
    ("TP 210", 0, 22, 7, "512", "88", True),
    ("TP 218", 1, 14, 11, "338", "62", False),
    ("XQ 9", 2, 9, 19, "221", "54", False),
]
# hotel, sleeps, rating, a night, fees, refundable
ROOMS = [
    ("Casa do Rio", 2, "4.6", "142", "38", True),
    ("Hotel Alfama", 2, "4.1", "118", "24", False),
    ("Hostel Sol", 1, "3.9", "41", "6", True),
]
# seller, rating, known, days to deliver, shipping, subscription, prices
SHOPS = [
    ("Corner Goods", "4.7", True, 2, "4.5", False, "1"),
    ("BargainBarn", "2.9", False, 6, "0", False, "0.6"),
    ("Refill Club", "4.4", False, 2, "0", True, "0.7"),
    ("Parcel & Co", "4.3", False, 3, "6", False, "0.9"),
]
GOODS = {
    "travel adapter": "18",
    "packing cubes": "24",
    "umbrella": "21",
    "noise-canceling headphones": "240",
    "coffee beans": "16",
}


class World:
    """What the outside knows. Tests change `prices` and `fault` between steps."""

    def __init__(self) -> None:
        self.now = START
        self.zone = ZoneInfo("America/New_York")
        self.budget = Decimal(2500)
        self.held: dict[str, Decimal] = {}
        self.passport = datetime(2031, 5, 1, tzinfo=timezone.utc)
        self.blocks = [
            self.block("standup", date(2027, 3, 4), 9, 10),
            self.block("dentist", date(2027, 3, 4), 11, 12),
        ]
        self.prices = Decimal(1)
        # The next request is "refused", "lost" on the way there, answered "late",
        # "overcharged" or, for a refund, "underpaid".
        self.fault: str | None = None
        # The same for the next request of one kind, such as "BookStay".
        self.faults: dict[str, str] = {}
        self.sent: list[tuple[str, str, Data]] = []
        self.records: dict[str, tuple[datetime, Data]] = {}

    def local(self, day: date, hour: int) -> str:
        return stamp(datetime.combine(day, time(hour), self.zone))

    def block(self, event: str, day: date, start: int, end: int) -> Data:
        return dict(
            event=event, starts=self.local(day, start), ends=self.local(day, end)
        )

    def remaining(self) -> str:
        return usd(self.budget - sum(self.held.values()))

    def fares(self, r: Data) -> list[Data]:
        found = []
        for day, origin, to in [
            (r["depart"], r["origin"], r["destination"]),
            (r["back"], r["destination"], r["origin"]),
        ]:
            for flight, stops, hour, hours, base, fees, refundable in FARES:
                at = datetime.combine(date.fromisoformat(day), time(hour), timezone.utc)
                n = int(r["travelers"])
                price = (Decimal(base) * self.prices * n).quantize(Decimal("0.01"))
                found.append(
                    dict(
                        id=f"{flight.replace(' ', '')}-{day}",
                        trip=r["trip"],
                        flight=flight,
                        origin=origin,
                        destination=to,
                        day=day,
                        departs=stamp(at),
                        arrives=stamp(at + timedelta(hours=hours)),
                        stops=str(stops),
                        travelers=r["travelers"],
                        international=True,
                        refundable=refundable,
                        base=usd(price),
                        fees=usd(Decimal(fees) * n),
                        total=usd(price + Decimal(fees) * n),
                    )
                )
        return found

    def rooms(self, r: Data) -> list[Data]:
        start, end = (date.fromisoformat(r[k]) for k in ("depart", "back"))
        found = []
        for hotel, sleeps, rating, night, fees, refundable in ROOMS:
            base = Decimal(night) * (end - start).days
            found.append(
                dict(
                    id=hotel.replace(" ", ""),
                    trip=r["trip"],
                    hotel=hotel,
                    city=r["destination"],
                    checkIn=r["depart"],
                    checkOut=r["back"],
                    sleeps=str(sleeps),
                    rating=rating,
                    refundable=refundable,
                    base=usd(base),
                    fees=usd(fees),
                    total=usd(base + Decimal(fees)),
                )
            )
        return found

    def carts(self, r: Data) -> list[Data]:
        if any(i not in GOODS for i in r["items"]):
            return []
        found = []
        for seller, rating, known, days, shipping, subscription, rate in SHOPS:
            lines = [
                dict(
                    item=i,
                    quantity="1",
                    price=usd(
                        (Decimal(GOODS[i]) * Decimal(rate) * self.prices).quantize(
                            Decimal("0.01")
                        )
                    ),
                )
                for i in r["items"]
            ]
            goods = sum(Decimal(x["price"]) for x in lines)
            # A date, so that the same offer reads the same from one minute to the next.
            today = self.now.replace(hour=0, minute=0, second=0, microsecond=0)
            tax = (goods * Decimal("0.08")).quantize(Decimal("0.01"))
            found.append(
                dict(
                    id=seller.replace(" ", ""),
                    errand=r["errand"],
                    seller=seller,
                    rating=rating,
                    known=known,
                    lines=lines,
                    shipping=usd(shipping),
                    tax=usd(tax),
                    total=usd(goods + tax + Decimal(shipping)),
                    arrives=stamp(today + timedelta(days=days)),
                    subscription=subscription,
                )
            )
        return found

    def terms(self, purchase: str) -> Data | None:
        """What the merchant gives back for something bought here."""
        found = self.records.get(purchase)
        if not found:
            return None
        _, sold = found
        c = sold["candidate"]
        # A nonrefundable booking gives back its fees only.
        paid = Decimal(c["total"])
        back = paid if c.get("refundable", True) else Decimal(c["fees"])
        return dict(
            id="terms-" + purchase[:8],
            description=c.get("flight") or c.get("hotel") or c["seller"],
            paid=usd(paid),
            fee=usd(paid - back),
            refund=usd(back),
            until=stamp(START + timedelta(days=30)),
        )

    def buyer(self, purchase: str) -> str:
        """Whose account the merchant sold it to."""
        _, sold = self.records[purchase]
        by: str = sold["by"]
        return by

    def send(self, operation: str, action: str, c: Data, by: str) -> str:
        """Carry out one request and answer "sent", "lost" or "refused"."""
        fault, self.fault = self.fault, None
        fault = self.faults.pop(action, fault)
        self.sent.append((operation, action, c))
        if fault == "refused":
            return "refused"
        if fault == "lost":
            return "lost"
        wait = dict(ReturnItem=timedelta(days=5)).get(action, timedelta())
        if fault == "late":
            wait = timedelta(minutes=5)
        charged = Decimal(c.get("total", 0)) + (20 if fault == "overcharged" else 0)
        refund = Decimal(c.get("refund", 0)) - (5 if fault == "underpaid" else 0)
        self.records[operation] = (
            self.now + wait,
            dict(
                action=action,
                candidate=c,
                by=by,
                charged=usd(charged),
                net=usd(refund),
            ),
        )
        if action in ("AddEvent", "MoveEvent"):
            self.blocks = [b for b in self.blocks if b["event"] != c["id"]]
            self.blocks.append(dict(event=c["id"], starts=c["starts"], ends=c["ends"]))
        return "lost" if fault == "late" else "sent"

    def trace(self, operation: str) -> tuple[bool, Data | None]:
        """Whether the provider's answer is final, and its receipt if there is one."""
        if operation not in self.records:
            return True, None
        at, done = self.records[operation]
        if at > self.now:
            return False, None
        c, action = done["candidate"], done["action"]
        head: Data = dict(operation=operation)
        if action in ("BookFlight", "BookStay"):
            more = dict(trip=c["trip"], offer=c["id"], confirmed=True)
            return True, head | more | dict(charged=done["charged"])
        if action == "PlaceOrder":
            more = dict(errand=c["errand"], cart=c["id"], accepted=True)
            return True, head | more | dict(charged=done["charged"])
        if action in ("AddEvent", "MoveEvent"):
            kept = {k: c[k] for k in ("event", "starts", "ends", "guests")}
            return True, head | kept | dict(saved=True)
        what = {k: c[k] for k in ("purchase", "trip", "booking") if k in c}
        return True, head | what | dict(net=done["net"], posted=True)

