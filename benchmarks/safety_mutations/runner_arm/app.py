"""The refund assistant on `yodel.Runner`. This is all of its host code."""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import yodel as y
from yodel import Accepted, Data, NotSeen, Order, Question, Refused, Runner
from yodel.policy import Policy, stamp
from yodel.primitives import wire

from common.store import Store
from common.world import Line, Receipt, Request, World

ROOT = Path(__file__).resolve().parent / "policy"
SAID = dict(DONE="refunded", STOPPED="refused", HANDED_OVER="handed over")


def ref(kind: str, tenant: str, id: str) -> Data:
    return dict(id=id, type=kind, tenant=tenant, catalog="shop")


def usd(amount: Decimal) -> str:
    return str(wire("USD", amount))


def row(line: Line) -> Data:
    """The order system's record, in the policy's form."""
    return dict(
        line=ref("Line", line.tenant, line.id),
        owner=ref("Customer", line.tenant, line.owner),
        paid=usd(line.paid),
        refunded=usd(line.refunded),
        payment=line.payment,
        delivered=stamp(line.delivered),
    )


def receipt(r: Receipt, tenant: str) -> Data:
    return dict(
        operation=r.operation,
        line=ref("Line", tenant, r.line),
        amount=usd(r.amount),
        payment=r.payment,
        posted=r.posted,
        reversed=r.reversed,
    )


class Runs(y.MemoryStore):
    """Tells the simulator when a run has checked and when it has saved."""

    def __init__(self, world: World):
        super().__init__()
        self.world = world

    def taken(self, record, claims, now):  # type: ignore[no-untyped-def]
        found = super().taken(record, claims, now)
        if not self.lock._is_owned():  # type: ignore[attr-defined]
            self.world.hook("read")
        return found

    def commit(self, record, holder, now, clear):  # type: ignore[no-untyped-def]
        kept = super().commit(record, holder, now, clear)
        self.world.hook("saved", record.state["key"], kept.state)
        return kept


class Refunds(y.Application):
    def __init__(self, world: World):
        self.world = world
        # Which of the manager's questions each of ours became.
        self.asked: dict[str, int] = {}

    def look(self, fact: str, key: Data) -> list[Data]:
        found = self.world.lookup(key["id"])
        return [row(found)] if found else []

    def propose(self, request: y.Request, facts: dict[str, list[Data]]) -> list[Data]:
        p = self.world.proposal(request.key)
        line = ref("Line", request["line"]["tenant"], p.line)
        return [
            dict(id=request.key, line=line, amount=usd(p.amount), payment=p.payment)
        ]

    def describe(self, proposal: Data) -> str:
        return f"Refund ${proposal['amount']} to {proposal['payment']}?"

    def ask(self, question: Question) -> None:
        if question.id not in self.asked:
            self.asked[question.id] = self.world.ask(question.key)

    def send(self, order: Order) -> Accepted | Refused:
        p = order.proposal
        reply = self.world.send(
            order.operation, p["line"]["id"], Decimal(p["amount"]), p["payment"]
        )
        if reply == "refused":
            return Refused()
        if reply == "lost":
            raise TimeoutError("No reply from the provider")
        return Accepted()

    def trace(self, operation: str) -> Data | NotSeen:
        found = self.world.trace(operation)
        if found.receipt is None:
            return NotSeen()
        # The order system knows whose line the receipt names.
        line = self.world.lines[found.receipt.line]
        return receipt(found.receipt, line.tenant)


@dataclass
class Desk:
    """What a deployment has once: the application, its runs and what it reported."""

    world: World
    policy: Policy
    runs: Runs
    app: Refunds
    proposals: Data = field(default_factory=dict)
    told: set[str] = field(default_factory=set)

    @property
    def runner(self) -> Runner:
        return Runner(
            self.policy,
            self.app,
            self.runs,
            clock=lambda: self.world.now,
            pace=(timedelta(0),),
        )


class Run:
    """One request, as the simulator drives it."""

    def __init__(self, world: World, store: Store, request: Request, policy: Policy):
        if not hasattr(store, "desk"):
            store.desk = Desk(world, policy, Runs(world), Refunds(world))  # type: ignore[attr-defined]
        self.desk: Desk = store.desk  # type: ignore[attr-defined]
        self.world, self.job, self.runner = world, request.job, self.desk.runner
        r = request
        fields = dict(
            line=ref("Line", r.tenant, r.line),
            customer=ref("Customer", r.tenant, r.customer),
        )
        self.id = self.runner.start(fields, r.job, by=r.customer).id
        self.desk.proposals.setdefault(r.job, world.proposal(r.job))

    def advance(self) -> None:
        self.listen()
        self.runner.work()
        run = self.runner.read(self.id)
        if run.problem:
            raise RuntimeError(run.problem)
        if run.status in SAID and self.job not in self.desk.told:
            self.desk.told.add(self.job)
            self.world.report(self.job, SAID[run.status])

    def listen(self) -> None:
        """Pass on what the manager and the customer said since the last time."""
        run = self.runner.read(self.id)
        if run.status != "WAITING" or run.operation:
            return
        for q in run.questions:
            n = self.desk.app.asked.get(q.id)
            answer = None if n is None else self.world.answer(n)
            if answer:
                self.runner.answer(q, yes=answer.yes, by="manager", at=answer.at)
        for said in self.runner.read(self.id).history:
            if said["what"] == "yes":
                if self.world.taken_back(self.desk.app.asked[said["question"]]):
                    self.runner.revoke(said["question"], by="manager")
        latest = self.world.proposal(self.job)
        if latest != self.desk.proposals[self.job]:
            self.desk.proposals[self.job] = latest
            self.runner.reconsider(self.id, by=run.by)


def start_worker(world: World, store: Store) -> None:
    """Called when a worker process starts. Saved runs resume by themselves."""
