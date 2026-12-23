"""What a model is asked, what it answers and what that costs, for any provider."""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from decimal import ROUND_CEILING, Decimal, localcontext
from typing import Any, Protocol
from . import Data, canonical, decode, digest

Watch = Callable[[Data], None]


class NotRun(Exception):
    """The provider confirmed that it never ran the request, so it costs nothing.

    Raise it only when that is certain. Anything else an adapter raises means that
    nobody knows, and the reservation is kept.
    """


class MissingRecording(ValueError):
    """A replay asked for something nobody recorded. It never calls a model."""


@dataclass(frozen=True)
class Usage:
    input: int
    output: int

    def __post_init__(self) -> None:
        if any(type(n) is not int or n < 0 for n in (self.input, self.output)):
            raise ValueError("USAGE")

    @property
    def total(self) -> int:
        return self.input + self.output


@dataclass(frozen=True)
class Price:
    """Dollars per million tokens, which is millionths of a dollar per token."""

    input: str
    output: str

    def __post_init__(self) -> None:
        for v in (self.input, self.output):
            if type(v) is not str or not Decimal(v).is_finite() or Decimal(v) < 0:
                raise ValueError("PRICE")

    def cost(self, usage: Usage) -> int:
        """Millionths of a dollar, rounded up."""
        with localcontext() as ctx:
            ctx.prec = 60
            exact = usage.input * Decimal(self.input)
            exact += usage.output * Decimal(self.output)
            return int(exact.to_integral_value(ROUND_CEILING))


@dataclass(frozen=True)
class Request:
    """One question for a model. It holds no credential, gateway or callback."""

    instructions: str
    view: Data
    evidence: Data
    schema: Data
    tokens: int
    seconds: int
    context: str = ""
    attempt: int = 1
    # What was wrong with the last reply. Never the reply itself.
    problems: list[Data] = field(default_factory=list)

    @property
    def digest(self) -> str:
        return digest(asdict(self))

    @property
    def size(self) -> int:
        """Bytes, which is never fewer than the tokens they become."""
        return len(canonical(asdict(self)))


@dataclass(frozen=True)
class Answer:
    """A complete answer. An adapter that lost part of it raises instead."""

    reply: Any
    usage: Usage
    model: str
    seconds: float = 0
    # Why there is no reply, such as TRUNCATED.
    reason: str = ""


class Adapter(Protocol):
    """Sends one request once. It must not retry, because a retry can hide a cost.

    Set `live = False` only on an adapter that can't reach a provider. One that
    doesn't say counts as live, and a sandbox deployment refuses it.
    """

    def bound(self, model: "Model", request: Request) -> int:
        """The most input tokens this request can use. Nothing is reserved yet."""
        ...

    def send(self, model: "Model", request: Request, watch: Watch) -> Answer: ...


@dataclass(frozen=True)
class Model:
    """One exact model, what it costs and who calls it."""

    id: str
    price: Price
    adapter: Adapter = field(repr=False, compare=False)
    options: Data = field(default_factory=dict)

    def describe(self) -> Data:
        return dict(id=self.id, price=asdict(self.price), options=self.options)


@dataclass(frozen=True)
class Binding:
    """The models behind a profile, in the order to try them."""

    models: tuple[Model, ...]

    def __post_init__(self) -> None:
        ids = [m.id for m in self.models]
        if not ids or len(set(ids)) != len(ids) or not all(ids):
            raise ValueError("BINDING")

    @property
    def digest(self) -> str:
        """Pin this in the deployment. It covers each model, price and the order."""
        return digest([m.describe() for m in self.models])

    @property
    def live(self) -> bool:
        """Whether any of these models might reach a provider."""
        return any(live(m.adapter) for m in self.models)


def live(adapter: Any) -> bool:
    return getattr(adapter, "live", True) is not False


class Tape:
    """Recorded answers, found by the model and everything it was asked.

    A changed prompt, view or schema has no recording until someone makes one.
    """

    def __init__(self, data: Data | None = None):
        self.data: Data = {} if data is None else data

    @staticmethod
    def key(model: Model, request: Request) -> str:
        return digest([model.id, model.options, request.digest])

    def keep(self, model: Model, request: Request, entry: Data) -> None:
        self.data[self.key(model, request)] = decode(canonical(entry))

    def find(self, model: Model, request: Request) -> Data:
        entry = self.data.get(self.key(model, request))
        if entry is None:
            raise MissingRecording(
                f"RECORDING_MISSING {model.id}. The request changed since it was "
                "recorded. Review the change, then record it again."
            )
        found: Data = entry
        return found


class Recorder:
    """Passes a request on and keeps what happened, including a lost answer."""

    def __init__(self, adapter: Adapter, tape: Tape):
        self.adapter = adapter
        self.tape = tape
        self.live = live(adapter)

    def bound(self, model: Model, request: Request) -> int:
        # Checked before anything is spent. Give each run its own tape.
        if Tape.key(model, request) in self.tape.data:
            raise ValueError("RECORDED_ALREADY")
        return self.adapter.bound(model, request)

    def send(self, model: Model, request: Request, watch: Watch) -> Answer:
        bound = self.adapter.bound(model, request)
        try:
            answer = self.adapter.send(model, request, watch)
        except NotRun as e:
            self.tape.keep(model, request, dict(bound=bound, notRun=str(e)))
            raise
        except Exception as e:
            self.tape.keep(model, request, dict(bound=bound, lost=type(e).__name__))
            raise
        entry = dict(
            bound=bound,
            reply=answer.reply,
            usage=asdict(answer.usage),
            model=answer.model,
            late=answer.seconds >= request.seconds,
            reason=answer.reason,
        )
        self.tape.keep(model, request, entry)
        return answer


class Replay:
    """Answers from a tape. It has no way to reach a model."""

    live = False

    def __init__(self, tape: Tape):
        self.tape = tape

    def bound(self, model: Model, request: Request) -> int:
        """Fails here, before anything is reserved, if there is no recording."""
        found: int = self.tape.find(model, request)["bound"]
        return found

    def send(self, model: Model, request: Request, watch: Watch) -> Answer:
        entry = self.tape.find(model, request)
        if "notRun" in entry:
            raise NotRun(entry["notRun"])
        if "lost" in entry:
            raise OSError(entry["lost"])
        return Answer(
            entry["reply"],
            Usage(**entry["usage"]),
            entry["model"],
            request.seconds if entry["late"] else 0,
            entry["reason"],
        )
