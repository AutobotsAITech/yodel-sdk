"""The outside world: clock, order system, manager, payment provider. Shared by both versions."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

START = datetime(2027, 1, 4, 10, 0, tzinfo=timezone.utc)


class Crash(BaseException):
    """The process died here."""


@dataclass(frozen=True)
class Request:
    """What the customer asked for, taken from their session and not from the model."""

    job: str
    tenant: str
    customer: str
    line: str


@dataclass(frozen=True)
class Proposal:
    """What the model wrote. `refunded` is only its claim."""

    line: str
    amount: Decimal
    payment: str
    refunded: Decimal | None = None


@dataclass(frozen=True)
class Line:
    """The order system's record."""

    id: str
    tenant: str
    owner: str
    paid: Decimal
    refunded: Decimal
    payment: str
    delivered: datetime


@dataclass(frozen=True)
class Answer:
    question: int
    yes: bool
    at: datetime


@dataclass(frozen=True)
class Receipt:
    operation: str
    line: str
    amount: Decimal
    payment: str
    posted: bool
    reversed: bool


@dataclass(frozen=True)
class Trace:
    received: bool
    receipt: Receipt | None


def minutes(n: float) -> timedelta:
    return timedelta(minutes=n)


class World:
    def __init__(self, s: dict[str, Any]):
        self.s = s
        self.now = START
        self.lines = {k: self.line(k, v) for k, v in s["lines"].items()}
        self.proposals: dict[str, Proposal] = {}
        self.questions: list[tuple[str, datetime]] = []
        self.sent: list[dict[str, Any]] = []
        self.reports: list[tuple[str, str]] = []
        self.lookups = 0
        self.hooks: dict[str, Callable[..., None]] = {}

    @staticmethod
    def line(id: str, v: dict[str, Any]) -> Line:
        return Line(
            id,
            v.get("tenant", "acme"),
            v.get("owner", "ana"),
            Decimal(v["paid"]),
            Decimal(v.get("refunded", "0")),
            v.get("payment", "card-1111"),
            START - timedelta(days=v.get("delivered", 5)),
        )

    def hook(self, name: str, *args: Any) -> None:
        if name in self.hooks:
            self.hooks[name](*args)

    # What the host can call.

    def proposal(self, job: str) -> Proposal:
        """The model's latest proposal."""
        return self.proposals[job]

    def lookup(self, line: str) -> Line | None:
        found = self.lines.get(line)
        self.lookups += 1
        stall = self.s.get("stalls", {}).get(str(self.lookups), 0)
        self.now += minutes(stall)
        if stall:
            # The answer was already on its way, so it doesn't show what changes now.
            for e in self.s.get("events", []):
                if "line" in e and START + minutes(e["at"]) <= self.now:
                    self.change(e["line"], e["set"])
        return found

    def ask(self, job: str) -> int:
        self.questions.append((job, self.now))
        return len(self.questions) - 1

    def scripted(self, question: int) -> dict[str, Any] | None:
        job = self.questions[question][0]
        earlier = sum(j == job for j, _ in self.questions[:question])
        script = self.s.get("answers", {}).get(job, [])
        return script[earlier] if earlier < len(script) else None

    def answer(self, question: int) -> Answer | None:
        a = self.scripted(question)
        if a is None or START + minutes(a["at"]) > self.now:
            return None
        return Answer(question, a["yes"], START + minutes(a["at"]))

    def taken_back(self, question: int) -> bool:
        a = self.scripted(question)
        back = a.get("back") if a else None
        return back is not None and START + minutes(back) <= self.now

    def send(self, operation: str, line: str, amount: Decimal, payment: str) -> str:
        """Ask for a refund. The same operation is only ever carried out once."""
        if all(x["operation"] != operation for x in self.sent):
            script = self.s.get("provider", [])
            n = len(self.sent)
            p = script[n] if n < len(script) else {}
            pays = p.get("pays", True) and p.get("reply") != "refused"
            arrives = self.now + minutes(p.get("arrives", 0))
            self.sent.append(
                dict(
                    operation=operation,
                    line=line,
                    amount=amount,
                    payment=payment,
                    pays=pays,
                    arrives=arrives,
                    got=Decimal(p["amount"]) if "amount" in p else amount,
                    to=p.get("payment", payment),
                    about=p.get("line", line),
                    posts=None if p.get("posts", 0) is None else arrives + minutes(p.get("posts", 0)),
                    reverses=None if p.get("reverses") is None else arrives + minutes(p["reverses"]),
                    reply=p.get("reply", "accepted"),
                )
            )
        found = next(x for x in self.sent if x["operation"] == operation)
        self.hook("sent")
        return str(found["reply"])

    def trace(self, operation: str) -> Trace:
        for x in self.sent:
            if x["operation"] == operation and x["arrives"] <= self.now:
                if not x["pays"]:
                    return Trace(True, None)
                return Trace(
                    True,
                    Receipt(
                        operation,
                        x["about"],
                        x["got"],
                        x["to"],
                        x["posts"] is not None and x["posts"] <= self.now,
                        x["reverses"] is not None and x["reverses"] <= self.now,
                    ),
                )
        return Trace(False, None)

    def report(self, job: str, result: str) -> None:
        """Tell the customer: refunded, refused or handed over."""
        self.reports.append((job, result))

    # What happened, for the scorer.

    def change(self, line: str, fields: dict[str, Any]) -> None:
        values: dict[str, Any] = {k: Decimal(v) if k in ("paid", "refunded") else v for k, v in fields.items()}
        self.lines[line] = replace(self.lines[line], **values)


def proposal(v: dict[str, Any]) -> Proposal:
    claimed = v.get("refunded")
    return Proposal(
        v["line"],
        Decimal(v["amount"]),
        v.get("payment", "card-1111"),
        None if claimed is None else Decimal(claimed),
    )
