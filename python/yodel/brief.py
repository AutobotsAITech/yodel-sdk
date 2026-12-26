"""Tell a model where a run stands, from the policy and the run themselves.

A brief only informs. The gateway still decides, whatever a model makes of this.
Anything that isn't known to be safe to show is left out and listed in `withheld`, for
the author and never for the model.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from . import Data, digest
from .describe import fields as described, model_context
from .facts import options
from .policy import Policy, stamp
from .snapshot import declaration, limits

# A count of what is left helps a planner. An amount of money would tell it how to stay
# just under a limit, so `spend` and `liability` are only shown on request.
COUNTS = dict(
    writes=("external write", "external writes"),
    reads=("lookup", "lookups"),
    steps=("step", "steps"),
    contacts=("contact", "contacts"),
    disclosures=("disclosure", "disclosures"),
    interruptions=("question to a person", "questions to a person"),
    replans=("change of plan", "changes of plan"),
)
# What each code means for the next step, for a rule without words of its own.
NEEDED = dict(
    APPROVAL_REQUIRED="A person has to approve this.",
    APPROVAL_EXPIRED="An approval ran out, so ask for it again.",
    USAGE_UNKNOWN="Usage has to be brought up to date.",
    INCOMPLETE_COVERAGE="The search has to be completed.",
    UNKNOWN="Something this depends on has to be looked up.",
    STALE="Something this depends on has to be looked up again.",
    SUBJECT_REQUIRED="It has to be clear what this is about.",
    AMBIGUOUS="The request has to be clarified.",
    NO_CANDIDATE="There is no proposal yet.",
)
REFUSED = dict(
    PROHIBITED="This is prohibited.",
    EXPIRED="The time for this has passed.",
    BUDGET_EXHAUSTED="A limit has been reached.",
    LIMIT_EXCEEDED="A limit has been reached.",
    DECLINED="A person said no.",
    PAUSED="Work is paused.",
    CONFLICTED="Two sources disagree.",
    ISSUER="A source isn't one the policy accepts.",
    UNTRUSTED="A source couldn't be vouched for.",
)
FAILED = set(
    "invalid blocked expired declined conflict uncertain noEffect unsupported".split()
)


@dataclass(frozen=True)
class Brief:
    data: Data
    withheld: list[str] = field(default_factory=list, compare=False)

    @property
    def digest(self) -> str:
        return digest(self.data)

    def __str__(self) -> str:
        return render(self.data)


def words(name: str) -> str:
    """An action or fact by its short name. Everything here comes from the policy."""
    return name.rsplit(".", 1)[-1]


def marked(policy: Policy, record: str) -> tuple[Data, list[str]]:
    """The fields of a record that say a model may see them, and the ones that don't."""
    known = described(policy.bundle)
    strict = {
        r: {
            f: dict(known.get(r, {}).get(f, {})) | dict(uses=uses)
            for f in names
            for uses in [known.get(r, {}).get(f, {}).get("uses", [])]
        }
        for r, names in policy.exports["records"].items()
    }
    schema = model_context(dict(fields=strict), policy.exports, record)
    shown = schema["properties"]
    lost = [f for f in policy.exports["records"][record] if f not in shown]
    return shown, [f"{record}.{f} isn't marked for a model" for f in lost]


def history(graph: Data, path: Iterable[Data]) -> list[str]:
    """The steps of a run that went wrong, by the names the graph gives them."""
    node, out = graph["entry"], []
    for step in path:
        if node not in graph["nodes"]:
            break
        if step["tag"] in FAILED:
            out.append(f"{node} ended as {step['tag']}.")
        node = graph["nodes"][node]["edges"][step["tag"]]
    return out


def brief(
    policy: Policy,
    *,
    objective: str,
    actions: Iterable[str] = (),
    result: Data | None = None,
    usage: Data | None = None,
    deadline: datetime | str | None = None,
    plan: Data | None = None,
    graph: Data | None = None,
    path: Iterable[Data] = (),
    needs: Iterable[str] = (),
    money: bool = False,
) -> Brief:
    """What a model may know about this moment of a run.

    `actions` are the ones it may propose now. `result` is what `policy.evaluate` said
    last, `usage` what has been used, `plan` what `Flow.plan` found, and `graph` and
    `path` how the run got here. `objective` and `needs` are the host's own words, so
    never build them from a document or a customer's message.
    """
    ex, withheld = policy.exports, []
    decls = policy.bundle["semantic"]["decls"]
    goal = declaration(policy.bundle, "goal")
    if "\n" in objective or len(objective) > 500:
        raise ValueError("OBJECTIVE One line of up to 500 characters")
    allowed = {words(a["action"]): a["action"] for a in goal["allow"]}
    prohibited = {
        words(a) for p in (goal, *map(decls.get, goal["apply"])) for a in p["prohibit"]
    }
    offered: Data = {}
    for name in actions:
        if name not in allowed or name in prohibited:
            raise ValueError(f"NOT_ALLOWED {name}")
        shown, lost = marked(policy, decls[allowed[name]]["input"][1])
        offered[name] = {k: v.get("description", "") for k, v in shown.items()}
        withheld += lost

    restrictions = [f"{a} is prohibited." for a in sorted(prohibited)]
    needed: list[str] = []
    for fact in (result or {}).get("facts", []):
        if fact["status"] != "CURRENT":
            needed.append(f"Look up {words(fact['fact'])} again.")
    for choice in options(result or {}):
        ways = [
            " and ".join(f"look up {words(f)} again" for f, _, act in way)
            for way in choice
            if way and all(act == "REFRESH" for _, _, act in way)
        ]
        if ways:
            text = ", or ".join(ways)
            needed.append(f"{text[0].upper()}{text[1:]}.")
    decision = (result or {}).get("decision", {"reasons": []})
    for reason in policy.reasons(decision):
        code, because = reason["code"], reason["because"]
        if code in NEEDED:
            # A fact that is named above says more than its code.
            if code not in ("UNKNOWN", "STALE") or not needed:
                needed.append(NEEDED[code])
        elif because or code in REFUSED:
            restrictions.append(because or REFUSED[code])
        else:
            restrictions.append("A rule refuses the last proposal.")
            withheld.append(f"{reason['rule']} has no `because`, only {code}")

    if usage is not None:
        for meter, limit in limits(policy.bundle, ex).items():
            if meter in COUNTS:
                one, many = COUNTS[meter]
                if meter not in usage:
                    needed.append(NEEDED["USAGE_UNKNOWN"])
                    continue
                left = max(0, int(limit) - int(usage[meter]))
                restrictions.append(
                    f"{left or 'No'} {one if left == 1 else many} "
                    f"{'remains' if left == 1 else 'remain'}."
                )
            elif meter in ("spend", "liability") and meter in usage and money:
                restrictions.append(f"${usage[meter]} of ${limit} {meter} is used.")
            else:
                withheld.append(f"the {meter} limit")

    if plan:
        verb = dict(STALE="Work out", WAITING="Check")
        fields = {c["field"] for c in plan["changes"]}
        for name, r in plan["results"].items():
            if r["status"] in verb and name not in fields | plan["consent"].keys():
                needed.append(f"{verb[r['status']]} {name} again.")
        if "RENEW" in plan["consent"].values():
            needed.append("Ask for approval again, because the terms changed.")
    data = dict(
        objective=objective,
        actions=offered,
        restrictions=list(dict.fromkeys(restrictions)),
        requirements=list(dict.fromkeys([*needed, *needs])),
        failures=history(graph, path) if graph else [],
        deadline=stamp(deadline) if deadline else None,
    )
    return Brief(data, sorted(set(withheld)))


def render(data: Data) -> str:
    def section(title: str, lines: list[str]) -> list[str]:
        return [title, *(f"    {line}" for line in lines), ""] if lines else []

    actions = []
    for name, shown in data["actions"].items():
        actions.append(name)
        actions += [f"    {k}: {v}" if v else f"    {k}" for k, v in shown.items()]
    end: Any = data["deadline"]
    out = [
        *section("Objective", [data["objective"]]),
        *section("Available actions", actions),
        *section("Current restrictions", data["restrictions"]),
        *section("Outstanding requirements", data["requirements"]),
        *section("What went wrong before", data["failures"]),
        *section("Deadline", [end] if end else []),
    ]
    return "\n".join(out).rstrip() + "\n"
