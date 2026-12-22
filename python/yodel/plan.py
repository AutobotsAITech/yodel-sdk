"""Do several things in order, and take back what was done if one of them fails."""

from collections.abc import Callable, Iterator
from datetime import datetime
from decimal import Decimal
from typing import TypeVar

from . import Data
from .policy import Policy
from .snapshot import declarations

T = TypeVar("T")
# What may become of a step, and what each of those may turn into.
AFTER = dict(
    WAITING={"STARTED"},
    STARTED={"DONE", "FAILED", "UNKNOWN"},
    UNKNOWN={"DONE", "FAILED"},
    DONE={"UNDOING", "KEPT"},
    UNDOING={"UNDONE", "KEPT", "UNSURE"},
    UNSURE={"UNDONE", "KEPT"},
    FAILED=set(),
    UNDONE=set(),
    KEPT=set(),
)


def sets(
    options: list[list[T]], cost: Callable[[T], Decimal], limit: Decimal
) -> Iterator[list[T]]:
    """Every way to pick one option for each step within the limit.

    List each step's options with the best first. The first set keeps the first
    step's best option for which the others still fit, and so on down the steps.
    """
    if not all(options):
        return
    # The least that the steps from each place onward can cost.
    least = [Decimal(0)]
    for found in reversed(options):
        least.append(least[-1] + min(map(cost, found)))
    least.reverse()

    def pick(i: int, left: Decimal, chosen: list[T]) -> Iterator[list[T]]:
        if i == len(options):
            yield chosen
            return
        for option in options[i]:
            rest = left - cost(option)
            if rest >= least[i + 1]:
                yield from pick(i + 1, rest, [*chosen, option])

    yield from pick(0, limit, [])


class Plan:
    """Where a plan is. The host carries out each step in a run of its own.

    Keep `state`, a plain JSON object, with those runs and save it after every call.
    `next` says what to do. It never moves on from a request whose outcome is
    unknown, because undoing the rest could be a mistake and so could going on.
    """

    def __init__(self, policy: Policy, name: str, state: Data | None = None):
        found = declarations(policy.bundle, "plan")
        ids = [id for id in found if name in (id, id.rsplit(".", 1)[1])]
        if len(ids) != 1:
            raise ValueError(f"NAME_UNKNOWN plan {name}")
        self.id = ids[0]
        self.policy = policy
        self.declared: Data = found[self.id]
        # The action that undoes each step, or None.
        self.undoes: dict[str, str | None] = {
            step: undo for step, _, undo in self.declared["steps"]
        }
        self.state: Data = {} if state is None else state
        made_by = dict(plan=self.id, program=policy.digest)
        if self.state and any(self.state.get(k) != v for k, v in made_by.items()):
            raise ValueError("MIGRATION_REQUIRED Another program saved this plan")
        start = dict(
            order=[*self.undoes],
            steps=dict.fromkeys(self.undoes, "WAITING"),
            review=None,
            consent=None,
            paid="0",
            stopped=False,
        )
        for key, value in (made_by | start).items():
            self.state.setdefault(key, value)

    @property
    def role(self) -> str:
        """Who has to agree to the plan."""
        role: str = self.declared["approval"]["role"].rsplit(".", 1)[1]
        return role

    def review(
        self,
        snapshots: dict[str, Data],
        losses: dict[str, str] | None = None,
        approvals: tuple[Data, ...] = (),
    ) -> Data:
        """Judge every step before any of them runs.

        Each snapshot has the one proposal chosen for that step. `losses` says what
        undoing a step would cost, as far as anyone knows. The step that would lose
        most goes last, when nothing is left to fail after it.
        """
        if self.state["consent"]:
            raise ValueError("PLAN_BEGUN Somebody has already agreed to this plan")
        found = self.policy.plan(
            self.id, [snapshots[step] for step in self.undoes], approvals
        )
        lost = losses or {}
        self.state["order"] = sorted(
            self.undoes,
            key=lambda n: (self.undoes[n] is None, Decimal(lost.get(n, "0"))),
        )
        self.state["review"] = dict(
            fingerprint=found["fingerprint"],
            undo=found["undo"],
            covered={
                s["step"]: s["fingerprint"] for s in found["steps"] if s["covered"]
            },
        )
        return found

    def agree(
        self,
        snapshots: dict[str, Data],
        losses: dict[str, str] | None = None,
        *,
        at: datetime | str,
    ) -> Data:
        """Take a yes to the last review, after looking everything up once more.

        The verdict is ALLOW if the plan still has the terms that were shown. For
        any other, nothing has been agreed. Show the new review instead.
        """
        if not self.state["review"]:
            raise ValueError("PLAN_REVIEW Nothing has been reviewed yet")
        yes = self.policy.approval(self.state["review"], self.role, at=at)
        found = self.review(snapshots, losses, (yes,))
        if found["decision"]["verdict"] == "ALLOW":
            self.state["consent"] = yes
        return found

    def approvals(self, step: str) -> list[Data]:
        """What the yes to the plan says about this step. Add it to its snapshots.

        It covers only the terms that were reviewed, so a new price asks again.
        """
        yes, review = self.state["consent"], self.state["review"]
        if not yes or step not in review["covered"]:
            return []
        return [yes | dict(fingerprint=review["covered"][step])]

    def undo(self, step: str, snapshot: Data) -> Data:
        """Decide whether to undo a step. If `covered`, `approvals` has the yes.

        Otherwise it would cost more than was agreed, so ask about it by itself.
        """
        yes = self.state["consent"]
        found = self.policy.undo(
            self.id,
            step,
            snapshot,
            consent=yes,
            fingerprint=self.state["review"]["fingerprint"],
            paid=self.state["paid"],
        )
        # The limit that was shown stands, whatever the request says now.
        if found["undo"]["limit"] != self.state["review"]["undo"]:
            found["covered"] = False
        given = yes | dict(
            fingerprint=found["fingerprint"], issued=snapshot["instant"], used=False
        )
        return found | dict(approvals=[given] if found["covered"] else [])

    def record(self, step: str, status: str, *, cost: str = "0") -> None:
        """Say what became of a step. `cost` is what undoing it came to."""
        steps = self.state["steps"]
        if not self.state["consent"]:
            raise ValueError("PLAN_CONSENT Nobody has agreed to this plan")
        if status not in AFTER[steps[step]]:
            raise ValueError(f"PLAN_STATUS {step} is {steps[step]}, not {status}")
        if self.next() != (self.PHASE[steps[step]], step):
            raise ValueError(f"PLAN_ORDER {step} isn't next")
        steps[step] = status
        if status == "UNDONE":
            self.state["paid"] = str(Decimal(self.state["paid"]) + Decimal(cost))

    PHASE = dict(
        WAITING="do",
        STARTED="do",
        UNKNOWN="settle",
        UNSURE="settle",
        DONE="undo",
        UNDOING="undo",
    )

    def stop(self) -> None:
        """Do nothing new, and undo what was done. A step under way finishes first."""
        self.state["stopped"] = True

    @property
    def failing(self) -> bool:
        """Whether the plan has turned back."""
        return self.state["stopped"] or "FAILED" in self.state["steps"].values()

    def next(self) -> tuple[str, str] | None:
        """What to do now: "do", "settle" or "undo", and to which step.

        None means that there is nothing left to do, or that nobody has agreed yet.
        """
        if not self.state["consent"]:
            return None
        steps = [(n, self.state["steps"][n]) for n in self.state["order"]]
        for group in (("UNKNOWN", "UNSURE"), ("STARTED", "UNDOING")):
            for n, status in steps:
                if status in group:
                    return self.PHASE[status], n
        if not self.failing:
            return next((("do", n) for n, s in steps if s == "WAITING"), None)
        for n, status in reversed(steps):
            if status == "DONE" and self.undoes[n]:
                return "undo", n
        return None

    @property
    def result(self) -> str:
        """OPEN, DONE, UNDONE, or PARTLY if something couldn't be taken back."""
        if not self.state["consent"] or self.next():
            return "OPEN"
        if not self.failing:
            return "DONE"
        left = {"DONE", "KEPT"} & set(self.state["steps"].values())
        return "PARTLY" if left else "UNDONE"
