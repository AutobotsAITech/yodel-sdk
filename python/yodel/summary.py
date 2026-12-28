"""Human review of the compiled policy and its bound connectors."""

from pathlib import Path
from . import Data, call, decode, read, review
from .policy import sources
from .restrictions import Restrictions
from .snapshot import connector, declarations
from .describe import model_context


def expand(path: str | Path) -> str:
    """Return ordinary DSL, after checking the template and its manifest."""
    found = sources(path)
    call("compile", **found)
    text: str = call("expand", source=found["source"])["source"]
    return text


def summary(path: str | Path, *, restrictions: Restrictions | None = None) -> str:
    found = sources(path)
    if restrictions is not None:
        found["restrictions"] = restrictions.checked(found)
    bundle = call("compile", **found)
    ex = found["exports"]
    sources_by_name = found.get("includes", {}) | found.get("restrictions", {})
    side = review.Side(bundle, found["source"], ex, sources_by_name)
    ((goal_id, goal),) = declarations(bundle, "goal").items()
    lines = [f"Goal · {goal_id}", f"Subject · {goal['subject']}"]

    def names(items: list[str]) -> str:
        return ", ".join(items) or "none"

    def value(expr: list) -> str:
        if expr[1] == "lit":
            return review.shown(expr[0], expr[2])
        if expr[1] == "const":
            return review.shown(*ex["constants"][expr[2].rsplit(".", 1)[-1]])
        return str(expr[2])

    template = call("expand", source=found["source"])["template"]
    root = Path(path).resolve()
    if root.is_file():
        root = root.parent
    references: dict[str, list[str]] = {}
    suite = root / "cases.json"
    if suite.is_file():
        data = decode(read(root, suite.name))
        if isinstance(data, dict) and "base" in data:
            for i, case in enumerate(data.get("cases", [])):
                if isinstance(case, dict) and "expect" in case:
                    name = case.get("rule", "")
                    references.setdefault(name, []).append(f"#{i + 1} {case['expect']}")

    def location(rule: str) -> str:
        span = side.spans.get(rule)
        result = rule
        if span:
            name = span.get("file", found["file"])
            raw = side.includes.get(name, side.source)
            line = 1 + raw[: int(span["start"])].count(b"\n")
            result = f"{'expanded' if template else name}:{line} · {rule}"
        cases = references.get(rule.removeprefix(found["module"] + "."))
        if cases:
            result += " · cases.json " + names(cases)
        return result

    def freshness(expr: list, proposal: str) -> None:
        if len(expr) == 4 and expr[1] == "call" and expr[2] == "builtin.fresh":
            fact, limit = expr[3]
            declared = side.decls[fact[2]]
            match = (
                "exact proposal match"
                if proposal == declared["returns"]
                else "keyed row"
            )
            lines.append(f"    {fact[2]} · {match}, younger than {value(limit)}")
        for child in expr:
            if isinstance(child, list):
                freshness(child, proposal)

    def rules(owner: Data, proposal: str = "") -> None:
        for key in ("require", "prefer", "confirm"):
            for rule, expr in owner.get(key, []):
                text = side.text(rule)
                if text.startswith("goal ") and key == "confirm":
                    text = "confirm history.verified (default)"
                if text:
                    lines.append(f"  {text}  [{location(rule)}]")
                freshness(expr, proposal)
        for meter, limit in owner.get("budget", {}).items():
            lines.append(f"  Limit · {meter} {value(limit)}")

    outcomes = ex["outcomes"]
    outcome: Data = outcomes[min(outcomes)] if outcomes else {}
    if template:
        order = side.decls[f"{found['module']}.PlaceOrder"]
        approval = order["approval"][0]
        threshold = value(approval["when"][3])
        maximum = value(goal["budget"]["spend"])
        delivery = value(goal["allow"][0]["prefer"][0][1][3])
        role = approval["role"].rsplit(".", 1)[-1]
        ties = " then ".join(outcome.get("order", [])) or "canonical proposal order"
        lines.extend(
            [
                "",
                "Buy one requested item. Place at most one order.",
                "Source · " + found["file"] + " · SingleItemPurchase version 1",
                f"Spend up to {threshold} without asking. Ask {role} above {threshold}. Never exceed {maximum}.",
                f"Prefer delivery within {delivery}. Break ties by {ties}.",
                "Match a catalog quote younger than 15m.",
                "Approval covers the exact offer once for 30m. Suppress duplicates for 24h.",
                "Require shop acceptance for this request and item at the exact charge.",
                "Shop receives item and quantity. The receipt does not independently prove quantity.",
                "Host duty · If the result is unknown, reconcile the original operation before retrying.",
            ]
        )
    if references:
        lines.append("Case expectations · cases.json " + names(references.get("", [])))
        lines.append(
            "Fixtures can derive matching facts from proposals. Run yodel test to check expectations."
        )
    lines.append(
        "Filter by requirements and budgets, rank, then check consent on the winner."
    )
    lines.extend(["", "Rules applying to every action"])
    rules(goal)
    for name in side.parameters:
        lines.append(f"  Parameter · {side.definition(name)}")
    for allowed in goal["allow"]:
        action_id = allowed["action"]
        action = side.decls.get(action_id, {})
        lines.extend(["", f"Action · {action_id}"])
        rules(allowed, action["input"][1] if action.get("kind") == "action" else "")
        if action.get("kind") != "action":
            lines.append("  Workflow read")
            continue
        manifest = connector(bundle, ex, action_id)
        record = action["input"][1]
        schema = model_context(bundle, ex, record)
        lines += [
            f"  Effects · {names(action['effect'])}",
            f"  Connector · {manifest['profile']} / {manifest.get('mode', 'unspecified')}",
            f"  Provider fields · {names(manifest.get('permittedFields', []))}",
            f"  Model fields on {record} · {names(list(schema['properties']))}",
            f"  Required capabilities · {names(action['requires'])}",
            f"  Unknown outcome · {action['execution']['onUnknown']}",
        ]
        unmarked = [
            field
            for field in ex["records"][record]
            if not side.fields.get(record, {}).get(field, {}).get("uses")
        ]
        if unmarked:
            lines.append(f"  No local uses on {record} · {names(unmarked)}")
        rules(action, record)
        for i, approval in enumerate(action["approval"], 1):
            key = review.approval(action_id, i, approval)
            freshness(approval["when"], record)
            lines.append(
                f"  {side.text(key) or key} · one use, covers {names(approval['bind'])} [{location(key)}]"
            )
        if not action["approval"] and "write" in action["effect"]:
            lines.append(
                "  No approval rule · "
                + side.unasked.get(action_id, "no reason supplied")
            )
        for claim in action["acquire"]:
            lines.append(f"  Claim · {side.text(claim[2])}")
        for _, expr in action["confirm"]:
            if expr[1] == "call":
                lines.append(f"  Proof · {expr[2]}")
    for kind in ("fact", "evidence", "plan", "strategy"):
        for key in declarations(bundle, kind):
            lines.append(f"\n{side.text(key)} [{location(key)}]")
    if not template and outcome.get("order"):
        lines.append("Tie order after preferences · " + names(outcome["order"]))
    lines.append(
        "First differing preference wins. Application.choose may select another passing offer."
    )
    lines.extend(
        [
            "",
            "Host duties · Authenticate identity and grants, enforce projections, recheck before dispatch and verify provider receipts.",
        ]
    )
    for warning in bundle["checks"]:
        if warning["result"] == "WARNING":
            lines.append(
                f"Warning · {warning['code']} {warning['rule']} {warning['detail']}"
            )
    lines.append(f"Lock · {bundle['lockDigest']}")
    lines.append(f"Policy · {bundle['semanticDigest']}")
    return "\n".join(lines)
