"""Decode closed nominal records at the offline evaluator boundary."""

import re
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Any
from . import Data, call, compile, closure, directory


def check_value(v: Any, ty: str, ex: Data, tenant: str) -> None:
    if ty in ex["aliases"]:
        ty = ex["aliases"][ty]
    if ty.startswith("Optional<"):
        if v is not None:
            check_value(v, ty[9:-1], ex, tenant)
        return
    if ty.startswith("List<") and isinstance(v, list):
        for item in v:
            check_value(item, ty[5:-1], ex, tenant)
        return
    if ty.startswith("EntityRef<"):
        if (
            isinstance(v, dict)
            and set(v) == {"id", "tenant", "catalog", "type"}
            and v["type"] == ty[10:-1]
            and v["tenant"] == tenant
            and all(isinstance(a, str) and a for a in v.values())
        ):
            return
    elif ty in ex["records"]:
        fields = ex["records"][ty]
        if not isinstance(v, dict) or set(v) != set(fields):
            raise ValueError(f"CLOSED_RECORD {ty}")
        for key, field in fields.items():
            check_value(v[key], field, ex, tenant)
        return
    elif ty == "Bool" and type(v) is bool:
        return
    elif isinstance(v, str):
        if ty == "Text" or ty in ex["nominalIds"] or v in ex["enums"].get(ty, []):
            return
        if ty == "Instant" and re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", v
        ):
            datetime.fromisoformat(v)
            return
        if (
            ty in {"Int64", "Decimal", "USD", "Duration"}
            and re.fullmatch(r"-?(0|[1-9]\d*)(\.\d{0,17}[1-9])?", v, re.ASCII)
            and v != "-0"
        ):
            if (
                ty in {"Int64", "Duration"}
                and "." not in v
                and -(2**63) <= int(v) < 2**63
            ):
                return
            if ty in {"Decimal", "USD"} and len(Decimal(v).as_tuple().digits) <= 38:
                return
    raise ValueError(f"TYPE {ty}")


def declaration(bundle: Data, kind: str) -> Data:
    return next(d for d in bundle["semantic"]["decls"].values() if d["kind"] == kind)


def intake(name: str, request: Data, tenant: str) -> Data:
    bundle = compile(name)
    goal = declaration(bundle, "goal")
    key = goal["subject"].split(".")[1]
    ex, _ = closure(directory(name))
    if set(request) - ex["records"][goal["input"][1]].keys():
        raise ValueError("PRIVILEGED_INPUT")
    if not request.get(key):
        return {"verdict": "NEEDS_CLARIFICATION"}
    check_value(request, goal["input"][1], ex, tenant)
    return {"verdict": "ALLOW", "subject": request[key]}


def parameters(name: str, snapshot: Data) -> Data:
    bundle = compile(name)
    ex, _ = closure(directory(name))
    return trusted_parameters(bundle, ex, snapshot)


def trusted_parameters(bundle: Data, ex: Data, snapshot: Data) -> Data:
    required = set(
        "request subject tenant history candidates instant cutoff observed trusted principal epoch deadline evidence".split()
    )
    optional = set(
        "action guardMissing spendCap current coverage remaining receipt issuer approval closed missingPolicy conflict paused prohibited unentitled ambiguous incomplete exhausted stepLimit".split()
    )
    # The compatibility pilot accepts extra catalog fields. TODO: let packages
    # declare snapshot extensions instead of matching the module name.
    pilot = ex["module"] == "market.pilot"
    if pilot:
        optional.update(["vendor", "query", "search", "admission"])
    if not required <= snapshot.keys() or snapshot.keys() - required - optional:
        raise ValueError("SNAPSHOT_FIELDS")
    goal = declaration(bundle, "goal")
    action = declaration(bundle, "action")
    if "action" in snapshot:
        action = bundle["semantic"]["decls"].get(snapshot["action"], {})
        if action.get("kind") != "action":
            raise ValueError("NOT_ALLOWED")
    tenant = snapshot["tenant"]
    for flag in "guardMissing closed missingPolicy conflict paused prohibited unentitled ambiguous incomplete exhausted trusted search".split():
        if flag in snapshot and type(snapshot[flag]) is not bool:
            raise ValueError("FLAG")
    if "stepLimit" in snapshot and (
        type(snapshot["stepLimit"]) is not int or snapshot["stepLimit"] < 0
    ):
        raise ValueError("STEP_LIMIT")
    if "spendCap" in snapshot:
        check_value(snapshot["spendCap"], "USD", ex, tenant)
    if "remaining" in snapshot and not isinstance(snapshot["remaining"], dict):
        raise ValueError("BUDGET")
    if not isinstance(snapshot["evidence"], list) or not all(
        isinstance(e, str) for e in snapshot["evidence"]
    ):
        raise ValueError("EVIDENCE")
    if "coverage" in snapshot:
        q = snapshot["coverage"]
        fields = set("issuer tenant subject scope version".split())
        if (
            set(q) != fields | {"instant", "cutoff", "facts", "maxAge"}
            or not isinstance(q["facts"], list)
            or len(q["facts"]) > 1024
        ):
            raise ValueError("COVERAGE")
        for cell in q["facts"]:
            if (
                set(cell)
                != fields | {"value", "recorded", "observed", "complete", "retracted"}
                or type(cell["value"]) is not bool
            ):
                raise ValueError("FACT")
    for k in ("instant", "cutoff", "observed", "deadline"):
        check_value(snapshot[k], "Instant", ex, tenant)
    check_value(snapshot["request"], goal["input"][1], ex, tenant)
    if snapshot["subject"] != snapshot["request"][goal["subject"].split(".")[1]]:
        raise ValueError("SUBJECT")
    check_value(snapshot["history"], "History", ex, tenant)
    check_value(snapshot["candidates"], "List<" + action["input"][1] + ">", ex, tenant)
    # Verify arithmetic declared by the catalog before ranking, even if a
    # proposal contains a plausible but incorrect delivered total.
    contract = next(iter(ex["connectors"].values()))
    for candidate in snapshot["candidates"]:
        with localcontext() as ctx:
            ctx.prec = 80
            for total, parts in contract.get("sums", {}).items():
                values = [Decimal(candidate[k]) for k in parts]
                if min(values) < 0 or sum(values) != Decimal(candidate[total]):
                    raise ValueError("AMOUNT_MISMATCH")
    if snapshot.get("receipt") is not None:
        check_value(snapshot["receipt"], action["observes"][1], ex, tenant)
    if "approval" in snapshot:
        a = snapshot["approval"]
        if set(a) != {
            "role",
            "issued",
            "fingerprint",
            "declined",
            "revoked",
            "used",
        } or not all(type(a[k]) is bool for k in ["used", "declined", "revoked"]):
            raise ValueError("APPROVAL_FIELDS")
        check_value(a["issued"], "Instant", ex, tenant)
    snapshot = {**snapshot, "evidence": sorted(set(snapshot["evidence"]))}
    if pilot:
        from . import decode
        from .registry import fixture

        check_value(snapshot["query"], "SearchQuery", ex, tenant)
        check_value(snapshot["current"], "OfferSnapshot", ex, tenant)
        if "vendor" in snapshot:
            check_value(snapshot["vendor"], "VendorRecord", ex, tenant)
        check_value(snapshot["admission"], "Instant", ex, tenant)
        records = decode(fixture(directory("inquiry"), "world.json"))["records"]
        item = records.get(snapshot["request"]["region"], {})
        snapshot["selection"] = {k: item.get(k) for k in ("candidate", "offer")}
    elif "current" in snapshot:
        check_value(snapshot["current"], "List<" + action["input"][1] + ">", ex, tenant)
    return dict(snapshot=snapshot, program=bundle["semantic"], exports=ex)


def evaluate(name: str, snapshot: Data) -> Data:
    return call("evaluate", **parameters(name, snapshot))


def authorize(name: str, snapshot: Data) -> Data:
    return call("authorize", **parameters(name, snapshot))["decision"]


def verify(name: str, snapshot: Data) -> Data:
    return call("verify", **parameters(name, snapshot))


def decide(name: str, decision: str, state: Data, *, instant: str, tenant: str) -> Data:
    """Choose an outcome. This plans the next step and authorizes nothing."""
    bundle = compile(name)
    ex, _ = closure(directory(name))
    return trusted_decide(bundle, ex, decision, state, instant=instant, tenant=tenant)


def trusted_decide(
    bundle: Data, ex: Data, decision: str, state: Data, *, instant: str, tenant: str
) -> Data:
    found = [
        (id, d)
        for id, d in bundle["semantic"]["decls"].items()
        if d["kind"] == "decision" and decision in (id, id.rsplit(".", 1)[1])
    ]
    if len(found) != 1:
        raise ValueError("NAME_UNKNOWN decision")
    id, table = found[0]
    check_value(state, table["input"][1], ex, tenant)
    check_value(instant, "Instant", ex, tenant)
    return call(
        "decide",
        program=bundle["semantic"],
        exports=ex,
        decision=id,
        input=state,
        instant=instant,
    )


def resolve(
    mention: str, catalog: list[Data], tenant: str, complete: bool = True
) -> Data:
    return call(
        "resolve", mention=mention, catalog=catalog, tenant=tenant, complete=complete
    )
