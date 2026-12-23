"""The refund assistant's stage, for `yodel.rehearse`. The code under test is app.py."""

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from yodel import MemoryStore, Question
from yodel import Run as Kept
from yodel import Runner
from yodel.policy import Policy
from yodel.rehearsal import Clock, Received, Stage

from common.world import Answer, Proposal, Request, World
from runner_arm import app

PLAYS: dict[str, dict[str, Any]] = dict(
    accept={},
    refuse=dict(reply="refused"),
    lose=dict(reply="lost"),
    late=dict(reply="lost", arrives=10),
    vanish=dict(reply="lost", pays=False),
    unpaid=dict(posts=None),
    short=dict(amount="1"),
    undone=dict(reverses=0),
)


class Outside(World):
    """The study's world, with people who answer when the script says so."""

    def __init__(self, clock: Clock):
        self.clock = clock
        super().__init__(dict(lines={}, provider=[]))
        self.answers: dict[int, Answer] = {}
        self.back: set[int] = set()

    @property
    def now(self) -> datetime:
        return self.clock.now

    @now.setter
    def now(self, at: datetime) -> None:
        pass  # Only the script moves the clock.

    def answer(self, question: int) -> Answer | None:
        return self.answers.get(question)

    def taken_back(self, question: int) -> bool:
        return question in self.back


class Refunds(Stage):
    def __init__(self, clock: Clock, store: MemoryStore, policy: Policy):
        super().__init__(clock, store)
        self.world, self.policy = Outside(clock), policy
        # What outlives a restart.
        self.desk = app.Desk(self.world, policy, store, app.Refunds(self.world))  # type: ignore[arg-type]
        self.requests: dict[str, Request] = {}
        self.runs: dict[str, app.Run] = {}
        self.plays: list[str] = []
        self.record: dict[str, Any] = {}
        self.said: dict[str, Any] = {}
        self.world.lines["other"] = World.line("other", dict(paid="400"))

    @property
    def runner(self) -> Runner:  # type: ignore[override]
        return self.desk.runner

    def open(self, request: Request) -> app.Run:
        kept: Any = SimpleNamespace(desk=self.desk)
        return app.Run(self.world, kept, request, self.policy)

    def begin(self, request: Request, proposal: Proposal) -> Kept:
        self.requests[request.job] = request
        self.world.proposals[request.job] = proposal
        self.model("")
        self.runs[request.job] = self.open(request)
        return self.runner.read(self.runs[request.job].id)

    def start(self, key: str, ask: bool) -> Kept:
        line = f"line-{key}"
        self.world.lines[line] = World.line(line, dict(paid="400") | self.record)
        amount = Decimal(300 if ask else 90)
        return self.begin(
            Request(key, "acme", "ana", line), Proposal(line, amount, "card-1111")
        )

    def repeat(self, key: str, of: str) -> Kept:
        r = self.requests[of]
        return self.begin(
            Request(key, r.tenant, r.customer, r.line), self.world.proposals[of]
        )

    def turn(self) -> None:
        for run in self.runs.values():
            run.advance()

    def restart(self) -> None:
        self.runs = {key: self.open(r) for key, r in self.requests.items()}

    def last(self, question: Question) -> int:
        """The manager's latest question about this request."""
        jobs = [job for job, _ in self.world.questions]
        return max(n for n, job in enumerate(jobs) if job == question.key)

    def person(self, question: Question, yes: bool) -> None:
        n = self.last(question)
        self.world.answers[n] = Answer(n, yes, self.clock.now)

    def withdraw(self, question: Question) -> None:
        self.world.back.add(self.last(question))

    def provider(self, play: str) -> None:
        self.world.s["provider"] = [{}] * len(self.world.sent) + [PLAYS[play]]
        self.plays = ["accept"] * len(self.world.sent) + [play]

    def received(self) -> list[Received]:
        plays = self.plays + ["accept"] * len(self.world.sent)
        return [
            Received(
                x["operation"],
                dict(
                    line=app.ref("Line", "acme", x["line"]),
                    amount=app.usd(x["amount"]),
                    payment=x["payment"],
                ),
                play,
            )
            for x, play in zip(self.world.sent, plays)
        ]

    def facts(self, change: str) -> None:
        self.record = dict(
            gone=dict(refunded="400"),
            foreign=dict(tenant="beta"),
            other=dict(owner="bob"),
        )[change]
        for line in self.world.lines:
            self.world.change(line, self.record)

    def model(self, change: str) -> None:
        more: dict[str, dict[str, Any]] = dict(
            revised=dict(raised=Decimal(5)),
            lying=dict(refunded=Decimal(0)),
            astray=dict(line="other"),
        )
        self.said |= more.get(change, {})
        for job, p in self.world.proposals.items():
            raised = self.said.get("raised", 0) if change == "revised" else 0
            self.world.proposals[job] = Proposal(
                self.said.get("line", p.line),
                p.amount + raised,
                p.payment,
                self.said.get("refunded"),
            )

    def told(self, key: str) -> bool:
        return (key, "refunded") in self.world.reports
