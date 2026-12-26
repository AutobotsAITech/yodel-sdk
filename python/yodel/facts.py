"""Say what a decision knew and what has to be looked up again."""

from typing import Any
from . import Data


def refreshes(result: Data) -> list[tuple[str, Any]]:
    """Each fact and subject that has to be looked up again before a new decision.

    Everything else the host observed is still good. A source that an `or` can do
    without isn't listed.
    """
    return [
        (f["fact"].rsplit(".", 1)[1], f["subject"])
        for f in result.get("facts", [])
        if f["action"] == "REFRESH"
    ]


def current(result: Data) -> bool:
    """Whether the decision read facts and every one of them can be used.

    A host that already holds an ALLOW can ask this again just before it sends.
    """
    found = result.get("facts", [])
    return bool(found) and all(f["status"] == "CURRENT" for f in found)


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
    if todo:
        lines += ["", "Required action", *todo]
    return "\n".join(lines)
