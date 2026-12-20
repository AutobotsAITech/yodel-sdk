"""Offline evaluation of sealed Decision vectors. No application imports."""

from . import ROOT, Data, read, decode, digest, compile
from .snapshot import evaluate


def catalog() -> Data:
    path = ROOT / "playground" / "vectors.json"
    if not path.exists():
        return {}
    return decode(read(path.parent, path.name))


def run(case: str, variant: str | None = None) -> Data:
    spec = catalog()[case]
    name = spec["package"]
    variant = variant or next(iter(spec["variants"]))
    ref = spec["variants"][variant]
    data = decode(read(ROOT / "packages" / name, ref["path"]))
    if digest(data) != ref["digest"]:
        raise ValueError("FIXTURE_LOCK")
    bundle = compile(name)
    if bundle["semanticDigest"] != data["program"]:
        raise ValueError("PROGRAM_LOCK")
    result = evaluate(name, data["snapshot"])
    if result["decision"] != data["decision"]:
        raise ValueError("DECISION_DIVERGENCE")
    event = dict(
        event="Evaluate",
        decision=result["decision"],
        message=data["message"],
        logLength=0,
    )
    return dict(
        profile="Simulation",
        case=case,
        variant=variant,
        vector=ref["digest"],
        program=data["program"],
        lock=bundle["lockDigest"],
        events=[event],
        decision=result["decision"],
        hooks=[],
        adapter=[],
    )
