"""Decode closed nominal records at the offline evaluator boundary."""

from collections.abc import Callable
from decimal import Decimal, localcontext
from typing import Any
from . import Data, call, compile, closure, directory
from .primitives import expand, valid


def check_value(v: Any, ty: str, ex: Data, tenant: str) -> None:
    ty = expand(ty, ex)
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
    elif ty in ex["nominalIds"]:
        if isinstance(v, str):
            return
    elif ty in ex["enums"]:
        if isinstance(v, str) and v in ex["enums"][ty]:
            return
    elif valid(ty, v):
        return
    raise ValueError(f"TYPE {ty}")


def declarations(bundle: Data, kind: str) -> dict[str, Data]:
    decls = bundle["semantic"]["decls"]
    return {id: d for id, d in decls.items() if d["kind"] == kind}


def declaration(bundle: Data, kind: str) -> Data:
    return next(iter(declarations(bundle, kind).values()))


def connector(bundle: Data, ex: Data, action: str) -> Data:
    """Resolve the action's own locked manifest, including multi-action projects."""
    decls = bundle["semantic"]["decls"]
    module, _, name = action.rpartition(".")
    binding = decls[f"{module}.binding.{name}"]
    manifest = decls[binding["connector"]]["manifest"].rsplit(".", 1)[1]
    found: Data = ex["connectors"][manifest]
    return found


def provider_payload(
    bundle: Data, ex: Data, action: str, proposal: Data, *, tenant: str
) -> Data:
    """Project a typed proposal. Synthetic gateway-only fields need a trusted adapter."""
    from copy import deepcopy

    record = bundle["semantic"]["decls"][action]["input"][1]
    check_value(proposal, record, ex, tenant)
    permitted = connector(bundle, ex, action).get("permittedFields", [])
    if not isinstance(permitted, list) or not all(
        type(k) is str and k in proposal for k in permitted
    ):
        raise ValueError("PAYLOAD_MAPPING")

    def allowed(ty: str, name: str, nested: bool) -> None:
        # A manifest grants only the named top-level fields. An embedded
        # record needs explicit disclosure permission for every child.
        uses = bundle.get("fields", {}).get(ty, {}).get(name, {}).get("uses")
        if (nested or uses is not None) and "disclosure" not in (uses or []):
            raise ValueError(f"FIELD_DISCLOSURE {ty}.{name}")

    def project(ty: str, value: Any) -> Any:
        ty = expand(ty, ex)
        if ty.startswith("Optional<"):
            return None if value is None else project(ty[9:-1], value)
        if ty.startswith("List<"):
            return [project(ty[5:-1], v) for v in value]
        if ty in ex["records"]:
            out = {}
            for name, inner in ex["records"][ty].items():
                allowed(ty, name, True)
                out[name] = project(inner, value[name])
            return out
        return deepcopy(value)

    result = {}
    for name in permitted:
        allowed(record, name, False)
        result[name] = project(ex["records"][record][name], proposal[name])
    return result


def limits(bundle: Data, ex: Data, action: str | None = None) -> dict[str, str]:
    """The lowest limit the policy sets on each meter, for one action or for all."""
    goal = declaration(bundle, "goal")
    owners = [goal, *(a for a in goal["allow"] if action in (None, a["action"]))]
    found: dict[str, str] = {}
    for owner in owners:
        for meter, (_, op, value, *_) in owner["budget"].items():
            if op == "const":
                value = ex["constants"][value.rsplit(".", 1)[1]][1]
            if meter not in found or Decimal(value) < Decimal(found[meter]):
                found[meter] = value
    return found


def starting_usage(bundle: Data, ex: Data, **used: int | str) -> dict[str, str]:
    """Zero for every budget the policy sets, then what has been used so far.

    Call this when an objective starts and keep the result up to date. Leaving a
    meter out of a snapshot blocks the action, because unknown usage isn't zero.
    """
    meters = limits(bundle, ex)
    if unknown := used.keys() - meters.keys():
        raise ValueError(f"USAGE The policy sets no limit on {sorted(unknown)}")
    return dict.fromkeys(meters, "0") | {k: str(v) for k, v in used.items()}


def check_facts(bundle: Data, ex: Data, snapshot: Data) -> None:
    facts = snapshot.get("facts", {})
    known = {id.rsplit(".", 1)[1]: d for id, d in declarations(bundle, "fact").items()}
    if not isinstance(facts, dict) or facts.keys() - known.keys():
        raise ValueError(f"FACTS The policy declares {sorted(known)}")
    for name, found in facts.items():
        parts = dict(
            issuer="Text",
            observed="Instant",
            rows=f"List<{known[name]['returns']}>",
            subject=known[name]["input"][1],
            recorded="Instant",
            validUntil="Instant",
            version="Int64",
            evidence="Text",
        )
        for seen in found if isinstance(found, list) else [found]:
            if (
                not isinstance(seen, dict)
                or not {"issuer", "observed", "rows"} <= seen.keys() <= parts.keys()
            ):
                raise ValueError(
                    f"FACTS {name} needs issuer, observed and rows, and may have "
                    "subject, recorded, validUntil, version and evidence"
                )
            for part, v in seen.items():
                check_value(v, parts[part], ex, snapshot["tenant"])


def check_usage(bundle: Data, snapshot: Data) -> None:
    usage = snapshot.get("usage", {})
    if not isinstance(usage, dict):
        raise ValueError("USAGE")
    owners = [*declarations(bundle, "goal").values()]
    owners += [a for goal in owners for a in goal.get("allow", [])]
    if unknown := usage.keys() - {m for o in owners for m in o["budget"]}:
        raise ValueError(f"USAGE The policy sets no limit on {sorted(unknown)}")
    # Token costs can be fractions of a cent. Money spent can't, and the rest are counts.
    types = dict(inferenceCost="Decimal", spend="USD", liability="USD")
    for meter, v in usage.items():
        if not valid(types.get(meter, "Int64"), v) or v.startswith("-"):
            raise ValueError(f"USAGE {meter}")


def intake(name: str, request: Data, tenant: str) -> Data:
    return trusted_intake(compile(name), closure(directory(name))[0], request, tenant)


def trusted_intake(bundle: Data, ex: Data, request: Data, tenant: str) -> Data:
    goal = declaration(bundle, "goal")
    key = goal["subject"].split(".")[1]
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


def check_candidate(
    candidate: Data, record: str, ex: Data, tenant: str, contract: Data
) -> None:
    """Check one proposal independently of the shared facts and other offers."""
    check_value(candidate, record, ex, tenant)
    with localcontext() as ctx:
        ctx.prec = 80
        for total, parts in contract.get("sums", {}).items():
            values = [Decimal(candidate[k]) for k in parts]
            if min(values) < 0 or sum(values) != Decimal(candidate[total]):
                raise ValueError("AMOUNT_MISMATCH")


def trusted_parameters(bundle: Data, ex: Data, snapshot: Data) -> Data:
    required = set(
        "request subject tenant history candidates instant cutoff trusted principal epoch deadline evidence".split()
    )
    optional = set(
        "actor delegation action guardMissing spendCap facts usage coverage remaining receipt issuer observed approvals closed missingPolicy conflict paused prohibited unentitled ambiguous incomplete exhausted stepLimit".split()
    )
    # The compatibility pilot accepts extra catalog fields. TODO: let packages
    # declare snapshot extensions instead of matching the module name.
    pilot = ex["module"] == "market.pilot"
    if pilot:
        optional.update(["vendor", "query", "search", "admission"])
    if not required <= snapshot.keys() or snapshot.keys() - required - optional:
        raise ValueError("SNAPSHOT_FIELDS")
    goal = declaration(bundle, "goal")
    action = next(iter(declarations(bundle, "action").values()))
    if "action" in snapshot:
        action = bundle["semantic"]["decls"].get(snapshot["action"], {})
        if action.get("kind") != "action":
            raise ValueError("NOT_ALLOWED")
    elif len(declarations(bundle, "action")) > 1:
        raise ValueError("ACTION_REQUIRED Name the action in the snapshot")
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
        if k in snapshot:
            check_value(snapshot[k], "Instant", ex, tenant)
    check_value(snapshot["request"], goal["input"][1], ex, tenant)
    if snapshot["subject"] != snapshot["request"][goal["subject"].split(".")[1]]:
        raise ValueError("SUBJECT")
    check_value(snapshot["history"], "History", ex, tenant)
    record = action["input"][1]
    if not isinstance(snapshot["candidates"], list):
        raise ValueError(f"TYPE List<{record}>")
    action_id = snapshot.get("action") or next(iter(declarations(bundle, "action")))
    contract = connector(bundle, ex, action_id)
    for candidate in snapshot["candidates"]:
        check_candidate(candidate, record, ex, tenant, contract)
    if snapshot.get("receipt") is not None:
        check_value(snapshot["receipt"], action["observes"][1], ex, tenant)
    if not isinstance(snapshot.get("approvals", []), list):
        raise ValueError("APPROVAL_FIELDS")
    for a in snapshot.get("approvals", []):
        if not isinstance(a, dict):
            raise ValueError("APPROVAL_FIELDS")
        extra = {"person", "rule", "answerId"} if "person" in a else set()
        if set(a) != extra | {
            "role",
            "issued",
            "fingerprint",
            "declined",
            "revoked",
            "used",
        } or not all(type(a[k]) is bool for k in ["used", "declined", "revoked"]):
            raise ValueError("APPROVAL_FIELDS")
        check_value(a["issued"], "Instant", ex, tenant)
    check_facts(bundle, ex, snapshot)
    check_usage(bundle, snapshot)
    snapshot = {**snapshot, "evidence": sorted(set(snapshot["evidence"]))}
    if pilot:
        from . import decode
        from .registry import fixture

        check_value(snapshot["query"], "SearchQuery", ex, tenant)
        if "vendor" in snapshot:
            check_value(snapshot["vendor"], "VendorRecord", ex, tenant)
        check_value(snapshot["admission"], "Instant", ex, tenant)
        records = decode(fixture(directory("inquiry"), "world.json"))["records"]
        item = records.get(snapshot["request"]["region"], {})
        snapshot["selection"] = {k: item.get(k) for k in ("candidate", "offer")}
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
    bundle: Data,
    ex: Data,
    decision: str,
    state: Data,
    *,
    instant: str,
    tenant: str,
    call: Callable[..., Data] = call,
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
        tenant=tenant,
    )


def resolve(
    mention: str, catalog: list[Data], tenant: str, complete: bool = True
) -> Data:
    return call(
        "resolve", mention=mention, catalog=catalog, tenant=tenant, complete=complete
    )
