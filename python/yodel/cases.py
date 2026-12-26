"""Run the cases a project keeps beside its policy. They are data, not programs."""

import copy
from pathlib import Path
from typing import Any

from . import Data, decode, read
from .facts import leaves, title
from .policy import Policy, load
from .snapshot import declarations

FIELDS = {"name", "change", "approve", "expect", "rule", "mentions"}


Steps = list[str | int]


def place(data: Any, path: Steps, value: Any) -> None:
    """Set one value that is already there."""
    *parents, last = path
    for key in parents:
        data = data[int(key) if isinstance(data, list) else key]
    if isinstance(data, list):
        data[int(last)] = value
    elif last in data:
        data[last] = value
    else:
        raise ValueError(f"CASE_PATH Nothing is called {'.'.join(map(str, path))}")


def prepare(policy: Policy, base: Data, change: list[tuple[Steps, Any]]) -> Data:
    """Fill in facts that agree with the proposals and usage that starts at zero.

    Each change is a path, such as `["candidates", 0, "total"]`, and its new value.
    """
    base = copy.deepcopy(base)
    given = set(base)
    for path, value in change:
        if path[0] in given:
            place(base, path, value)
    input = declarations(policy.bundle, "action")
    proposal = {a["input"][1] for a in input.values()}
    base.setdefault("usage", policy.usage())
    base.setdefault(
        "facts",
        {
            id.rsplit(".", 1)[1]: policy.fact(
                id.rsplit(".", 1)[1],
                copy.deepcopy(base["candidates"]),
                at=base["now"],
            )
            for id, fact in declarations(policy.bundle, "fact").items()
            if fact["returns"] in proposal
        },
    )
    for path, value in change:
        if path[0] not in given:
            place(base, path, value)
    return policy.snapshot(**base)


def settle(policy: Policy, snapshot: Data, roles: list[str]) -> Data:
    """The decision, or the one after each of these roles says yes to it."""
    result = policy.evaluate(snapshot)
    if not roles:
        return result
    approvals = [policy.approval(result, r, at=snapshot["instant"]) for r in roles]
    return policy.evaluate(dict(snapshot, approvals=approvals))


def prefix(policy: Policy) -> str:
    return next(iter(declarations(policy.bundle, "goal"))).rsplit(".", 1)[0] + "."


def told(policy: Policy, result: Data) -> str:
    """The verdict, the rules behind it and the facts that need something done."""
    decision = result["decision"]
    because = ", ".join(
        f"{rule.removeprefix(prefix(policy))} {code}"
        for rule, code in decision["reasons"]
    )
    return (
        decision["verdict"]
        + (f" from {because}" if because else "")
        + "".join(
            f"\n    {title(f)}: {f['status']}"
            for f in result.get("facts", [])
            if f["action"]
        )
        + "".join(
            f"\n    {title(f)}: {f['observation']}"
            for f in leaves(result)
            if f["action"]
        )
    )


def check(policy: Policy, base: Data, case: Data) -> str | None:
    """The reason a case fails, or None if it passes."""
    if not {"name", "expect"} <= case.keys() <= FIELDS:
        raise ValueError(f"CASE_FIELDS A case takes {sorted(FIELDS)}")
    change: list[tuple[Steps, Any]] = [
        ([*path.split(".")], value) for path, value in case.get("change", {}).items()
    ]
    result = settle(policy, prepare(policy, base, change), case.get("approve", []))
    decision = result["decision"]
    rules = [rule.removeprefix(prefix(policy)) for rule, _ in decision["reasons"]]
    mentioned = [mention.rsplit(".", 1)[1] for _, mention in result.get("mentions", [])]
    passed = decision["verdict"] == case["expect"] and case.get("rule") in (
        None,
        *rules,
    )
    if passed and sorted(case.get("mentions", mentioned)) != sorted(mentioned):
        return (
            f"{case['name']}: expected to mention {case['mentions']}, got {mentioned}"
        )
    if passed:
        return None
    wanted = case["expect"] + (f" from {case['rule']}" if "rule" in case else "")
    return f"{case['name']}: expected {wanted}, got {told(policy, result)}"


def bare(root: Path) -> bool:
    """Whether cases.json holds a starting situation and leaves the cases out."""
    data = decode(read(root, "cases.json"))
    return isinstance(data, dict) and set(data) == {"base"}


def run(root: Path) -> Data:
    data = decode(read(root, "cases.json"))
    if set(data) != {"base", "cases"} or not data["cases"]:
        raise ValueError("CASES cases.json needs a base and at least one case")
    with load(root) as policy:
        found = [check(policy, data["base"], case) for case in data["cases"]]
    failed = [f for f in found if f]
    if failed:
        raise ValueError(
            f"{len(failed)} of {len(found)} cases failed\n  " + "\n  ".join(failed)
        )
    return dict(passed=len(found), digest=policy.digest)
