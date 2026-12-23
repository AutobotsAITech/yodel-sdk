"""One assistant for trips, shopping, the calendar and undoing any of them."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from yodel import Data

from areas import key
from journey import Journey
from planner import Planner
from run import Run, Shared
from world import GOODS, TENANT, World, parse, usd

# Used when the customer gives no limit. The policies cap every limit anyway.
LIMITS = dict(trip="1500", buy="100", cancel="0", return_item="0")
# What cancelling part of a trip may cost before the customer is asked.
UNDO = "100"
HOURS = (9, 17)


class Concierge:
    """Runs every task in order and stops only for the customer or a provider."""

    def __init__(
        self,
        world: World,
        planner: Planner,
        person: str = "ana",
        saved: Data | None = None,
    ):
        self.world, self.planner, self.person = world, planner, person
        self.shared = Shared(world, planner)
        self.data: Data = saved or dict(
            tasks=[], runs={}, trips={}, claims={}, unsettled=[], spent=[], said=[]
        )
        self.shared.claims = self.data["claims"]
        self.shared.unsettled = set(self.data["unsettled"])
        self.trips: dict[str, Journey] = {}
        self.runs = {
            id: self.start(state["task"], state)
            for id, state in self.data["runs"].items()
        }
        for t in self.data["tasks"]:
            if t["id"] in self.data["trips"]:
                self.journey(t)

    def __enter__(self) -> "Concierge":
        return self

    def __exit__(self, *_: object) -> None:
        self.shared.close()

    def dump(self) -> Data:
        """Everything needed to go on in another process, as plain JSON."""
        return self.data | dict(unsettled=sorted(self.shared.unsettled))

    # What the customer can do.

    def tell(self, text: str) -> list[str]:
        """Take on what this message asks for and go as far as possible."""
        said = [*self.data["said"], dict(who="customer", text=text)]
        today = self.world.now.astimezone(self.world.zone).date()
        plan = self.planner.plan(said, today, self.known())
        if plan["question"]:
            said.append(dict(who="assistant", text=plan["question"]))
            self.data["said"] = said[-12:]
            return [plan["question"]]
        # Forget what has been dealt with, so nothing is asked for twice.
        self.data["said"] = []
        wish = "\n".join(s["text"] for s in said if s["who"] == "customer")
        for request in plan["requests"]:
            self.add(request, wish)
        return self.go()

    @property
    def asking(self) -> bool:
        """Whether the planner asked something. The next message answers that, and
        not a question about spending money."""
        return bool(self.data["said"])

    def known(self) -> Data:
        """What a message may refer to."""
        return dict(
            bought=[
                run.area.say(self.world, run.state["done"])
                for run in self.runs.values()
                if "total" in run.state.get("done", {}) and "undone" not in run.state
            ],
            calendar=sorted({b["event"] for b in self.world.blocks}),
            shops_sell=[*GOODS],
            waiting=[q["text"] for q in self.questions()],
        )

    def answer(self, id: str, word: str, terms: str) -> list[str]:
        """Answer the question that showed these terms: yes, no or another."""
        asked = self.trips.get(id) or self.runs[id]
        task = asked.task if isinstance(asked, Journey) else asked.state["task"]
        # The policy sees the person who started the task, not who answers.
        if task["person"] != self.person:
            raise ValueError("That question is for somebody else")
        asked.answer(word, terms)
        return self.go()

    def settle(self, id: str, happened: bool) -> list[str]:
        """A person found out whether a step of a trip, or its undo, went through."""
        trip, step = id.split("/")[:2]
        self.trips[trip].settle(step, happened)
        return self.go()

    def questions(self) -> list[Data]:
        """What is waiting for the customer, with the terms each answer covers."""
        return [
            dict(id=id, text=trip.question(), terms=trip.terms)
            for id, trip in self.trips.items()
            if trip.asking
        ] + [
            dict(id=id, text=run.question(), terms=run.state["terms"])
            for id, run in self.runs.items()
            if run.waits_for == "answer"
        ]

    def wait(self, **span: int) -> list[str]:
        """Let time pass, then ask providers again about what is still open."""
        self.world.now += timedelta(**span)
        for run in list(self.runs.values()):
            run.probe()
        return self.go()

    def news(self, id: str, *, cancelled: bool, delay: int, slack: int) -> list[str]:
        """An airline said something about a booked flight. Times are in minutes."""
        run = self.runs[id]
        minute = 60_000
        status = dict(
            cancelled=cancelled, delay=str(delay * minute), slack=str(slack * minute)
        )
        found = run.policy.decide(
            "Disruption", status, instant=self.world.now, tenant=TENANT
        )
        flight = run.state["done"]["flight"]
        if found["outcome"] == "Tell":
            return [f"{flight} is {delay} minutes late. Your plans still work."]
        if found["outcome"] != "Rebook":
            return []
        # The old booking no longer blocks a new one, but it isn't undone yet.
        run.release()
        self.world.held[run.state["sending"]] = Decimal(run.state["done"]["total"])
        run.state["replaced"] = True
        # The yes to the whole trip was for the old flight.
        plan = ("approvals", "choice", "deadline", "usage")
        old = {k: v for k, v in run.state["task"].items() if k not in plan}
        again = self.name(old["trip"] + "/again")
        skip = [key(run.state["done"])]
        self.data["tasks"] += [
            old | dict(id=again, after=None, skip=skip),
            self.event(again),
        ]
        what = "was cancelled" if cancelled else "is late enough to spoil your plans"
        return [f"{flight} {what}. I'm looking for another one.", *self.go()]

    # Turning requests into tasks.

    def name(self, kind: str) -> str:
        n = 1 + sum(t["id"].startswith(kind) for t in self.data["tasks"])
        return f"{kind}-{n}"

    def add(self, r: Data, wish: str) -> None:
        kind = r["kind"]
        limit = usd(r.get("limit", LIMITS.get(kind, "0")))
        base = dict(person=self.person, wish=wish, limit=limit, after=None)

        def task(id: str, kind: str, **more: Any) -> str:
            self.data["tasks"].append(base | dict(id=id, kind=kind) | more)
            return id

        if kind == "trip":
            id = self.name("trip")
            keys = "origin destination depart back".split()
            task(
                id,
                "trip",
                **{k: r[k] for k in keys},
                travelers=str(r.get("travelers", 1)),
                undoLimit=usd(r.get("undoLimit", UNDO)),
            )
        elif kind == "buy":
            by = r.get("by") or (self.world.now.date() + timedelta(days=7)).isoformat()
            need = self.world.local(date.fromisoformat(by), 23)
            task(self.name("buy"), "buy", items=r["items"], needBy=need)
        elif kind == "meet":
            task(
                self.name("meet"),
                "add_event",
                title=r["title"],
                length=str(r["minutes"] * 60_000),
                windows=self.day(r["day"]),
                guests=r.get("guests", []),
                fixed=False,
            )
        elif kind == "move":
            task(self.name("move"), "move_event", title=r["title"], day=r["day"])
        else:
            cancel = "cancel" if kind == "cancel" else "return_item"
            task(self.name(cancel), cancel, what=r["what"])

    def event(self, leg: str) -> Data:
        """Put a flight on the calendar once it is booked."""
        return dict(
            id=leg + "/event",
            kind="add_event",
            person=self.person,
            wish="",
            after=leg,
            fixed=True,
            guests=[],
        )

    def day(self, day: str) -> list[Data]:
        """Working hours where the customer is. A policy only knows UTC."""
        start, end = (self.world.local(date.fromisoformat(day), h) for h in HOURS)
        return [dict(starts=start, ends=end)]

    def prepare(self, t: Data) -> Data | str:
        """Fill in what a task gets from the ones before it, or say what's missing."""
        if t["kind"] in ("flight", "stay"):
            spent = sum(
                Decimal(run.state["done"]["total"])
                for run in self.runs.values()
                if run.state["task"].get("trip") == t["trip"]
                and "done" in run.state
                and not {"replaced", "undone"} & run.state.keys()
                and "total" in run.state["done"]
            )
            left = max(Decimal(t["tripLimit"]) - spent, Decimal(0))
            return t | dict(limit=usd(left), usage=dict(spend=usd(spent)))
        if t["kind"] == "add_event" and "title" not in t:
            c = self.runs[t["after"]].state["done"]
            span = dict(starts=c["departs"], ends=c["arrives"])
            title = "Flight " + c["flight"]
            return t | dict(title=title, windows=[span], length=length(span))
        if t["kind"] == "move_event":
            found = [b for b in self.world.blocks if b["event"] == t["title"]]
            if not found:
                return f"I can't find “{t['title']}” on your calendar."
            more = dict(length=length(found[0]), windows=self.day(t["day"]))
            return t | more | dict(guests=[], fixed=False)
        if t["kind"] in ("cancel", "return_item"):
            kinds = ("buy",) if t["kind"] == "return_item" else ("flight", "stay")
            found = [
                run.state["sending"]
                for run in self.runs.values()
                if run.state["task"]["kind"] in kinds
                and "done" in run.state
                and "undone" not in run.state
                and t["what"].lower()
                in run.area.say(self.world, run.state["done"]).lower()
            ]
            if len(found) != 1:
                many = "more than one purchase" if found else "no purchase"
                return f"I found {many} matching “{t['what']}”."
            return t | dict(purchase=found[0])
        return t

    # Carrying tasks out.

    def start(self, t: Data, state: Data | None = None) -> Run:
        def save(state: Data) -> None:
            self.data["runs"][t["id"]] = state

        def covers(snapshot: Data) -> list[Data]:
            trip, step, undo = (*t["id"].split("/"), "", "")[:3]
            if undo != "undo":
                return []
            return self.trips[trip].covers(step, snapshot)

        return Run(self.shared, t, state, save, covers)

    def journey(self, t: Data) -> Journey:
        state = self.data["trips"].setdefault(t["id"], {})
        trip = Journey(self.shared, t, state, self.runs, self.start)
        self.trips[t["id"]] = trip
        return trip

    def go(self) -> list[str]:
        """Start whatever is ready, then report each run that has just ended."""
        lines: list[str] = []
        moved = True
        while moved:
            moved = False
            for t in list(self.data["tasks"]):
                if t["id"] in self.data["spent"]:
                    continue
                if t["kind"] == "trip":
                    moved |= self.travel(t, lines)
                    continue
                before = self.runs.get(t["after"]) if t["after"] else None
                if t["id"] in self.runs:
                    run = self.runs[t["id"]]
                elif t["after"] and t["after"] not in self.data["spent"]:
                    continue
                elif t["after"] and (not before or before.state["result"] != "DONE"):
                    self.data["spent"].append(t["id"])
                    lines.append(self.skipped(t))
                    moved = True
                    continue
                else:
                    ready = self.prepare(t)
                    if isinstance(ready, str):
                        self.data["spent"].append(t["id"])
                        lines.append(ready)
                        continue
                    run = self.runs[t["id"]] = self.start(ready)
                run.advance()
                lines += self.noted(run)
                if run.state["result"] != "OPEN":
                    self.data["spent"].append(t["id"])
                    lines.append(self.ended(run))
                    moved = True
        return lines

    def travel(self, t: Data, lines: list[str]) -> bool:
        """Take a trip as far as it goes now. Says whether it has just ended."""
        trip = self.trips.get(t["id"]) or self.journey(t)
        trip.advance()
        for step in trip.plan.undoes:
            for id in (f"{t['id']}/{step}", f"{t['id']}/{step}/undo"):
                if run := self.runs.get(id):
                    lines += self.noted(run)
        lines += trip.state["notes"]
        trip.state["notes"] = []
        if trip.state["result"] == "OPEN":
            return False
        self.data["spent"].append(t["id"])
        lines.append(trip.ended())
        if trip.state["result"] == "DONE":
            legs = [f"{t['id']}/{leg}" for leg in ("out", "back")]
            self.data["spent"] += legs
            self.data["tasks"] += [self.event(leg) for leg in legs]
        return True

    def noted(self, run: Run) -> list[str]:
        """Say once that a provider still has to answer."""
        if run.waits_for not in ("proof", "trace") or "noted" in run.state:
            return []
        run.state["noted"] = True
        return [f"{LABELS[run.state['task']['kind']]}: {PENDING[run.waits_for]}"]

    def ended(self, run: Run) -> str:
        s = run.state
        if s["result"] == "DONE":
            self.credit(run)
            return f"Done: {run.area.say(self.world, s['done'])}."
        if s["result"] == "UNSETTLED":
            return f"Not settled yet: {s['said']}"
        label = LABELS[s["task"]["kind"]]
        return f"{label}: {s['said']}"

    def credit(self, run: Run) -> None:
        """Give back what a cancellation or a return refunded."""
        if run.policy_name != "aftercare":
            return
        bought = run.state["task"]["purchase"]
        self.shared.refunded(bought, run.state["done"]["fee"])
        for other in self.runs.values():
            if other.state["sending"] == bought:
                other.state["undone"] = True

    def skipped(self, t: Data) -> str:
        why = "I left this out because the step before it didn't happen."
        return f"{LABELS[t['kind']]}: {why}"


LABELS = dict(
    flight="Flight",
    stay="Hotel",
    undo_flight="Cancellation",
    undo_stay="Cancellation",
    buy="Order",
    add_event="Calendar",
    move_event="Calendar",
    cancel="Cancellation",
    return_item="Return",
)

PENDING = dict(
    proof="They have the request. I'll tell you when it's confirmed.",
    trace="I didn't hear back. I'll find out what happened before I try anything else.",
)


def length(span: Data) -> str:
    """How long something lasts, as the policy writes a duration."""
    lasts = parse(span["ends"]) - parse(span["starts"])
    return str(lasts // timedelta(milliseconds=1))
