"""One assistant for trips, shopping, the calendar and undoing any of them."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from yodel import Data, MemoryStore

from areas import key
from journey import Journey
from planner import Planner
from assistant import Job, Shared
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
        store: MemoryStore | None = None,
    ):
        self.world, self.planner, self.person = world, planner, person
        self.data: Data = saved or dict(
            tasks=[], jobs={}, trips={}, spent=[], said=[], store={}
        )
        self.shared = Shared(world, planner, self.data, store)
        # Every task that has been started, by its ID.
        self.runs = self.shared.jobs
        self.trips: dict[str, Journey] = {}
        for t in self.data["tasks"]:
            if t["id"] in self.data["trips"]:
                self.journey(t)
        for saved_job in self.data["jobs"].values():
            self.open(saved_job)

    def __enter__(self) -> "Concierge":
        return self

    def __exit__(self, *_: object) -> None:
        self.shared.close()

    def dump(self) -> Data:
        """Everything needed to go on in another process, as plain JSON."""
        return self.data | dict(
            store=self.shared.store.dump(), unsettled=self.shared.unsettled
        )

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
                run.area.say(self.world, run.done)
                for run in self.runs.values()
                if run.done and "total" in run.done and not run.marked("undone")
            ],
            calendar=sorted({b["event"] for b in self.world.blocks}),
            shops_sell=[*GOODS],
            waiting=[q["text"] for q in self.questions()],
        )

    def answer(self, id: str, word: str, terms: str) -> list[str]:
        """Answer the question that showed these terms: yes, no or another."""
        asked = self.trips.get(id) or self.runs[id]
        # The policy sees the person who started the task, not who answers.
        if asked.task["person"] != self.person:
            raise ValueError("That question is for somebody else")
        asked.answer(word, terms)
        return self.go()

    def settle(self, id: str, happened: bool) -> list[str]:
        """A person found out whether a request that was handed over went through."""
        trip, step = (*id.split("/"), "")[:2]
        if trip in self.trips and step in self.trips[trip].plan.undoes:
            self.trips[trip].settle(step, happened)
            return self.go()
        self.runs[id].settle(happened)
        return [self.ended(self.runs[id]), *self.go()]

    def questions(self) -> list[Data]:
        """What is waiting for the customer, with the terms each answer covers."""
        return [
            dict(id=id, text=trip.question(), terms=trip.terms)
            for id, trip in self.trips.items()
            if trip.asking
        ] + [
            dict(id=id, text=f"{run.verb} this? {q.text}", terms=q.id)
            for id, run in self.runs.items()
            if (q := run.question)
        ]

    def wait(self, **span: int) -> list[str]:
        """Let time pass, then ask providers again about what is still open."""
        self.world.now += timedelta(**span)
        return self.go()

    def news(self, id: str, *, cancelled: bool, delay: int, slack: int) -> list[str]:
        """An airline said something about a booked flight. Times are in minutes."""
        run = self.runs[id]
        minute = 60_000
        status = dict(
            cancelled=cancelled, delay=str(delay * minute), slack=str(slack * minute)
        )
        found = run.runner.policy.decide(
            "Disruption", status, instant=self.world.now, tenant=TENANT
        )
        old = run.done
        if old is None:
            raise ValueError(f"{id} isn't booked")
        flight = old["flight"]
        if found["outcome"] == "Tell":
            return [f"{flight} is {delay} minutes late. Your plans still work."]
        if found["outcome"] != "Rebook":
            return []
        # The old booking no longer blocks a new one, but it isn't undone yet.
        run.release("The airline changed it")
        run.mark("replaced")
        # The yes to the whole trip was for the old flight.
        plan = ("step", "choice", "deadline", "spent")
        task = {k: v for k, v in run.task.items() if k not in plan}
        again = self.name(task["trip"] + "/again")
        self.data["tasks"] += [
            task | dict(id=again, after=None, skip=[key(old)]),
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
                Decimal(run.done["total"])
                for run in self.runs.values()
                if run.task.get("trip") == t["trip"]
                and run.done
                and "total" in run.done
                and not run.marked("replaced", "undone")
            )
            left = max(Decimal(t["tripLimit"]) - spent, Decimal(0))
            return t | dict(limit=usd(left), spent=usd(spent))
        if t["kind"] == "add_event" and "title" not in t:
            c = self.runs[t["after"]].done or {}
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
            bought = [
                run.operation
                for run in self.runs.values()
                if run.task["kind"] in kinds
                and run.done
                and not run.marked("undone")
                and t["what"].lower() in run.area.say(self.world, run.done).lower()
            ]
            if len(bought) != 1:
                many = "more than one purchase" if bought else "no purchase"
                return f"I found {many} matching “{t['what']}”."
            return t | dict(purchase=bought[0])
        return t

    # Carrying tasks out.

    def start(self, t: Data, tries: int = 0) -> Job:
        """Keep the task before its run, so that a crash in between loses nothing."""
        key = f"{t['id']}#{tries}" if tries else t["id"]
        saved: Data = dict(task=t, key=key, marks=[])
        self.data["jobs"][t["id"]] = saved
        return self.open(saved)

    def open(self, saved: Data) -> Job:
        t = saved["task"]
        # A step of a trip is covered by the yes to the whole of it.
        plan = self.trips[t["trip"]].plan if "step" in t else None
        self.runs[t["id"]] = Job(self.shared, saved, plan)
        return self.runs[t["id"]]

    def journey(self, t: Data) -> Journey:
        state = self.data["trips"].setdefault(t["id"], {})
        trip = Journey(self.shared, t, state, self.start)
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
                elif t["after"] and (not before or before.result != "DONE"):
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
                    run = self.start(ready)
                run.runner.work()
                lines += self.noted(run)
                if run.result != "OPEN":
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

    def noted(self, run: Job) -> list[str]:
        """Say once that a provider still has to answer, or that something broke."""
        now, label = run.run, LABELS[run.task["kind"]]
        if now.problem and not run.marked("problem"):
            run.mark("problem")
            return [f"{label}: Something went wrong. I'll try again in a while."]
        if now.waits_for not in PENDING or run.marked("noted"):
            return []
        run.mark("noted")
        return [f"{label}: {PENDING[now.waits_for or '']}"]

    def ended(self, run: Job) -> str:
        if run.done:
            if run.policy == "aftercare":
                # Give back what a cancellation or a return refunded.
                self.shared.refunded(run.task["purchase"], run.done["fee"])
            return f"Done: {run.area.say(self.world, run.done)}."
        if run.result == "UNSETTLED":
            return f"Not settled yet: {run.said}"
        return f"{LABELS[run.task['kind']]}: {run.said}"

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
    receipt="They have the request. I'll tell you when it's confirmed.",
    reply="I didn't hear back. I'll find out what happened before I try anything else.",
)


def length(span: Data) -> str:
    """How long something lasts, as the policy writes a duration."""
    lasts = parse(span["ends"]) - parse(span["starts"])
    return str(lasts // timedelta(milliseconds=1))
