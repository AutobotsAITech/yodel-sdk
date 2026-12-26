"""Run `scenarios.test`, the cases a project writes in the policy's own notation.

A suite is data. Nothing in it is run, and it isn't part of the policy, so editing one
leaves every digest and approval as it was.
"""

from pathlib import Path
import re
from typing import Any

from . import Data, call, decode, read
from .cases import prepare, settle, told
from .facts import leaves
from .policy import Policy, load
from .primitives import TYPES, expand
from .snapshot import declaration, declarations

FILE = "scenarios.test"
FLAGS = set(
    "trusted guardMissing closed missingPolicy conflict paused prohibited unentitled ambiguous incomplete exhausted".split()
)
PLAIN = dict(
    tenant="Text",
    principal="Text",
    epoch="Text",
    action="Text",
    now="Instant",
    deadline="Instant",
    spendCap="USD",
) | dict.fromkeys(FLAGS, "Bool")
METERS = dict(inferenceCost="Decimal", spend="USD", liability="USD")
REFERENCE = dict.fromkeys(("id", "type", "tenant", "catalog"), "Text")
SEEN = dict(
    issuer="Text",
    observed="Instant",
    recorded="Instant",
    validUntil="Instant",
    version="Int64",
    evidence="Text",
)


class Mistake(ValueError):
    """A scenario that can't be judged, as opposed to one that fails."""


def parse(root: Path) -> list[Data]:
    source = read(root, FILE).decode()
    found: list[Data] = call("scenarioParse", source=source, file=FILE)["scenarios"]
    return found


def fixture(root: Path, name: str) -> Data:
    """The starting situation a scenario names. Only data beside the policy counts."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise Mistake(f"SCENARIO_FIXTURE {name} is not a simple name")
    try:
        if name == "base":
            data = decode(read(root, "cases.json"))
            base = data.get("base") if isinstance(data, dict) else None
        else:
            base = decode(read(root, f"fixtures/{name}.json"))
    except FileNotFoundError:
        where = "cases.json" if name == "base" else f"fixtures/{name}.json"
        raise Mistake(f"SCENARIO_FIXTURE There is no {where}") from None
    if not isinstance(base, dict):
        raise Mistake(f"SCENARIO_FIXTURE {name} is not one situation")
    return base


def short(name: str, module: str) -> str:
    return name.removeprefix(module + ".")


class Suite:
    def __init__(self, policy: Policy):
        self.policy = policy
        self.exports = policy.exports
        self.module = next(iter(declarations(policy.bundle, "goal"))).rsplit(".", 1)[0]

    def full(self, kind: str, name: str) -> str:
        """The ID of the one declaration that a scenario means."""
        for id in declarations(self.policy.bundle, kind):
            if name in (id, short(id, self.module)):
                return id
        raise Mistake(f"NAME_UNKNOWN {kind} {name}")

    def role(self, name: str) -> str:
        role = name.removeprefix(self.exports["module"] + ".")
        if role not in self.exports["roles"]:
            raise Mistake(f"NAME_UNKNOWN role {name}")
        return role

    def rule(self, name: str) -> str:
        """A rule by its place in the module, or one that every decision has."""
        known = self.policy.bundle["sourceMap"].keys()
        roles = {f"{self.exports['module']}.{r}" for r in self.exports["roles"]}
        for id in (f"{self.module}.{name}", name):
            if id in known | roles:
                return id
        if name.startswith(("platform.", "principal.", "tenant.")):
            return name
        raise Mistake(f"NAME_UNKNOWN rule {name}")

    def group(self, name: str) -> set[str]:
        """What a requirement is called: its declaration, or its place in an action."""
        found: set[str] = set()

        def walk(node: Data) -> None:
            names = {node["id"], node.get("name", node["id"])}
            if name in names | {short(n, self.module) for n in names}:
                found.add(node["id"])
            for child in node.get("of", []):
                walk(child)

        for d in declarations(self.policy.bundle, "action").values():
            for group in d.get("requirements", []):
                walk(group)
        if not found:
            raise Mistake(f"NAME_UNKNOWN requirement {name}")
        return found

    def type(self, base: Data, path: list[str | int]) -> str:
        """The type of what a patch sets, read from the schema and not from the data."""
        text = spelled(path)
        root, *rest = path
        actions = declarations(self.policy.bundle, "action")
        action = actions.get(base.get("action", ""), next(iter(actions.values())))
        goal = declaration(self.policy.bundle, "goal")
        if root in PLAIN:
            ty = PLAIN[str(root)]
        elif root == "history":
            ty = "History"
        elif root == "request":
            ty = goal["input"][1]
        elif root == "candidates":
            ty = f"List<{action['input'][1]}>"
        elif root == "usage" and len(rest) == 1:
            ty, rest = METERS.get(str(rest[0]), "Int64"), []
        elif root == "facts" and rest:
            fact = self.policy.bundle["semantic"]["decls"][
                self.full("fact", str(rest[0]))
            ]
            rest = rest[1:]
            if rest and isinstance(rest[0], int):
                rest = rest[1:]  # One of several observations.
            part, rest = (rest[0], rest[1:]) if rest else ("", [])
            if part == "rows":
                ty = f"List<{fact['returns']}>"
            elif part == "subject":
                ty = fact["input"][1]
            elif part in SEEN:
                ty = SEEN[str(part)]
            else:
                raise Mistake(f"SCENARIO_PATH {text}")
        else:
            raise Mistake(f"SCENARIO_PATH {text}")
        for part in rest:
            ty = expand(ty, self.exports)
            if ty.startswith("Optional<"):
                ty = ty[9:-1]
            if isinstance(part, int) and ty.startswith("List<"):
                ty = ty[5:-1]
            elif ty.startswith("EntityRef<") and part in REFERENCE:
                ty = REFERENCE[str(part)]
            elif part in self.exports["records"].get(ty, {}):
                ty = self.exports["records"][ty][part]
            else:
                raise Mistake(f"SCENARIO_PATH {text}")
        ty = expand(ty, self.exports)
        return expand(ty[9:-1], self.exports) if ty.startswith("Optional<") else ty

    def check(self, base: Data, patch: Data) -> None:
        ty = self.type(base, patch["path"])
        given, value = patch["type"], patch["value"]
        text = spelled(patch["path"])
        if ty in self.exports["enums"]:
            fits = given == "Text" and value in self.exports["enums"][ty]
        elif ty in self.exports["nominalIds"]:
            fits = given == "Text"
        else:
            fits = ty in TYPES and given == ty
        if not fits:
            raise Mistake(f"SCENARIO_TYPE {text} is {ty}, not {given}")

    def run(self, root: Path, test: Data) -> list[str]:
        """What a scenario expected and didn't get."""
        self.full("goal", test["goal"])
        roles = [self.role(r) for r in test["approve"]]
        expected = []
        for a in test["assertions"]:
            kind, name = a["kind"], a["name"]
            target: Any
            if kind == "rule":
                target = self.rule(name)
            elif kind == "approval":
                target = self.role(name)
            elif kind == "requirement":
                target = self.group(name)
            else:
                target = self.full("fact", name)
            expected.append((a, target))
        base = fixture(root, test["fixture"])
        for patch in test["patches"]:
            self.check(base, patch)
        change = [(p["path"], p["value"]) for p in test["patches"]]
        result = settle(self.policy, prepare(self.policy, base, change), roles)
        got = result["decision"]["verdict"]
        failed = []
        if got != test["verdict"]:
            failed.append(
                f"{FILE}:{test['line']}: {test['title']}: "
                f"expected {test['verdict']}, got {told(self.policy, result)}"
            )
        for a, target in expected:
            if said := self.judge(a, target, result):
                failed.append(f"{FILE}:{a['line']}: {test['title']}: {said}")
        return failed

    def pending(self, result: Data) -> set[str]:
        """The roles whose yes is still missing."""
        roles = {
            f"{id}.{a.get('name') or f'approval.{i}'}": a["role"]
            for id, d in declarations(self.policy.bundle, "action").items()
            for i, a in enumerate(d["approval"], 1)
        }
        return {
            roles.get(rule, rule).removeprefix(self.exports["module"] + ".")
            for rule, code in result["decision"]["reasons"]
            if code in ("APPROVAL_REQUIRED", "APPROVAL_EXPIRED")
        }

    def judge(self, a: Data, target: Any, result: Data) -> str | None:
        kind, name = a["kind"], a["name"]
        if kind == "rule":
            rules = [rule for rule, _ in result["decision"]["reasons"]]
            if target in rules:
                return None
            seen = ", ".join(short(r, self.module) for r in rules) or "no rule"
            return f"expected rule {name} to fail, got {seen}"
        if kind == "approval":
            roles = self.pending(result)
            seen = ", ".join(sorted(roles)) or "nobody"
            return (
                None
                if target in roles
                else f"expected to ask {name}, and it asks {seen}"
            )
        if kind == "requirement":
            found = {n["status"] for n in nodes(result) if n["id"] in target}
            if found == {a["is"]}:
                return None
            seen = " and ".join(sorted(found)) or "not evaluated"
            return f"expected requirement {name} to be {a['is']}, got {seen}"
        view = [f for f in result.get("facts", []) if f["fact"] == target]
        asked = [f for f in leaves(result) if f["fact"] == target]
        if kind == "refresh":
            if any(f["action"] == "REFRESH" for f in view + asked):
                return None
            seen = ", ".join(sorted({fact_status(f) for f in view + asked}))
            return f"expected to refresh {name}, got {seen or 'a fact nothing reads'}"
        subjects = {str(f["subject"]) for f in view + asked}
        # What the decision rests on comes first. An unused limit may say otherwise.
        statuses = {fact_status(f) for f in view or asked}
        if len(subjects) > 1 or len(statuses) > 1:
            raise Mistake(
                f"SCENARIO_AMBIGUOUS fact {name} was read more than once, with "
                + ", ".join(sorted(statuses))
            )
        if statuses == {a["is"]}:
            return None
        seen = "".join(statuses) or "not read"
        return f"expected fact {name} to be {a['is']}, got {seen}"


def fact_status(f: Data) -> str:
    return str(f.get("observation", f["status"]))


def nodes(result: Data) -> list[Data]:
    found: list[Data] = []
    waiting = list(result.get("requirements", []))
    while waiting:
        found.append(node := waiting.pop())
        waiting += node.get("of", [])
    return found


def spelled(path: list[str | int]) -> str:
    text = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path)
    return text.removeprefix(".")


def run(root: Path, title: str | None = None) -> tuple[int, list[str]]:
    """How many scenarios ran, and one line for everything that went wrong."""
    tests = parse(root)
    if title is not None:
        tests = [t for t in tests if t["title"] == title]
        if not tests:
            raise ValueError(f"SCENARIO_UNKNOWN No test is called {title}")
    failed: list[str] = []
    with load(root) as policy:
        suite = Suite(policy)
        for test in tests:
            try:
                failed += suite.run(root, test)
            except (ValueError, KeyError, IndexError, TypeError, OSError) as e:
                failed.append(f"{FILE}:{test['line']}: {test['title']}: {e}")
    return len(tests), failed
