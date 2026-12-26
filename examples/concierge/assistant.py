"""Connect each policy to the outside world. `yodel.Runner` does what is in between."""

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yodel as y
from yodel import Accepted, Data, Final, NotSeen, Order, Question, Refused, Request
from yodel.plan import Plan
from yodel.describe import model_view
from yodel.policy import stamp

from areas import AREAS, TASKS, Area, key, money
from world import TENANT, World

ROOT = Path(__file__).resolve().parent
# Reasons that don't come from a rule with words of its own.
CODES = dict(
    BUDGET_EXHAUSTED="It would go past a limit for this errand.",
    EXPIRED="This request has run out of time.",
    DECLINED="You said no, so I left it.",
    USAGE_UNKNOWN="I can't tell how much has been spent.",
    NOTHING_FOUND="I couldn't find anything.",
    NO_PROPOSAL="There was nothing left to choose from.",
    CLAIM_HELD="I already have one of these under way.",
    ALREADY_DONE="I have already done exactly this.",
    TOO_MANY_CHANGES="It keeps changing, so I stopped.",
    TOO_MANY_QUESTIONS="I've asked you as often as I may for one request.",
)
RESULTS = dict(
    WAITING="OPEN",
    DONE="DONE",
    SETTLED="DONE",
    STOPPED="STOPPED",
    HANDED_OVER="UNSETTLED",
)


def words(reason: Data) -> str:
    return (
        CODES.get(reason["code"])
        or reason["because"]
        or f"A rule I can't put into words refused it ({reason['rule']})."
    )


class Desktop(y.Application):
    """One policy's application. The desk's own screen shows the questions."""

    def __init__(self, area: Area, shared: "Shared"):
        self.area, self.shared, self.world = area, shared, shared.world

    def look(self, fact: str, key: Data) -> list[Data]:
        return self.area.look(self.world, fact, key, self.shared)

    def propose(self, request: Request, facts: dict[str, list[Data]]) -> list[Data]:
        skip = {key(c) for c in request.declined} | {*request.context["skip"]}
        return [c for c in self.area.options(request, facts) if key(c) not in skip]

    def choose(self, request: Request, passing: list[Data]) -> Data | None:
        chosen = [c for c in passing if c["id"] == request.context["choice"]]
        if chosen:
            return chosen[0]
        if self.area.policy not in ("trip", "shopping") or "booking" in request.context:
            return None
        # The policy's own favourite stands if the reply is no use.
        offers = self.shared.offers(self.area.policy, request.action, passing)
        id = self.shared.planner.pick(request.context["wish"], offers)
        return next((c for c in passing if c["id"] == id), None)

    def describe(self, proposal: Data) -> str:
        return self.area.say(self.world, proposal)

    def ask(self, question: Question) -> None:
        """The desk reads open questions from the run, so there is nobody to call."""

    def send(self, order: Order) -> Accepted | Refused | None:
        c = order.proposal
        if "total" in c:
            self.world.held[order.operation] = Decimal(c["total"])
        reply = self.world.send(order.operation, order.action, c, order.by)
        if reply == "refused":
            self.world.held.pop(order.operation, None)
            return Refused("The other side turned it down. Nothing was charged.")
        return Accepted() if reply == "sent" else None

    def trace(self, operation: str) -> Final | NotSeen | Refused:
        final, receipt = self.world.trace(operation)
        if receipt is not None:
            return Final(receipt)
        if not final:
            return NotSeen()
        self.world.held.pop(operation, None)
        return Refused("The request never arrived. Nothing was charged.")


class Shared:
    """What every task has in common: the runs, the runners and the desk's records."""

    def __init__(
        self,
        world: World,
        planner: Any,
        data: Data,
        store: y.MemoryStore | None = None,
    ):
        self.world, self.planner, self.data = world, planner, data
        self.store = store or y.MemoryStore(data["store"])
        self.runners = {
            name: y.Runner(
                y.load(ROOT / area.policy),
                Desktop(area, self),
                self.store,
                clock=lambda: world.now,
                pace=(area.pace,),
            )
            for name, area in AREAS.items()
        }
        self.jobs: dict[str, Job] = {}

    def offers(self, policy: str, action: str, passing: list[Data]) -> dict[str, str]:
        """The model gets approved fields only. The person reviews the full terms."""
        runner = self.runners[policy]
        key = next(k for k, name in runner.actions.items() if name == action)
        record = runner.decls[key]["input"][1]
        shown = {}
        for proposal in passing:
            view = model_view(
                runner.policy.bundle,
                runner.policy.exports,
                record,
                proposal,
                tenant=TENANT,
            )
            shown[view.pop("id")] = y.canonical(view).decode()
        return shown

    # The `Book` that areas look things up in.

    def task(self, id: str) -> Data:
        found: Data = next(t for t in self.data["tasks"] if t["id"] == id)
        return found

    def bookings(self, trip: str) -> list[str]:
        """The operations that booked something for this trip."""
        return [
            job.operation
            for job in self.jobs.values()
            if job.task.get("trip") == trip and job.done and "total" in job.done
        ]

    @property
    def unsettled(self) -> list[str]:
        """What a person still has to look into."""
        return sorted(
            f"{job.policy}:{job.subject}"
            for job in self.jobs.values()
            if job.result == "UNSETTLED"
        )

    def refunded(self, booking: str, fee: str) -> None:
        """A proven refund goes back into the budget and frees the claim."""
        self.world.held[booking] = Decimal(fee)
        for job in self.jobs.values():
            if job.operation == booking:
                job.release("It was cancelled and the money came back")
                job.mark("undone")

    def close(self) -> None:
        for runner in self.runners.values():
            runner.policy.close()


class Job:
    """One task and its run. `saved` is plain JSON, and the run is in the store."""

    def __init__(self, shared: Shared, saved: Data, plan: Plan | None = None):
        self.shared, self.saved, self.world = shared, saved, shared.world
        self.task: Data = saved["task"]
        self.policy, self.action, self.verb = TASKS[self.task["kind"]]
        self.area, self.runner = AREAS[self.policy], shared.runners[self.policy]
        # Also after a crash between keeping the task and starting its run.
        found = self.runner.find(saved["key"], TENANT)
        self.id = (found or self.start(plan)).id

    # What a run needs from a task. `preview` takes the same.

    @staticmethod
    def details(world: World, task: Data) -> Data:
        policy, action, _ = TASKS[task["kind"]]
        area = AREAS[policy]
        lasts = timedelta(days=area.days)
        context = {k: task.get(k) for k in ("wish", "choice", "day", "booking")}
        return dict(
            request=area.request(world, task),
            by=task["person"],
            action=action,
            context={k: v for k, v in context.items() if v is not None}
            | dict(choice=task.get("choice"), skip=task.get("skip", [])),
            deadline=task.get("deadline") or stamp(world.now + lasts),
            spent=task.get("spent", "0"),
        )

    def start(self, plan: Plan | None) -> y.Run:
        more: Data = {}
        if plan:
            step, undo = self.task["step"], "booking" in self.task
            more = dict(plan=plan, step=step, undo=undo)
        return self.runner.start(
            key=self.saved["key"], **self.details(self.world, self.task), **more
        )

    @property
    def run(self) -> y.Run:
        return self.runner.read(self.id)

    @property
    def subject(self) -> str:
        id: str = next(iter(self.run.request.values()))["id"]
        return id

    @property
    def result(self) -> str:
        return RESULTS[self.run.status]

    @property
    def done(self) -> Data | None:
        """What was carried out, once that is certain."""
        run = self.run
        return run.proposal if RESULTS[run.status] == "DONE" else None

    @property
    def operation(self) -> str:
        return self.run.operation or ""

    # Flags that are the desk's own business and not the run's.

    def mark(self, flag: str) -> None:
        self.saved["marks"] = [*{*self.saved["marks"], flag}]

    def marked(self, *flags: str) -> bool:
        return bool({*flags} & {*self.saved["marks"]})

    # What the customer sees and says.

    @property
    def question(self) -> Question | None:
        return next(iter(self.run.questions), None)

    def answer(self, word: str, terms: str) -> None:
        """Take the customer's answer to the question that showed these terms."""
        q = self.question
        if q is None or terms != q.id:
            raise ValueError("That question isn't open any more")
        if word not in ("yes", "no", "another"):
            raise ValueError("Answer yes, no or another")
        by = self.task["person"]
        if word == "another":
            self.runner.reconsider(self.id, by=by, decline=True)
        else:
            self.runner.answer(q, yes=word == "yes", by=by, at=self.world.now)

    @property
    def said(self) -> str:
        """Why it didn't happen, or why a person is needed."""
        run = self.run
        if run.status == "HANDED_OVER":
            charged = (run.receipt or {}).get("charged")
            agreed = (run.proposal or {}).get("total")
            why = ""
            if charged and agreed and charged != agreed:
                why = f"I was charged {money(charged)}, "
                why += f"but you agreed to {money(agreed)}. "
            return why + "I need a person to settle this."
        reasons = run.reasons
        if run.proposal is None and any(r["rule"] for r in reasons):
            # Every offer was refused, so say what was wrong with how many.
            return nothing_fits(reasons)
        if run.history and run.history[-1]["what"] == "declined":
            if reasons and reasons[0]["code"] == "TOO_MANY_CHANGES":
                return "I've shown you as many as I may for one request."
        return " ".join(dict.fromkeys(words(r) for r in reasons))

    # What a person does.

    def settle(self, happened: bool) -> None:
        """A person found out whether the request went through."""
        run, by = self.run, "support"
        if happened:
            found = run.receipt or dict(operation=run.operation)
            why = "A person confirmed it"
            self.runner.settle(run, found, by=by, because=why)
        else:
            self.runner.settle(run, Refused("It never went through."), by=by)
            self.world.held.pop(run.operation or "", None)

    def release(self, because: str) -> None:
        self.runner.release(self.id, by="desk", because=because)


def nothing_fits(reasons: tuple[Data, ...]) -> str:
    counts: dict[str, int] = {}
    for r in reasons:
        counts[words(r)] = max(counts.get(words(r), 0), r["count"])
    many = [f"{t} ({n} of them)" if n > 1 else t for t, n in [*counts.items()][:3]]
    return " ".join(["Nothing fits.", *many])


# Starts a task. The number says how often it has been tried before.
Start = Callable[..., Job]
