"""Uses of record field descriptions. Everything here reads a compiled bundle."""

from decimal import Decimal
from datetime import datetime, timedelta
from typing import Any, Iterator
from . import Data, call
from .primitives import TYPES, expand


def fields(bundle: Data) -> Data:
    result: Data = bundle.get("fields", {})
    return result


def visible(field: Data) -> bool:
    """Whether a model may see this field at all."""
    return "model" in field.get("uses", ())


def model_fields(**records: list[str]) -> Data:
    """Explicit projection for a standalone Agent turn without a policy."""
    return {
        "fields": {
            name: {f: {"uses": ["model"]} for f in names}
            for name, names in records.items()
        }
    }


def model_view(
    bundle: Data, exports: Data, record: str, value: Data, *, tenant: str
) -> Data:
    """Project a closed, tenant-checked value using the same rules as the schema."""
    return record_view(bundle, exports, record, value, tenant=tenant, audience="model")


def record_view(
    bundle: Data, exports: Data, record: str, value: Data, *, tenant: str, audience: str
) -> Data:
    """Filter a closed record for one destination. Internal permissions never suffice."""
    if audience not in ("model", "reviewer", "log", "export"):
        raise ValueError("AUDIENCE")
    from .snapshot import check_value
    from copy import deepcopy

    check_value(value, record, exports, tenant)
    known = fields(bundle)

    def project(ty: str, raw: Any) -> Any:
        ty = expand(ty, exports)
        if ty.startswith("Optional<"):
            return None if raw is None else project(ty[9:-1], raw)
        if ty.startswith("List<"):
            return [project(ty[5:-1], v) for v in raw]
        if ty in exports["records"]:
            return {
                name: project(inner, raw[name])
                for name, inner in exports["records"][ty].items()
                if audience in known.get(ty, {}).get(name, {}).get("uses", ())
            }
        return deepcopy(raw)

    if record not in exports["records"]:
        raise ValueError("RECORD")
    result: Data = project(record, value)
    return result


def documentation(bundle: Data) -> str:
    out = []
    for record, entries in fields(bundle).items():
        out += [f"## {record}", "", "| Field | Type | Meaning |", "| --- | --- | --- |"]
        for name, f in entries.items():
            notes = [f.get("description", "").rstrip(".")]
            for key, label in [
                ("unit", "Unit"),
                ("unchecked", "No rule reads it"),
            ]:
                if key in f:
                    notes.append(f"{label}: {f[key]}".rstrip("."))
            for key, label in [
                ("uses", "Uses"),
                ("example", "Examples"),
                ("counterexample", "Counterexamples"),
            ]:
                if key in f:
                    notes.append(f"{label}: " + ", ".join(map(text, f[key])))
            meaning = ". ".join(n for n in notes if n)
            row = [name, f["type"], meaning + "." if meaning else ""]
            cells = (c.replace("|", "\\|").replace("\n", " ") for c in row)
            out.append("| " + " | ".join(cells) + " |")
        out.append("")
    return "\n".join(out)


def text(value: Any) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def completions(bundle: Data, exports: Data, prefix: str = "") -> list[Data]:
    described = fields(bundle)
    found = [
        dict(
            label=f"{record}.{name}",
            kind="field",
            type=ty,
            detail=described.get(record, {}).get(name, {}).get("description", ""),
        )
        for record, entries in exports["records"].items()
        for name, ty in entries.items()
    ]
    found += [
        dict(label=f"{enum}.{member}", kind="member", type=enum, detail="")
        for enum, members in exports["enums"].items()
        for member in members
    ]
    found += [
        dict(label=name, kind="constant", type=ty, detail=text(value))
        for name, (ty, value) in exports["constants"].items()
    ]
    found += [
        dict(
            label=name, kind="function", type=f["returns"], detail=", ".join(f["args"])
        )
        for name, f in exports["functions"].items()
    ]
    found += [
        dict(label=name, kind="standard", type="", detail=detail)
        for name, detail in call("builtins")["builtins"]
    ]
    return sorted(
        (c for c in found if c["label"].startswith(prefix)), key=lambda c: c["label"]
    )


def model_context(bundle: Data, exports: Data, record: str) -> Data:
    """JSON Schema for one record, without the fields a model may not see."""

    def typed(ty: str) -> Data:
        ty = expand(ty, exports)
        if ty.startswith("Optional<"):
            return dict(anyOf=[typed(ty[9:-1]), dict(type="null")])
        if ty.startswith("List<"):
            return dict(type="array", items=typed(ty[5:-1]))
        if ty in exports["records"]:
            return model_context(bundle, exports, ty)
        if ty in exports["enums"]:
            return dict(enum=exports["enums"][ty])
        if ty.startswith("EntityRef<"):
            return dict(type="object", title=ty[10:-1])
        return dict(TYPES[ty if ty in TYPES else "Text"]["schema"])

    described = fields(bundle).get(record, {})
    properties = {}
    for name, ty in exports["records"][record].items():
        f = described.get(name, {})
        if not visible(f):
            continue
        notes = [f.get("description", "").rstrip(".")]
        if "unit" in f:
            notes.append(f"Unit: {f['unit']}")
        if "counterexample" in f:
            notes.append("Not " + " or ".join(map(text, f["counterexample"])))
        schema = typed(ty)
        if any(notes):
            schema["description"] = ". ".join(n for n in notes if n) + "."
        if "example" in f:
            schema["examples"] = f["example"]
        properties[name] = schema
    return dict(
        type="object",
        title=record,
        properties=properties,
        required=list(properties),
        additionalProperties=False,
    )


def neighbours(ty: str, value: str) -> list[str]:
    if ty == "Instant":
        at = datetime.fromisoformat(value)
        near = [at + timedelta(milliseconds=n) for n in (-1, 0, 1)]
        return [
            t.isoformat(timespec="milliseconds").replace("+00:00", "Z") for t in near
        ]
    step = Decimal(1 if ty in ("Int64", "Duration") else "0.01")
    if ty not in ("Int64", "Duration", "USD", "Decimal"):
        return []
    out = []
    for n in (-step, Decimal(0), step):
        wire = format(Decimal(value) + n, "f")
        out.append(wire.rstrip("0").rstrip(".") if "." in wire else wire)
    return out


def cases(bundle: Data, exports: Data) -> list[Data]:
    """Field values worth testing: documented ones and both sides of each limit."""
    out = [
        dict(record=record, field=name, value=value, reason=reason, rule=None)
        for record, entries in fields(bundle).items()
        for name, f in entries.items()
        for reason in ("example", "counterexample")
        for value in f.get(reason, [])
    ]

    def walk(e: Any, scope: Data, rule: str) -> Iterator[Data]:
        if not isinstance(e, list):
            return
        if len(e) == 4 and e[1] in ("==", "!=", "<", "<=", ">", ">="):
            for a, b in ((e[2], e[3]), (e[3], e[2])):
                if a[1] == "path" and b[1] == "const":
                    name = b[2].removeprefix(exports["module"] + ".")
                    if name in exports["constants"]:
                        b = [b[0], "lit", exports["constants"][name][1]]
                parts = a[2].split(".") if a[1] == "path" else []
                if len(parts) == 2 and parts[0] in scope and b[1] == "lit":
                    for value in neighbours(a[0], str(b[2])):
                        yield dict(
                            record=scope[parts[0]],
                            field=parts[1],
                            value=value,
                            reason="boundary",
                            rule=rule,
                        )
        for x in e:
            yield from walk(x, scope, rule)

    decls = bundle["semantic"]["decls"]
    for id, d in decls.items():
        scope = {b[0]: b[1] for b in (d.get("input"), d.get("observes")) if b}
        groups = [(scope, d)]
        for a in d.get("allow", []):
            target = decls.get(a["action"])
            if target and a["alias"]:
                groups.append((scope | {a["alias"]: target["input"][1]}, a))
        for names, owner in groups:
            for key in ("require", "prefer", "confirm", "rules"):
                for row in owner.get(key, []):
                    out += walk(row[1], names, row[0])
            if owner["kind"] == "action" if "kind" in owner else False:
                for n, a in enumerate(owner["approval"], 1):
                    out += walk(
                        a["when"], names, f"{id}.{a.get('name') or f'approval.{n}'}"
                    )
    unique: list[Data] = []
    for case in out:
        if case not in unique:
            unique.append(case)
    return unique
