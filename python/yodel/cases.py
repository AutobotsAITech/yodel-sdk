"""Run the cases a project keeps beside its policy. They are data, not programs."""

import copy
from pathlib import Path
from typing import Any

from . import Data, decode, read
from .facts import title
from .policy import Policy, load
from .snapshot import declaration, declarations

FIELDS = {"name", "change", "approve", "expect", "rule", "mentions"}


def put(data: Any, path: str, value: Any) -> None:
    """Set one existing value, such as `candidates.0.total`."""
    *parents, last = path.split(".")
    for key in parents:
        data = data[int(key) if isinstance(data, list) else key]
    if isinstance(data, list):
        data[int(last)] = value
    elif last in data:
        data[last] = value
    else:
        raise ValueError(f"CASE_PATH Nothing is called {path}")


def prepare(policy: Policy, base: Data, change: Data) -> Data:
    """Fill in facts that agree with the proposals and usage that starts at zero."""
    base = copy.deepcopy(base)
    first = {k: v for k, v in change.items() if k.split(".")[0] in base}
    for path, value in first.items():
        put(base, path, value)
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
    for path in change.keys() - first.keys():
        put(base, path, change[path])
    return policy.snapshot(**base)


def check(policy: Policy, base: Data, case: Data) -> str | None:
    """The reason a case fails, or None if it passes."""
    if not {"name", "expect"} <= case.keys() <= FIELDS:
        raise ValueError(f"CASE_FIELDS A case takes {sorted(FIELDS)}")
    snapshot = prepare(policy, base, case.get("change", {}))
    result = policy.evaluate(snapshot)
    if case.get("approve"):
        snapshot["approvals"] = [
            policy.approval(result, role, at=snapshot["instant"])
            for role in case["approve"]
        ]
        result = policy.evaluate(snapshot)
    decision = result["decision"]
    module = policy.bundle["semantic"]["decls"]
    goal = next(
        id for id, d in module.items() if d is declaration(policy.bundle, "goal")
    )
    prefix = goal.rsplit(".", 1)[0] + "."
    rules = [rule.removeprefix(prefix) for rule, _ in decision["reasons"]]
    told = [mention.rsplit(".", 1)[1] for _, mention in result.get("mentions", [])]
    passed = decision["verdict"] == case["expect"] and case.get("rule") in (
        None,
        *rules,
    )
    if passed and sorted(case.get("mentions", told)) != sorted(told):
        return f"{case['name']}: expected to mention {case['mentions']}, got {told}"
    if passed:
        return None
    because = ", ".join(
        f"{r} {code}" for r, (_, code) in zip(rules, decision["reasons"])
    )
    wanted = case["expect"] + (f" from {case['rule']}" if "rule" in case else "")
    return (
        f"{case['name']}: expected {wanted}, got {decision['verdict']}"
        + (f" from {because}" if because else "")
        + "".join(
            f"\n    {title(f)}: {f['status']}"
            for f in result.get("facts", [])
            if f["action"]
        )
    )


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
