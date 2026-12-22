"""Judge every path of a workflow graph and keep what goes wrong as a test."""

from pathlib import Path
import re
from typing import Any

from . import Data, call, canonical, decode, digest, read
from .policy import sources
from .project import create

FOLDER = "counterexamples"
KEYS = {"id", "graph", "code", "property", "path", "assign"}


def verify(path: str | Path, *, states: int = 8192) -> Data:
    """What is proven about each graph a policy uses, and what isn't.

    This also works on a graph the compiler refuses. Each entry in `properties` has
    a `verdict`, and an `example` if a path shows it.
    """
    if type(states) is not int or not 0 < states <= 65536:
        raise ValueError("STATES")
    return call("verifyGraph", states=states, **sources(path))


def found(report: Data) -> list[Data]:
    return [
        {k: p["example"][k] for k in KEYS}
        for p in report["properties"]
        if p["verdict"] == "COUNTEREXAMPLE"
    ]


def keep(root: Path, report: Data) -> list[str]:
    """Save each counterexample beside the policy. Returns their IDs."""
    root = root.resolve()
    rows = {ce["id"]: ce for ce in found(report)}
    if rows and not (root / FOLDER).exists():
        (root / FOLDER).mkdir()
    create(
        root, {f"{FOLDER}/{id}.json": canonical(ce) + b"\n" for id, ce in rows.items()}
    )
    return sorted(rows)


def saved(root: Path) -> list[str]:
    return sorted(p.stem for p in (root / FOLDER).glob("CE-*.json"))


def opened(root: Path, id: str) -> Data:
    if not re.fullmatch("CE-[a-f0-9]{10}", id):
        raise ValueError("COUNTEREXAMPLE_ID " + id)
    ce: Any = decode(read(root, f"{FOLDER}/{id}.json"))
    # The ID is a digest, so an edited path can't pass for the original.
    if not isinstance(ce, dict) or set(ce) != KEYS or ce["id"] != id:
        raise ValueError("COUNTEREXAMPLE_FIELDS " + id)
    if "CE-" + digest({k: ce[k] for k in KEYS - {"id"}})[:10] != id:
        raise ValueError("COUNTEREXAMPLE_CHANGED " + id)
    return ce


def test(root: Path, ids: list[str] | None = None) -> Data:
    """Follow each saved path again. It has to be refused or lead somewhere safe."""
    given = sources(root)
    rows = [
        call("verifyGraph", counterexample=opened(root, id), **given)
        for id in (saved(root) if ids is None else ids)
    ]
    failed = [r for r in rows if r["status"] != "fixed"]
    if failed:
        raise ValueError(
            f"{len(failed)} of {len(rows)} counterexamples failed\n  "
            + "\n  ".join(f"{r['id']} is {r['status']}: {r['detail']}" for r in failed)
        )
    return dict(passed=len(rows))


def render(report: Data) -> str:
    lines: list[str] = []
    for g in report["graphs"]:
        size = "all visited" if g["complete"] else "stopped at the limit"
        lines += [""] if lines else []
        lines.append(f"{g['graph']}: {g['states']} states, {size}")
        rows = [p for p in report["properties"] if p["graph"] == g["graph"]]
        lines += judged(rows)
    return "\n".join([*lines, "", "Assumes: " + report["assumes"]])


def judged(rows: list[Data]) -> list[str]:
    lines = []
    verdict = None
    for p in rows:
        if p["verdict"] != verdict:
            verdict = p["verdict"]
            lines += ["", verdict]
        lines.append(f"  {p['property']}: {p['claim']}")
        for key, label in [
            ("detail", ""),
            ("bound", "Bound: "),
            ("guard", "Guard: "),
            ("rule", "Rule: "),
        ]:
            if key in p:
                lines.append(f"    {label}{p[key]}")
        if p.get("depends"):
            lines.append("    Depends on: " + ", ".join(p["depends"]))
        if example := p.get("example"):
            values = [f"{k} = {v}" for k, v in example["assign"].items()]
            lines.append(
                f"    {example['id']}: "
                + (" → ".join(example["path"]) or "at the start")
            )
            if values:
                lines.append("    With " + ", ".join(values))
            for t in example.get("try", []):
                lines.append(
                    f"    Sending {t['edge']} to {t['to']} passes every check."
                )
    return lines
