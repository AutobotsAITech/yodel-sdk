"""Say what a decision knew and what has to be looked up again."""

from typing import Any
from . import Data


def refreshes(result: Data) -> list[tuple[str, Any]]:
    """Each fact and subject that has to be looked up again before a new decision.

    Everything else the host observed is still good. If one of several sources would
    do, none of them is listed here. See `options`.
    """
    return [
        (f["fact"].rsplit(".", 1)[1], f["subject"])
        for f in result.get("facts", [])
        if f["action"] == "REFRESH"
    ]


Way = list[tuple[str, Any, str]]


def options(result: Data) -> list[list[Way]]:
    """Each choice that is still open, as the ways to settle it.

    A way lists the fact, the subject and what to do about each: REFRESH, REPLAN or
    INVESTIGATE. Taking one way is enough. This is empty for a choice that is settled
    and while a fault has to be investigated first.
    """
    found: list[list[Way]] = []

    def ways(node: Data) -> list[Way]:
        """What would satisfy a node, if anything is left to do."""
        if node["status"] == "SATISFIED":
            return [[]]
        if node["op"] == "need":
            step = (node["fact"].rsplit(".", 1)[1], node["subject"], node["action"])
            return [[step]]
        if node["op"] == "any":
            return [way for child in node["of"] for way in ways(child)]
        out: list[Way] = [[]]
        for child in node["of"]:
            # A nested choice multiplies these, and nobody reads that many.
            out = [[*a, *b] for a in out for b in ways(child)][:32]
        return out

    def walk(node: Data) -> None:
        if node["status"] != "UNSATISFIED" or node["op"] == "need":
            return
        if node["op"] == "any":
            found.append(ways(node))
            return
        for child in node["of"]:
            walk(child)

    for group in result.get("requirements", []):
        walk(group)
    return found


def leaves(result: Data) -> list[Data]:
    """Every fact that the requirements of an action asked about."""

    def walk(node: Data) -> list[Data]:
        if node["op"] == "need":
            return [node]
        return [leaf for child in node["of"] for leaf in walk(child)]

    return [leaf for g in result.get("requirements", []) for leaf in walk(g)]


def current(result: Data) -> bool:
    """Whether the decision read facts and every one of them can be used.

    A host that already holds an ALLOW can ask this again just before it sends.
    """
    found = result.get("facts", [])
    groups = result.get("requirements", [])
    return (
        bool(found)
        and all(f["status"] == "CURRENT" for f in found)
        and all(g["status"] == "SATISFIED" for g in groups)
    )


def span(ms: str) -> str:
    left, parts = int(ms), []
    for unit, size in [("d", 86400000), ("h", 3600000), ("m", 60000), ("s", 1000)]:
        n, left = divmod(left, size)
        if n:
            parts.append(f"{n}{unit}")
    return " ".join(parts[:2]) or f"{left}ms"


PROBLEMS = dict(
    MISSING="Not looked up.",
    UNTRUSTED="The host didn't vouch for it.",
    ISSUER="It came from an issuer the policy doesn't name.",
    FUTURE="It wasn't known yet at the time of the decision.",
    CONFLICTED="Two answers disagree.",
    NO_ROW="Current, but nothing in it matches the proposal.",
    ERROR="It couldn't be judged.",
)


def title(fact: Data) -> str:
    subject = fact["subject"]
    if isinstance(subject, dict):
        subject = subject.get("id", "")
    return f"{fact['fact'].rsplit('.', 1)[1]} {subject}".strip()


def explain(result: Data) -> str:
    """The state of every fact behind a decision, and what to do about it."""
    lines, todo = [result["decision"]["verdict"]], []
    for f in result.get("facts", []):
        notes = [f"Age {span(f['age'])}."] if "age" in f else []
        if "limit" in f:
            notes.append(f"Valid for {span(f['limit'])}.")
        if "validUntil" in f:
            notes.append(f"Its issuer says until {f['validUntil']}.")
        if f["status"] in PROBLEMS:
            notes.append(PROBLEMS[f["status"]])
        lines += ["", title(f), "    " + " ".join(notes)]
        if f["action"]:
            todo.append(f"    {f['action'].capitalize()} {title(f)}.")
    for group in result.get("requirements", []):
        lines += ["", *outline(group, 0)]
    if todo:
        lines += ["", "Required action", *todo]
    for choice in options(result):
        lines += ["", "Any one of these"]
        lines += [
            "    "
            + ", and ".join(f"{act.capitalize()} {name}" for name, _, act in way)
            + "."
            for way in choice
        ]
    return "\n".join(lines)


def outline(node: Data, depth: int) -> list[str]:
    """A requirement as it was judged. A mark shows the branch that was used."""
    pad = "    " * depth
    if node["op"] == "need":
        note = PROBLEMS.get(node["observation"], "")
        age = f" Age {span(node['age'])}." if "age" in node else ""
        text = f"{title(node)}: {node['observation']}.{age} "
        return [f"{pad}{text}Valid for {span(node['limit'])}. {note}".rstrip()]
    name = node.get("name", "").rsplit(".", 1)[-1]
    head = name or ("One of" if node["op"] == "any" else "All of")
    lines = [f"{pad}{head}: {node['status']}"]
    for child in node["of"]:
        below = outline(child, depth + 1)
        if child["id"] == node.get("branch"):
            below[0] += " (used)"
        lines += below
    return lines
