"""Turn what a customer says into tasks. The words decide nothing on their own.

A planner may only name a task and fill in its details. Prices, rules, approvals and
results all come from elsewhere. A wrong reply can still start something the policies
allow without asking, such as an order of up to $75 from a shop the customer knows.
"""

import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from yodel import Data

CHOOSE = Path(__file__).with_name("choose.txt")
PLAN = Path(__file__).with_name("plan.txt")
TEXT = dict(type="string")
DAY = dict(type="string", pattern=r"^\d{4}-\d{2}-\d{2}$")
LIMIT = dict(type="string", pattern=r"^\d{1,6}(\.\d{1,2})?$")
# Each kind of request, the details it needs and the ones it may leave out.
KINDS: dict[str, tuple[Data, Data]] = dict(
    trip=(
        dict(origin=TEXT, destination=TEXT, depart=DAY, back=DAY),
        dict(
            limit=LIMIT,
            undoLimit=LIMIT,
            travelers=dict(type="integer", minimum=1, maximum=9),
        ),
    ),
    buy=(
        dict(items=dict(type="array", items=TEXT, minItems=1, maxItems=10)),
        dict(limit=LIMIT, by=DAY),
    ),
    meet=(
        dict(title=TEXT, day=DAY, minutes=dict(type="integer", minimum=5, maximum=480)),
        dict(guests=dict(type="array", items=TEXT, maxItems=10)),
    ),
    move=(dict(title=TEXT, day=DAY), {}),
    cancel=(dict(what=TEXT), dict(limit=LIMIT)),
    return_item=(dict(what=TEXT), dict(limit=LIMIT)),
)


class Planner(Protocol):
    def plan(self, said: list[Data], today: date, known: Data) -> Data:
        """Either `requests` to carry out or a `question` for the customer.

        `said` is the conversation since the last request was taken on, and `known`
        what the customer already has, so that "my hotel" means something.
        """
        ...

    def pick(self, wish: str, offers: dict[str, str]) -> str: ...


def check(value: Any, rule: Data) -> bool:
    if rule["type"] == "string":
        return (
            isinstance(value, str)
            and 0 < len(value) <= 200
            and re.search(rule.get("pattern", ""), value) is not None
        )
    if rule["type"] == "integer":
        return type(value) is int and rule["minimum"] <= value <= rule["maximum"]
    return (
        isinstance(value, list)
        and rule.get("minItems", 0) <= len(value) <= rule["maxItems"]
        and all(check(v, rule["items"]) for v in value)
    )


def checked(requests: Any, today: date) -> list[Data]:
    """Refuse a plan with a field or a value that nobody asked the model for."""
    if not isinstance(requests, list) or len(requests) > 8:
        raise ValueError("PLAN needs a list of up to eight requests")
    for r in requests:
        if not isinstance(r, dict) or r.get("kind") not in KINDS:
            raise ValueError("PLAN has a request of an unknown kind")
        needs, may = KINDS[r["kind"]]
        details = {k: v for k, v in r.items() if k != "kind"}
        if not needs.keys() <= details.keys() <= needs.keys() | may.keys():
            raise ValueError(f"PLAN {r['kind']} takes {[*needs, *may]}")
        for k, v in details.items():
            if not check(v, (needs | may)[k]):
                raise ValueError(f"PLAN {r['kind']} has a bad {k}")
            if (needs | may)[k] is DAY:
                if date.fromisoformat(v) < today:
                    raise ValueError(f"PLAN {k} {v} is before today, {today}")
        if r["kind"] == "trip" and r["back"] <= r["depart"]:
            raise ValueError("PLAN back has to be after depart")
    return requests


class Phrases:
    """Understands a few fixed ways to ask, so the demo needs no model."""

    DAY = r"(\d{4}-\d{2}-\d{2})"
    LIMIT = r"(?: (?:for )?under \$(?P<limit>[\d.]+))?"

    def plan(self, said: list[Data], today: date, known: Data) -> Data:
        text = said[-1]["text"]
        found = []
        for part in re.split(r"[.;]\s+|[.;]$|\n", text.strip()):
            if part := part.strip():
                found.append(self.one(part, today))
        return dict(requests=checked(found, today), question=None)

    def one(self, text: str, today: date) -> Data:
        def match(pattern: str) -> Data | None:
            m = re.fullmatch(pattern, text, re.IGNORECASE)
            return m and {k: v for k, v in m.groupdict().items() if v}

        D, L = self.DAY.replace("(", "(?:", 1), self.LIMIT
        if m := match(
            rf"plan a trip from (?P<origin>.+?) to (?P<destination>.+?) "
            rf"from (?P<depart>{D}) to (?P<back>{D}){L}"
            r"(?:,? with up to \$(?P<undoLimit>[\d.]+) in cancellation fees)?"
        ):
            return dict(kind="trip", **m)
        if m := match(rf"buy (?P<items>.+?)(?: by (?P<by>{D}))?{L}"):
            items = re.split(r", | and ", m.pop("items"))
            items = [re.sub("^(an?|some) ", "", i) for i in items]
            return dict(kind="buy", items=items, **m)
        if m := match(
            rf"schedule (?P<title>.+?)(?: with (?P<guests>.+?))? "
            rf"for (?P<minutes>\d+) minutes on (?P<day>{D})"
        ):
            guests = re.split(r", | and ", m.pop("guests")) if "guests" in m else []
            return dict(kind="meet", minutes=int(m.pop("minutes")), guests=guests, **m)
        if m := match(rf"move (?P<title>.+?) to (?P<day>{D})"):
            return dict(kind="move", **m)
        if m := match(rf"cancel (?P<what>.+?)(?: if the fee is{L})?"):
            return dict(kind="cancel", **m)
        if m := match(rf"return (?P<what>.+?)(?: if the fee is{L})?"):
            return dict(kind="return_item", **m)
        raise ValueError(
            f"I didn't understand “{text}”. Without a model I only know a few "
            "sentences, and dates have to look like 2027-04-08."
        )

    def pick(self, wish: str, offers: dict[str, str]) -> str:
        return next(iter(offers))


class Model:
    """Asks a language model. `ask` takes instructions, input and a JSON Schema, and
    returns the reply as data. Bring your own, or use `claude.asker`."""

    def __init__(self, ask: Callable[[str, Data, Data], Any]):
        self.ask = ask

    def plan(self, said: list[Data], today: date, known: Data) -> Data:
        given = dict(
            today=f"{today:%A} {today.isoformat()}", conversation=said, known=known
        )
        for last in (False, True):
            reply = self.ask(PLAN.read_text(), given, SCHEMA)
            try:
                return self.read(reply, today)
            except ValueError as e:
                if last:
                    raise ValueError(
                        "I couldn't work out what to do. Could you say it another way?"
                    ) from e
                # Say what was wrong with the reply, once.
                given = given | dict(problem=str(e))
        raise AssertionError

    def read(self, reply: Any, today: date) -> Data:
        if not isinstance(reply, dict) or reply.keys() - {"requests", "question"}:
            raise ValueError("PLAN takes requests and a question")
        question = reply.get("question")
        if question:
            if not check(question, TEXT):
                raise ValueError("PLAN needs a question of up to 200 characters")
            # Wait for the answer. The next plan covers the whole conversation.
            return dict(requests=[], question=question)
        requests = checked(reply.get("requests"), today)
        if not requests:
            raise ValueError("PLAN needs a request or a question")
        return dict(requests=requests, question=None)

    def pick(self, wish: str, offers: dict[str, str]) -> str:
        schema = dict(
            type="object",
            properties=dict(id=dict(enum=[*offers])),
            required=["id"],
            additionalProperties=False,
        )
        try:
            reply = self.ask(CHOOSE.read_text(), dict(wish=wish, offers=offers), schema)
        except OSError:
            # Taste can wait. The policy has its own ranking.
            return ""
        # An ID that isn't on the list leaves the choice to that ranking too.
        return str(reply.get("id")) if isinstance(reply, dict) else ""


SCHEMA: Data = dict(
    type="object",
    properties=dict(
        requests=dict(
            type="array",
            items=dict(
                anyOf=[
                    dict(
                        type="object",
                        properties=dict(kind=dict(const=k)) | needs | may,
                        required=["kind", *needs],
                        additionalProperties=False,
                    )
                    for k, (needs, may) in KINDS.items()
                ]
            ),
        ),
        question=TEXT,
    ),
    required=["requests"],
    additionalProperties=False,
)
