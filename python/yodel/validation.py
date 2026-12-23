"""Checks on a model's reply. A sealed package holds their names and settings."""

from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any
import re
from . import Data, canonical
from .builder import identifier
from .snapshot import check_value

# What each problem leads to. The first one listed decides, because asking a model to
# repair a claim it can't support invites it to invent the support.
KINDS = ("unsupported_claim", "insufficient_context", "invalid_output")


@dataclass(frozen=True)
class Problem:
    kind: str
    code: str
    path: str = ""

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError("PROBLEM")


@dataclass(frozen=True)
class Reply:
    """What a check may look at."""

    output: Data
    citations: list[Data]
    view: Data
    evidence: Data


Host = Callable[[Reply], list[Problem]]


@dataclass(frozen=True)
class SchemaValid:
    """The output is exactly its record. This always runs, listed or not."""


@dataclass(frozen=True)
class CitationsSupported:
    """Every field quotes its evidence, and the evidence states its value there.

    List the fields that a model works out in `inferred`. They still need an exact
    quote, but code can't tell whether it supports them, so they stay unverified.
    """

    inferred: tuple[str, ...] = ()

    def run(self, reply: Reply) -> tuple[list[Problem], Data]:
        problems: list[Problem] = []
        found: Data = {}
        for field, value in reply.output.items():
            cited = [c for c in reply.citations if c["field"] == field]
            if value is None or value == []:
                # Nothing is claimed, but a quote would say otherwise.
                if cited:
                    problems.append(
                        Problem("unsupported_claim", "CITED_NOTHING", field)
                    )
                continue
            quotes = [
                (c["quote"], source)
                for c in cited
                for source in [reply.evidence.get(c["handle"], "")]
                if c["quote"].strip() and c["quote"] in source
            ]
            inferred = field in self.inferred
            if not cited:
                problems.append(Problem("unsupported_claim", "NOT_CITED", field))
            elif len(quotes) != len(cited):
                problems.append(Problem("unsupported_claim", "QUOTE_NOT_FOUND", field))
            elif not inferred and not all(
                any(contains(q, v, source) for q, source in quotes)
                for v in (value if isinstance(value, list) else [value])
            ):
                problems.append(Problem("unsupported_claim", "NOT_IN_QUOTE", field))
            else:
                found[field] = [
                    dict(handle=c["handle"], quote=c["quote"], verified=not inferred)
                    for c in cited
                ]
        if {c["field"] for c in reply.citations} - set(reply.output):
            # The names came from the model, so don't repeat them.
            problems.append(Problem("invalid_output", "CITED_UNKNOWN_FIELD"))
        return problems, found


def contains(quote: str, value: Any, source: str) -> bool:
    """Whether the quote states this value, and not just part of a longer one.

    A quote can cut a value short, so this looks for whole values in the source and
    then for a place where the quote covers one.
    """
    if type(value) is not str or not value:
        return False

    def covered(start: int, end: int) -> bool:
        first = max(0, end - len(quote))
        return source.find(quote, first, start + len(quote)) >= 0

    # A value with leading zeros is an identifier, not a number.
    if re.fullmatch(r"-?(0|[1-9]\d*)(\.\d+)?", value):
        # 1,250.00 and 1250 are the same number. 12 isn't in 1,250.
        number = r"(?<![\w.,-])-?\$?(?:\d[\d,]*\d|\d)(?:\.\d+)?(?!\w|\.\d)"
        for m in re.finditer(number, source):
            # A quote may leave out the currency sign, but not a minus.
            if not covered(m.start() + m[0].startswith("$"), m.end()):
                continue
            plain = m[0].replace("$", "")
            whole = plain.partition(".")[0].lstrip("-")
            if "," in whole and not re.fullmatch(r"\d{1,3}(,\d{3})+", whole):
                continue
            if Decimal(plain.replace(",", "")) == Decimal(value):
                return True
        return False
    whole_text = rf"(?<![\w.-]){re.escape(value)}(?!-?\w|[.,]\d)"
    return any(covered(*m.span()) for m in re.finditer(whole_text, source))


@dataclass(frozen=True)
class AmountsReconcile:
    """`total` is the sum of these fields, or their product."""

    total: str = "amount"
    of: tuple[str, ...] = ("quantity", "price")
    by: str = "product"

    def __post_init__(self) -> None:
        if self.by not in ("sum", "product") or not self.of or self.total in self.of:
            raise ValueError("AMOUNTS")
        for name in (self.total, *self.of):
            identifier(name)

    def run(self, reply: Reply) -> list[Problem]:
        with localcontext() as ctx:
            ctx.prec = 80
            try:
                parts = [Decimal(reply.output[f]) for f in self.of]
                total = Decimal(reply.output[self.total])
            except (InvalidOperation, TypeError, KeyError):
                return [Problem("invalid_output", "NOT_AN_AMOUNT", self.total)]
            made = Decimal(self.by == "product")
            for part in parts:
                made = made * part if self.by == "product" else made + part
        if made != total:
            return [Problem("invalid_output", "AMOUNT_MISMATCH", self.total)]
        return []


@dataclass(frozen=True)
class HostCheck:
    """A check the deployment supplies by name. A run without it doesn't start."""

    name: str

    def __post_init__(self) -> None:
        identifier(self.name)


Check = SchemaValid | CitationsSupported | AmountsReconcile | HostCheck
CHECKS: dict[str, Any] = {
    t.__name__: t
    for t in (SchemaValid, CitationsSupported, AmountsReconcile, HostCheck)
}


def export(checks: tuple[Check, ...]) -> list[Data]:
    return [dict(asdict(c), check=type(c).__name__) for c in checks]


def load(data: list[Data]) -> tuple[Check, ...]:
    return tuple(
        CHECKS[d["check"]](
            **{
                k: tuple(v) if isinstance(v, list) else v
                for k, v in d.items()
                if k != "check"
            }
        )
        for d in data
    )


def shape(output: Any, record: str, exports: Data, tenant: str) -> Iterator[Problem]:
    """What keeps this from being the record, one problem for each field."""
    fields = exports["records"][record]
    if not isinstance(output, dict):
        yield Problem("invalid_output", "NOT_A_RECORD")
        return
    if output.keys() - fields.keys():
        # The names came from the model, so don't repeat them.
        yield Problem("invalid_output", "UNKNOWN_FIELD")
    for name, ty in fields.items():
        if name not in output:
            yield Problem("invalid_output", "MISSING_FIELD", name)
            continue
        try:
            check_value(output[name], ty, exports, tenant)
        except (ValueError, TypeError, AttributeError):
            yield Problem("invalid_output", "WRONG_TYPE", name)


def small(value: Any, limit: int = 65536) -> bool:
    return len(canonical(value)) <= limit
