"""Offline bindings. Building descriptors is a separate trusted authoring step."""

import hashlib
import json
import re
import subprocess

from pathlib import Path
from typing import Any
from .builder import Declaration as Declaration

__version__ = "0.1.0"
ASSETS = Path(__file__).resolve().parent / "_assets"
ROOT = ASSETS if ASSETS.is_dir() else Path(__file__).resolve().parents[2]
CORE = ROOT / "target/release/yodel-core"
Data = dict[str, Any]


def canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def reject(value: Any) -> Any:
    raise ValueError(f"INVALID_NUMBER {value}")


def unique(items: list[tuple[str, Any]]) -> Data:
    if len(set(k for k, _ in items)) != len(items):
        raise ValueError("DUPLICATE")
    return dict(items)


def decode(data: bytes) -> Any:
    if len(data) > 4_194_304:
        raise ValueError("SIZE")
    obj = json.loads(
        data.decode("utf8"),
        object_pairs_hook=unique,
        parse_constant=reject,
        parse_float=reject,
    )
    canonical(obj)
    return obj


def read(root: Path, name: str) -> bytes:
    path = root / name
    if path.resolve() != path.absolute() or not path.resolve().is_relative_to(
        root.resolve()
    ):
        raise ValueError("PATH_ESCAPE")
    if path.stat().st_size > 4_194_304:
        raise ValueError("SIZE")
    return path.read_bytes()


def call(op: str, *, timeout: float = 15, **params: Any) -> Data:
    result = decode(
        subprocess.check_output(
            [CORE], input=canonical(dict(op=op, **params)), timeout=timeout, env={}
        )
    )
    if "error" in result:
        raise ValueError(result["error"])
    return result


def directory(name: str) -> Path:
    if not all(
        re.fullmatch("[A-Za-z_][A-Za-z_0-9]*", part) for part in name.split(".")
    ):
        raise ValueError("PATH_ESCAPE")
    return ROOT / ("fixtures" if name == "inquiry" else "packages") / name


EXPORTS = set(
    "module version dependencies entities nominalIds aliases records enums constants roles authorities excluded readActions functions issuers graphs harnesses connectors outcomes".split()
)


def closure(base: Path) -> tuple[Data, Data]:
    lock = decode(read(base, "yodel.lock"))
    stack: set[str] = set()
    seen: set[str] = set()

    def check(filename: str, expected: str | None = None) -> Data:
        raw = read(base, filename)
        ex = decode(raw)
        pkg = ex["module"]
        if pkg in stack or len(stack) > 32:
            raise ValueError("IMPORT_CYCLE")
        if (
            not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", pkg)
            or expected
            and pkg != expected
        ):
            raise ValueError("IMPORT")
        if lock.get(pkg) != dict(
            version=ex["version"],
            rawDigest=hashlib.sha256(raw).hexdigest(),
            semanticDigest=digest(ex),
            dependencies=ex["dependencies"],
        ):
            raise ValueError("LOCK_MISMATCH")
        if set(ex) != EXPORTS or ex["version"] != "1.0":
            raise ValueError("UNSUPPORTED_EXPORTS")
        stack.add(pkg)
        for dep, pin in ex["dependencies"].items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", dep):
                raise ValueError("IMPORT")
            if dep not in seen:
                check(f"{dep}.json", dep)
            if lock[dep]["semanticDigest"] != pin:
                raise ValueError("LOCK_MISMATCH")
        stack.remove(pkg)
        seen.add(pkg)
        return ex

    exports = check("exports.json")
    if seen != set(lock):
        raise ValueError("LOCK_CLOSURE")
    return exports, lock


def inputs(name: str, source: str | None = None, file: str = "module.yodel") -> Data:
    base = directory(name)
    exports, lock = closure(base)
    if source is None:
        source = read(base, "module.yodel").decode()
        for outcome in exports["outcomes"].values():
            if "sourceDigest" in outcome and outcome["sourceDigest"] != digest(source):
                raise ValueError("SOURCE_LOCK")
            for filename, pin in outcome.get("assets", {}).items():
                if (
                    "/" in filename
                    and hashlib.sha256(read(base, filename)).hexdigest() != pin
                ):
                    raise ValueError("ASSET_LOCK")
    return dict(
        module=name,
        source=source,
        file=file,
        exports=exports,
        lock=lock,
    )


def compile(
    name: str | Data, source: str | Data | None = None, *, file: str = "module.yodel"
) -> Data:
    if isinstance(name, dict) and isinstance(source, dict):
        return compile_sealed(name, source)
    if not isinstance(name, str) or isinstance(source, dict):
        raise ValueError("SOURCE")
    return call("compile", **inputs(name, source, file))


def load_bundle(name: str, wire: bytes) -> Data:
    value = decode(wire)
    if canonical(value) != wire or value != compile(name):
        raise ValueError("BUNDLE_MISMATCH")
    return value


def activate(name: str, providers: set[str], *, live: bool = False) -> Data:
    bundle = compile(name)
    exports, _ = closure(directory(name))
    if live:
        raise ValueError("SIMULATION_ONLY")
    missing = sorted(set(exports["issuers"]) - providers)
    if missing:
        raise ValueError(f"PROVIDER_MISSING {missing}")
    return {
        "profile": "Simulation",
        "semanticDigest": bundle["semanticDigest"],
        "bindings": sorted(exports["connectors"]),
    }


def diff(old: Data, new: Data) -> Data:
    changes = []

    def walk(a: Any, b: Any, key: str) -> None:
        if a == b:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(a.keys() | b.keys()):
                walk(a.get(k), b.get(k), f"{key}/{k}")
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for i, (x, y) in enumerate(zip(a, b)):
                walk(x, y, f"{key}/{i}")
        else:
            changes.append(key)

    walk(old["semantic"], new["semantic"], "")
    # Field descriptions reach the model and gate the rules that use a field.
    walk(old.get("fields", {}), new.get("fields", {}), "/fields")
    return dict(changes=changes, reviewRequired=bool(changes), approvalTransfers=False)


from .snapshot import (  # noqa: E402
    authorize as authorize,
    evaluate as evaluate,
    verify as verify,
    resolve as resolve,
    intake as intake,
    decide as decide,
)

from .sdk import (  # noqa: E402
    AgentSpec as AgentSpec,
    Expr as Expr,
    Fixture as Fixture,
    Graph as Graph,
    Harness as Harness,
    Limits as Limits,
    Package as Package,
    Ref as Ref,
    USD as USD,
    compile_sealed as compile_sealed,
)
from .deployment import (  # noqa: E402
    Registry as Registry,
    Finish as Finish,
    Clarify as Clarify,
    ProposedCall as ProposedCall,
    Abstain as Abstain,
)
