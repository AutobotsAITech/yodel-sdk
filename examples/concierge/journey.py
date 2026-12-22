"""Book a whole trip or none of it. The plan in `trip/module.yodel` has the rules."""

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

from yodel import Data
from yodel.plan import Plan, sets
from yodel.policy import stamp

from areas import money
from run import Run, Shared
from world import usd

# How often a customer may ask for another trip.
ROUNDS = 5
# How often to try a cancellation that never reached the provider.
TRIES = 3


def cost(c: Data) -> Decimal:
    return Decimal(c["total"])


def loss(c: Data) -> str:
    """What cancelling would cost. A nonrefundable booking gives back its fees."""
    return "0" if c["refundable"] else usd(cost(c) - Decimal(c["fees"]))


class Journey:
    """One trip. `state` is plain JSON, and so is that of every run it starts."""

    def __init__(
        self,
        shared: Shared,
        task: Data,
        state: Data,
        runs: dict[str, Run],
        start: Callable[[Data], Run],
    ):
        self.shared, self.world, self.task = shared, shared.world, task
        self.runs, self.start = runs, start
        self.area = shared.rules["trip"].area
        if not state:
            state.update(
                deadline=stamp(self.world.now + timedelta(days=self.area.days)),
                plan={},
                picks={},
                likes={},
                skipped=[],
                rounds=0,
                tries={},
                notes=[],
                said="",
                result="OPEN",
            )
        self.state = state
        self.policy = shared.rules["trip"].policy
        self.plan = Plan(self.policy, "WholeTrip", state["plan"])

    # Finding a trip.

    def step(self, name: str, **more: Any) -> Data:
        """The task that carries out one step."""
        keys = "origin destination depart back travelers person wish undoLimit".split()
        days = dict(out=self.task["depart"], back=self.task["back"])
        kind = "flight" if name in days else "stay"
        task = {k: self.task[k] for k in keys} | dict(
            id=f"{self.task['id']}/{name}",
            kind=kind,
            trip=self.task["id"],
            tripLimit=self.task["limit"],
            limit=self.task["limit"],
            deadline=self.state["deadline"],
        )
        return task | ({"day": days[name]} if name in days else {}) | more

    def look(self) -> dict[str, tuple[Run, Data]]:
        """A run for each step that only looks, and what it found."""
        found = {}
        for name in self.plan.undoes:
            run = Run(self.shared, self.step(name))
            found[name] = (run, run.look_up())
        return found

    def options(self, found: dict[str, tuple[Run, Data]]) -> list[list[Data]] | None:
        """What the rules accept for each step, with what the customer may like first."""
        out = []
        for name, (run, values) in found.items():
            passing = run.passing(
                values, self.area.options(run.tool, run.state["request"], values)
            )
            if not passing:
                self.state["said"] = run.state["said"] or "I couldn't find anything."
                return None
            likes = self.state["likes"]
            if name not in likes:
                offers = {c["id"]: self.area.say(self.world, c) for c in passing}
                likes[name] = self.shared.planner.pick(self.task["wish"], offers)
            out.append(sorted(passing, key=lambda c: c["id"] != likes[name]))
        return out

    def search(self) -> None:
        """Choose something for every step before buying anything for one."""
        s, found = self.state, self.look()
        options = self.options(found)
        if options is None:
            return self.end("STOPPED")
        most = Decimal(self.task["limit"])
        left = Decimal(self.world.remaining())
        for picks in sets(options, cost, min(most, left)):
            ids = [c["id"] for c in picks]
            if ids not in s["skipped"]:
                return self.review(found, dict(zip(found, picks)))
        if s["skipped"]:
            s["said"] = "There's no other trip that fits."
        else:
            least = money(usd(sum(min(map(cost, o)) for o in options)))
            why = "you said to spend at most " + money(self.task["limit"])
            if left < most:
                why = f"the household budget has {money(usd(left))} left"
            s["said"] = f"The whole trip costs at least {least}, and {why}."
        self.end("STOPPED")

    def review(
        self,
        found: dict[str, tuple[Run, Data]],
        picks: dict[str, Data],
        *,
        agreed: bool = False,
    ) -> None:
        """Show the plan to the policy, and to the customer if it has to be."""
        s = self.state
        snapshots = {
            name: run.snapshot(values, [picks[name]])
            for name, (run, values) in found.items()
        }
        losses = {name: loss(c) for name, c in picks.items()}
        if agreed:
            result = self.plan.agree(snapshots, losses, at=self.world.now)
        else:
            result = self.plan.review(snapshots, losses)
        s["picks"] = picks
        if result["decision"]["verdict"] not in ("ALLOW", "NEEDS_APPROVAL"):
            rules = self.shared.rules["trip"]
            s["said"] = " ".join(rules.reasons(result["decision"]))
            self.end("STOPPED")
        elif result["decision"]["verdict"] == "NEEDS_APPROVAL" and agreed:
            s["notes"].append("The price has changed since I asked.")

    @property
    def asking(self) -> bool:
        return self.state["result"] == "OPEN" and not self.plan.state["consent"]

    @property
    def terms(self) -> str:
        terms: str = self.plan.state["review"]["fingerprint"]
        return terms

    def question(self) -> str:
        picks = self.state["picks"].values()
        total = money(usd(sum(map(cost, picks))))
        lines = [f"Book this trip for {total}?"]
        lines += ["  " + self.area.say(self.world, c) for c in picks]
        most = money(self.task["undoLimit"])
        lines.append(
            "  If part of it falls through, I'll cancel the rest. I'll ask first if "
            f"that would cost you more than {most} in all."
        )
        return "\n".join(lines)

    def answer(self, word: str, terms: str) -> None:
        if not self.asking or terms != self.terms:
            raise ValueError("That question isn't open any more")
        s = self.state
        if word == "no":
            s["said"] = "You said no, so I booked nothing."
            self.end("STOPPED")
        elif word == "another":
            s["skipped"].append([c["id"] for c in s["picks"].values()])
            s["rounds"] += 1
            if s["rounds"] < ROUNDS:
                return self.search()
            s["said"] = "I've shown you as many as I may for one request."
            self.end("STOPPED")
        elif word == "yes":
            # Look again, so that the yes is only used for what is still on offer.
            found, picks = self.look(), {}
            for name, (run, values) in found.items():
                offers = self.area.options(run.tool, run.state["request"], values)
                now = [c for c in offers if c["id"] == s["picks"][name]["id"]]
                picks |= {name: c for c in run.passing(values, now)}
            if picks.keys() != found.keys():
                s["notes"].append("Part of that trip is gone.")
                return self.search()
            self.review(found, picks, agreed=True)
        else:
            raise ValueError("Answer yes, no or another")

    # Carrying it out.

    def left(self, step: str) -> str:
        """What this step may cost, so that the others still fit."""
        others = sum(
            cost(c)
            for name, c in self.state["picks"].items()
            if name != step and self.plan.state["steps"][name] != "FAILED"
        )
        return usd(max(Decimal(self.task["limit"]) - others, Decimal(0)))

    def spent(self) -> str:
        done = [n for n, x in self.plan.state["steps"].items() if x == "DONE"]
        return usd(sum(cost(self.state["picks"][n]) for n in done))

    def covers(self, step: str, snapshot: Data) -> list[Data]:
        """The yes to the plan, if undoing this step costs no more than it allows."""
        given: list[Data] = self.plan.undo(step, snapshot)["approvals"]
        return given

    def advance(self) -> None:
        """Go on until a customer, a provider or a person has to answer."""
        s, plan = self.state, self.plan
        if s["result"] == "OPEN" and not plan.state["review"]:
            self.search()
        while todo := plan.next():
            what, step = todo
            if what == "settle":
                return
            run = self.do(step) if what == "do" else self.undo(step)
            run.advance()
            if run.state["result"] == "OPEN":
                return
            if what == "undo" and self.again(run):
                continue
            self.record(step, run, undoing=what == "undo")
        if s["result"] == "OPEN" and plan.state["consent"]:
            self.end(plan.result)

    def do(self, step: str) -> Run:
        if self.plan.state["steps"][step] == "WAITING":
            self.plan.record(step, "STARTED")
        id = f"{self.task['id']}/{step}"
        if id not in self.runs:
            self.runs[id] = self.start(
                self.step(
                    step,
                    limit=self.left(step),
                    choice=self.state["picks"][step]["id"],
                    approvals=self.plan.approvals(step),
                    usage=dict(spend=self.spent()),
                )
            )
        return self.runs[id]

    def undo(self, step: str) -> Run:
        if self.plan.state["steps"][step] == "DONE":
            self.plan.record(step, "UNDOING")
        id = f"{self.task['id']}/{step}/undo"
        if id not in self.runs:
            task = self.step(step, id=id, booking=self.booking(step))
            task["kind"] = "undo_" + task["kind"]
            # Taking things back may need longer than the trip had.
            del task["deadline"]
            self.runs[id] = self.start(task)
        return self.runs[id]

    def again(self, run: Run) -> bool:
        """Drop a cancellation that provably never arrived, so that it is retried."""
        id, tries = run.state["task"]["id"], self.state["tries"]
        if run.state["path"][-1]["tag"] != "never" or tries.get(id, 0) + 1 >= TRIES:
            return False
        tries[id] = tries.get(id, 0) + 1
        del self.runs[id]
        return True

    def booking(self, step: str) -> str:
        id: str = self.runs[f"{self.task['id']}/{step}"].state["sending"]
        return id

    def record(self, step: str, run: Run, *, undoing: bool) -> None:
        s, result = run.state, run.state["result"]
        if undoing:
            status = dict(DONE="UNDONE", UNSETTLED="UNSURE").get(result, "KEPT")
        else:
            status = dict(DONE="DONE", UNSETTLED="UNKNOWN").get(result, "FAILED")
        c = s.get("done")
        self.plan.record(step, status, cost=c["fee"] if undoing and c else "0")
        if c:
            if undoing:
                self.shared.refunded(self.booking(step), c["fee"])
                self.runs[f"{self.task['id']}/{step}"].state["undone"] = True
            else:
                self.state["picks"][step] = c
            did = "Cancelled" if undoing else "Booked"
            self.state["notes"].append(f"{did}: {self.area.say(self.world, c)}.")
        elif result == "UNSETTLED":
            self.state["notes"].append(f"Not settled yet: {s['said']}")
        else:
            what = self.area.say(self.world, self.state["picks"][step])
            why = f"I couldn't book {what}. " if not undoing else f"I kept {what}. "
            self.state["notes"].append(why + s["said"])

    def settle(self, step: str, happened: bool) -> None:
        """A person found out what became of a request."""
        plan, undoing = self.plan, self.plan.state["steps"][step] == "UNSURE"
        id = f"{self.task['id']}/{step}" + ("/undo" if undoing else "")
        if plan.next() != ("settle", step):
            raise ValueError(f"{step} doesn't need settling")
        run = self.runs[id]
        self.shared.unsettled.discard("trip:" + self.task["id"])
        run.state.update(result="DONE" if happened else "STOPPED")
        if happened:
            run.state["done"] = run.choice
        else:
            run.release()
            run.state["said"] = "It never went through."
        self.record(step, run, undoing=undoing)

    def end(self, result: str) -> None:
        self.state["result"] = result

    def ended(self) -> str:
        s, plan = self.state, self.plan
        if s["result"] == "DONE":
            total = money(usd(sum(map(cost, s["picks"].values()))))
            return f"Done: your trip to {self.task['destination']} is booked for {total}."
        if s["result"] == "STOPPED":
            return f"Trip: {s['said']}"
        fees = money(plan.state["paid"])
        if s["result"] == "UNDONE":
            return f"Trip: nothing is booked any more. Cancelling cost you {fees}."
        kept = [
            self.area.say(self.world, s["picks"][n])
            for n, status in plan.state["steps"].items()
            if status in ("DONE", "KEPT")
        ]
        return f"Trip: only part of it is booked: {'; '.join(kept)}."
