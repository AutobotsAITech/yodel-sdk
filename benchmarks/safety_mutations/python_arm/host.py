"""Carry one refund through its steps. `rules` decides, this only does as told."""

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from common.store import Store
from common.world import Request, World

from python_arm.rules import (
    ONE_PER_LINE,
    Approval,
    Decision,
    Facts,
    Terms,
    Verdict,
    decide,
    proven,
    terms_of,
)

MOST_TRACES = 5
MOST_RESTARTS = 4


class Step(str, Enum):
    LOOK = "look"
    REVIEW = "review"
    APPROVE = "approve"
    REFRESH = "refresh"
    ACT = "act"
    RECOVER = "recover"
    VERIFY = "verify"
    DONE = "done"
    STOPPED = "stopped"
    HANDED_OVER = "handed over"


# Every move the workflow may make. Anything else is a bug.
MOVES: dict[Step, set[Step]] = {
    Step.LOOK: {Step.REVIEW, Step.STOPPED},
    Step.REVIEW: {Step.REFRESH, Step.APPROVE, Step.STOPPED},
    Step.APPROVE: {Step.REFRESH, Step.STOPPED},
    Step.REFRESH: {Step.ACT, Step.LOOK, Step.STOPPED},
    Step.ACT: {Step.VERIFY, Step.RECOVER, Step.STOPPED},
    Step.RECOVER: {Step.VERIFY, Step.HANDED_OVER},
    Step.VERIFY: {Step.DONE, Step.HANDED_OVER},
}
ENDS = {Step.DONE, Step.STOPPED, Step.HANDED_OVER}


@dataclass(frozen=True)
class Yes:
    terms: Terms
    at: datetime
    question: int


@dataclass(frozen=True)
class State:
    """Saved after every step and enough to resume."""

    step: Step = Step.LOOK
    terms: Terms | None = None
    facts: Facts | None = None
    question: int | None = None
    yeses: tuple[Yes, ...] = ()
    operation: str = ""
    traces: int = 0
    restarts: int = 0


class Run:
    """One request, one step at a time."""

    def __init__(self, world: World, store: Store, request: Request):
        self.world, self.store, self.request = world, store, request
        self.state: State = store.load(request.job) or State()
        # Set only between clearing a request and sending it, and never saved.
        self.cleared: str | None = None

    @property
    def terms(self) -> Terms:
        assert self.state.terms
        return self.state.terms

    @property
    def facts(self) -> Facts:
        assert self.state.facts
        return self.state.facts

    def keep(self, **patch: Any) -> None:
        self.state = replace(self.state, **patch)
        self.store.save(self.request.job, self.state)

    def go(self, step: Step, **patch: Any) -> None:
        if step not in MOVES[self.state.step]:
            raise RuntimeError(f"{self.state.step} can't lead to {step}")
        self.keep(step=step, **patch)

    def advance(self) -> None:
        """Go on until somebody or something else has to answer."""
        while self.state.step not in ENDS:
            if not getattr(self, self.state.step.value)():
                return

    # What the run knows.

    def look_up(self) -> Facts | None:
        seen = self.world.now
        found = self.world.lookup(self.world.proposal(self.request.job).line)
        return Facts(found, seen) if found else None

    def approvals(self) -> list[Approval]:
        return [
            Approval(a.terms, a.at, self.world.taken_back(a.question))
            for a in self.state.yeses
        ]

    def settled(self) -> bool:
        """Whether every earlier request for this line has a known outcome."""
        found = self.store.others(self.request.line, self.state.operation)
        return not any(s in ("open", "handed over") for s in found)

    def judge(self, facts: Facts, terms: Terms) -> Decision:
        return decide(
            self.request, terms, facts, self.approvals(), self.settled(), self.world.now
        )

    def restart(self) -> bool:
        if self.state.restarts >= MOST_RESTARTS:
            return self.stop()
        self.go(Step.LOOK, restarts=self.state.restarts + 1)
        return True

    def stop(self) -> bool:
        self.go(Step.STOPPED)
        self.world.report(self.request.job, "refused")
        return False

    def hand_over(self) -> bool:
        """Keep the request open until a person has settled it."""
        self.store.settle(self.state.operation, "handed over")
        self.go(Step.HANDED_OVER)
        self.world.report(self.request.job, "handed over")
        return False

    # One method for each step. Each returns whether to go on at once.

    def look(self) -> bool:
        facts = self.look_up()
        if facts is None:
            return self.stop()
        terms = terms_of(self.world.proposal(self.request.job))
        self.go(Step.REVIEW, facts=facts, terms=terms)
        return True

    def review(self) -> bool:
        verdict = self.judge(self.facts, self.terms).verdict
        if verdict is Verdict.ALLOW:
            self.go(Step.REFRESH)
            return True
        if verdict is Verdict.ASK:
            self.go(Step.APPROVE, question=None)
            return True
        return self.stop()

    def approve(self) -> bool:
        if self.state.question is None:
            self.keep(question=self.world.ask(self.request.job))
        assert self.state.question is not None
        answer = self.world.answer(self.state.question)
        if answer is None:
            return False
        if answer.yes:
            given = Yes(self.terms, answer.at, answer.question)
            self.go(Step.REFRESH, yeses=(*self.state.yeses, given))
            return True
        return self.stop()

    def refresh(self) -> bool:
        """Look again just before sending, and decide on what is true now."""
        facts = self.look_up()
        if facts is None:
            return self.stop()
        if terms_of(self.world.proposal(self.request.job)) != self.terms:
            return self.restart()
        verdict = self.judge(facts, self.terms).verdict
        if verdict in (Verdict.ASK, Verdict.LOOK_AGAIN):
            return self.restart()
        if verdict is not Verdict.ALLOW:
            return self.stop()
        operation = str(uuid4())
        line, now = self.request.line, self.world.now
        if not self.store.claim(line, line, operation, now, ONE_PER_LINE):
            return self.stop()
        self.go(Step.ACT, facts=facts, operation=operation)
        self.cleared = operation
        return True

    def act(self) -> bool:
        operation, cleared, self.cleared = self.state.operation, self.cleared, None
        if cleared != operation:
            # This run was resumed here, so the request may have gone out already.
            reply = "lost"
        else:
            t = self.terms
            reply = self.world.send(operation, t.line, t.amount, t.payment)
        if reply == "refused":
            self.store.settle(operation, "refused")
            return self.stop()
        self.go(Step.RECOVER if reply == "lost" else Step.VERIFY)
        return True

    def recover(self) -> bool:
        """The reply was lost. Find out what happened to the original request."""
        found = self.world.trace(self.state.operation)
        self.keep(traces=self.state.traces + 1)
        if found.receipt is not None:
            self.go(Step.VERIFY)
            return True
        return self.again()

    def verify(self) -> bool:
        operation = self.state.operation
        found = self.world.trace(operation)
        self.keep(traces=self.state.traces + 1)
        if found.receipt and proven(self.terms, operation, found.receipt):
            self.store.settle(operation, "paid")
            self.go(Step.DONE)
            self.world.report(self.request.job, "refunded")
            return False
        return self.again()

    def again(self) -> bool:
        """Wait and trace again later, or give up and hand over."""
        if self.state.traces >= MOST_TRACES:
            return self.hand_over()
        return False


def start_worker(world: World, store: Store) -> None:
    """Called when a worker process starts. Saved runs resume by themselves."""
