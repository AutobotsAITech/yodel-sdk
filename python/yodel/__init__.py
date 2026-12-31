"""Offline bindings. Building descriptors is a separate trusted authoring step."""

from collections.abc import Callable
import copy
import hashlib
import json
import os
import re
import subprocess
import tomllib

from pathlib import Path
from typing import Any
from .builder import Declaration as Declaration

__version__ = "0.1.0"
ASSETS = Path(__file__).resolve().parent / "_assets"
ROOT: Path = ASSETS if ASSETS.is_dir() else Path(__file__).resolve().parents[2]
CORE = ROOT / "target/release/yodel-core"
LANGUAGE = "2.1"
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


class CompileError(ValueError):
    """What is wrong with a policy, as text and as one entry per problem."""

    def __init__(self, text: str, diagnostics: list[Data]):
        super().__init__(text)
        self.diagnostics = diagnostics


def answer(raw: bytes) -> Data:
    result: Data = decode(raw)
    if "diagnostics" in result:
        raise CompileError(result["error"], result["diagnostics"])
    if "error" in result:
        raise ValueError(result["error"])
    return result


def call(op: str, *, timeout: float = 15, **params: Any) -> Data:
    return answer(
        subprocess.check_output(
            [CORE], input=canonical(dict(op=op, **params)), timeout=timeout, env={}
        )
    )


def directory(name: str) -> Path:
    if not all(
        re.fullmatch("[A-Za-z_][A-Za-z_0-9]*", part) for part in name.split(".")
    ):
        raise ValueError("PATH_ESCAPE")
    return ROOT / ("fixtures" if name == "inquiry" else "packages") / name


# Every part of an exports file and what it means to leave it out.
EXPORTS: Data = {
    key: [] if key in "entities nominalIds roles excluded".split() else {}
    for key in "module version dependencies entities nominalIds aliases records enums constants roles excluded readActions functions issuers graphs harnesses connectors outcomes".split()
}


def parse_exports(raw: bytes) -> Data:
    """Read an exports file. Only its name, version and records are required."""
    ex = decode(raw)
    if (
        not isinstance(ex, dict)
        or not {"module", "version", "records"} <= ex.keys() <= EXPORTS.keys()
        or not re.fullmatch(r"\d{1,9}(\.\d{1,9}){1,2}", str(ex["version"]), re.ASCII)
    ):
        old = isinstance(ex, dict) and "authorities" in ex
        hint = " `authorities` is gone. Run `yodel migrate`" if old else ""
        raise ValueError("UNSUPPORTED_EXPORTS" + hint)
    return copy.deepcopy(EXPORTS) | ex


def closure(base: Path) -> tuple[Data, Data]:
    lock = decode(read(base, "yodel.lock"))
    stack: set[str] = set()
    seen: set[str] = set()

    def check(filename: str, expected: str | None = None) -> Data:
        raw = read(base, filename)
        ex = parse_exports(raw)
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
            raise ValueError(
                f"LOCK_MISMATCH {filename} has changed since it was locked. "
                "Review the change, then run yodel lock."
            )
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
    return gather(directory(name), name, source, file)


# What a module opens with, once its comments are gone. Like `header` in src/syntax.rs,
# this takes any space between words, and it doesn't matter where a line starts.
SPACE = r"[ \t\r\n]*"
TEXT = r'"(?:[^"\\\x00-\x1f]|\\.)*"'
WORD = r"[A-Za-z_][A-Za-z0-9_]*"
HEADER = re.compile(
    rf"{SPACE}(?:language\b{SPACE}[^ \t\r\n]+{SPACE})?"
    rf"(?:import\b{SPACE}{WORD}(?:{SPACE}\.{SPACE}{WORD})*{SPACE})*"
    rf"((?:include{SPACE}{TEXT}{SPACE})*)"
)
NOTE = re.compile(r'("(?:[^"\\]|\\.)*")|//[^\n]*|/\*.*?\*/', re.S)


def included(base: Path, source: str) -> dict[str, str]:
    """The text of each file a module includes, by the name it is included under.

    A file is in the module's own folder or the one above, where sibling modules can
    share it.
    """
    found = {}
    plain = NOTE.sub(lambda m: m[1] or " ", source)
    header = HEADER.match(plain)
    for name in map(json.loads, re.findall(TEXT, header[1] if header else "")):
        path = Path(os.path.normpath(base / name))
        root = base.parent if path.parent == base.parent else base
        if (
            Path(name).is_absolute()
            or path.suffix != ".yodel"
            or not path.is_relative_to(root)
        ):
            raise ValueError(f"PATH_ESCAPE {name}")
        if path.is_file():
            found[name] = read(root, str(path.relative_to(root))).decode()
    return found


def settings(base: Path) -> Data:
    """The parameters a project sets under `[parameters]` in its yodel.toml."""
    if not (base / "yodel.toml").is_file():
        return {}
    found = tomllib.loads(read(base, "yodel.toml").decode()).get("parameters", {})
    if not isinstance(found, dict):
        raise ValueError("PARAM_TYPE parameters is not a table in yodel.toml")
    for name, value in found.items():
        if type(value) not in (str, bool):
            raise ValueError(
                f"PARAM_TYPE yodel.toml has to give {name} as a string, or as true or "
                'false, such as "125" for $125 and "600000" for 10m'
            )
    return found


def unlocked(outcome: Data, parameters: Data) -> bool:
    """Whether a sealed policy would run with other parameters than it was sealed with."""
    pin = outcome.get("parametersDigest")
    return bool(pin != (digest(parameters) if parameters else None))


def gather(base: Path, name: str, source: str | None, file: str) -> Data:
    """Read one module and the exports it is locked to."""
    exports, lock = closure(base)
    parameters = settings(base)
    sealed = source is None and any(
        "sourceDigest" in o for o in exports["outcomes"].values()
    )
    if source is None:
        source = read(base, "module.yodel").decode()
        for outcome in exports["outcomes"].values():
            if "sourceDigest" in outcome and outcome["sourceDigest"] != digest(source):
                raise ValueError("SOURCE_LOCK")
            if "sourceDigest" in outcome and unlocked(outcome, parameters):
                raise ValueError("PARAMETER_LOCK")
            for filename, pin in outcome.get("assets", {}).items():
                if (
                    "/" in filename
                    and hashlib.sha256(read(base, filename)).hexdigest() != pin
                ):
                    raise ValueError("ASSET_LOCK")
    includes = included(base, source)
    more = dict(includes=includes, parameters=parameters)
    # A frozen source can answer lint questions without changing its lock.
    # Never carry those answers over to another revision or an edited file.
    if sealed and (base / "review.json").is_file():
        notes = decode(read(base, "review.json"))
        if not isinstance(notes, dict) or not any(
            outcome.get("sourceDigest") == notes.get("sourceDigest") == digest(source)
            for outcome in exports["outcomes"].values()
        ):
            raise ValueError("REVIEW_SOURCE")
        more["review"] = notes
    return dict(
        module=name,
        source=source,
        file=file,
        exports=exports,
        lock=lock,
    ) | {k: v for k, v in more.items() if v}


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


def require_clean(bundle: Data) -> None:
    """The same warning gate for release, activation and strict CLI checks."""
    warnings = [c for c in bundle["checks"] if c["result"] == "WARNING"]
    if warnings:
        raise ValueError(
            "\n".join(f"{c['code']} {c['rule']} {c['detail']}" for c in warnings)
        )


def activate(
    name: str,
    providers: set[str],
    *,
    live: bool = False,
    accept_control: Callable[[str, Data], bool] | None = None,
    required: frozenset[str] = frozenset(),
    restrictions: "Restrictions | None" = None,
    strict_arithmetic: bool = False,
) -> Data:
    """Ask a trusted host to verify evidence for every required runtime control."""
    from . import explorer

    found = inputs(name)
    if restrictions is not None:
        found["restrictions"] = restrictions.checked(found)
    if strict_arithmetic:
        found["strictArithmetic"] = True
    bundle = call("compile", **found)
    require_clean(bundle)
    exports, _ = closure(directory(name))
    if live:
        raise ValueError("SIMULATION_ONLY")
    missing = sorted(set(exports["issuers"]) - providers)
    if missing:
        raise ValueError(f"PROVIDER_MISSING {missing}")
    report = (
        call("verifyGraph", states=8192, **found)
        if restrictions is not None or strict_arithmetic
        else explorer.verify(directory(name))
    )
    if report.get("program") != bundle["semanticDigest"] or explorer.found(report):
        raise ValueError("CONTROL_VERIFICATION")
    # Field projections and model-facing descriptions live outside the
    # authorization digest. Evidence must cover the exact reviewed bundle.
    bundle_digest = digest(bundle)
    controls = required | {"privacy", "composition"}
    for graph in report["graphs"]:
        for control in sorted(controls):
            rows = [
                p
                for p in report["properties"]
                if p["graph"] == graph["graph"] and p["property"] == control
            ]
            if not rows:
                raise ValueError(f"CONTROL_MISSING {control}")
            for row in rows:
                if row["verdict"] == "PROVEN":
                    continue
                if (
                    row["verdict"] not in ("RUNTIME_CHECK", "EXTERNAL")
                    or not accept_control
                    or accept_control(bundle_digest, copy.deepcopy(row)) is not True
                ):
                    raise ValueError(f"CONTROL_UNVERIFIED {control}")
    if not report["graphs"]:
        raise ValueError("CONTROL_MISSING graph")
    return {
        "profile": "Simulation",
        "bundleDigest": bundle_digest,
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
    # What a rule says when it refuses reaches the customer.
    walk(old.get("messages", {}), new.get("messages", {}), "/messages")
    # Why an action asks nobody is there for whoever reviews it.
    walk(old.get("unasked", {}), new.get("unasked", {}), "/unasked")
    # Where each parameter's value came from, which the rules can't show.
    walk(
        old.get("parameterSources", {}),
        new.get("parameterSources", {}),
        "/parameterSources",
    )
    return dict(changes=changes, reviewRequired=bool(changes), approvalTransfers=False)


from .policy import Policy as Policy, load as load  # noqa: E402
from .restrictions import Restrictions as Restrictions  # noqa: E402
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
from .agent import Agent as Agent, ModelProfile as ModelProfile  # noqa: E402
from .recover import (  # noqa: E402
    Escalate as Escalate,
    Fallback as Fallback,
    Recovery as Recovery,
    Repair as Repair,
)
from .validation import (  # noqa: E402
    AmountsReconcile as AmountsReconcile,
    CitationsSupported as CitationsSupported,
    HostCheck as HostCheck,
    SchemaValid as SchemaValid,
)
from .runs import (  # noqa: E402
    Conflict as Conflict,
    MemoryStore as MemoryStore,
    Store as Store,
)
from .runner import (  # noqa: E402
    Accepted as Accepted,
    Application as Application,
    Final as Final,
    NotSeen as NotSeen,
    Order as Order,
    Question as Question,
    Refused as Refused,
    Request as Request,
    Run as Run,
    Runner as Runner,
)
from .rehearsal import Stage as Stage, rehearse as rehearse  # noqa: E402

from .intent import (  # noqa: E402
    IntentContract as IntentContract,
    IntentChecks as IntentChecks,
)
