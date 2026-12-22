"""What a value of each primitive type looks like when it crosses a boundary.

`schemas/primitives.json` defines the types. The Rust core reads the same file.
"""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from . import ROOT, Data, decode, read

TYPES: Data = decode(read(ROOT / "schemas", "primitives.json"))


def expand(ty: str, ex: Data, depth: int = 0) -> str:
    """The type a name stands for, without its package prefix or any alias."""
    if depth >= 24:
        raise ValueError("TYPE_CYCLE")
    name = ty.removeprefix(ex["module"] + ".")
    base, generic, arg = name.partition("<")
    if generic and base != "EntityRef":
        return f"{base}<{expand(arg[:-1], ex, depth + 1)}>"
    if name in ex["aliases"]:
        return expand(ex["aliases"][name], ex, depth + 1)
    return name


def valid(ty: str, v: Any) -> bool:
    """Whether this is the one accepted spelling of a value of a primitive type."""
    if ty not in TYPES:
        return False
    rules = TYPES[ty]
    if rules["schema"]["type"] == "boolean":
        return type(v) is bool
    if not isinstance(v, str):
        return False
    # fullmatch, because `$` also matches before a final newline.
    if not re.fullmatch(rules["schema"].get("pattern", "(?s:.*)"), v):
        return False
    if "range" in rules:
        low, high = map(int, rules["range"])
        if not low <= int(v) <= high:
            return False
    if "digits" in rules and len(re.sub(r"[-.]", "", v).lstrip("0")) > rules["digits"]:
        return False
    if "calendar" in rules:
        try:
            date.fromisoformat(v[:10])
        except ValueError:
            return False
    return True


def wire(ty: str, value: Any) -> str | bool:
    """Write a Python value the one way its type accepts, or refuse it."""
    out: Any = value
    if ty == "Instant" and isinstance(value, datetime):
        if value.tzinfo is None or value.microsecond % 1000:
            raise ValueError("INSTANT needs a time zone and whole milliseconds")
        at = value.astimezone(UTC).isoformat(timespec="milliseconds")
        out = at.replace("+00:00", "Z")
    elif ty == "Date" and isinstance(value, date):
        out = value.isoformat()
    elif ty == "Duration" and isinstance(value, timedelta):
        ms, rest = divmod(value, timedelta(milliseconds=1))
        out = value if rest else str(ms)
    elif ty == "Int64" and type(value) is int:
        out = str(value)
    elif ty in ("Decimal", "USD") and isinstance(value, Decimal) and value.is_finite():
        out = format(value, "f")
        out = (out.rstrip("0").rstrip(".") if "." in out else out) if value else "0"
    if not valid(ty, out):
        raise ValueError(f"TYPE {ty}")
    result: str | bool = out
    return result
