"""Trusted authoring step. Sealed packages contain only data."""

from __future__ import annotations
from dataclasses import dataclass, fields, asdict, is_dataclass, MISSING
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    TypeVar,
    get_origin,
    get_args,
    get_type_hints,
    ForwardRef,
    Union,
)
from types import UnionType
import hashlib
import re
from . import (
    EXPORTS,
    Data,
    call,
    canonical,
    closure,
    decode,
    digest,
    read,
    unlocked,
)
from .builder import Descriptor, identifier
from .primitives import wire

if TYPE_CHECKING:
    from .agent import Agent

T = TypeVar("T")


@dataclass(frozen=True)
class Ref(Generic[T]):
    tenant: str
    catalog: str
    id: str


class USD(str):
    def __new__(cls, value: str | int | Decimal) -> USD:
        if type(value) not in (str, int, Decimal) or not re.fullmatch(
            r"-?(0|[1-9][0-9]*)(\.[0-9]{1,2})?", str(value)
        ):
            raise ValueError("USD cents")
        return str.__new__(cls, wire("USD", Decimal(value)))


def schema(t: Any) -> str:
    simple = {
        bool: "Bool",
        str: "Text",
        int: "Int64",
        USD: "USD",
        Decimal: "Decimal",
        date: "Date",
        datetime: "Instant",
        timedelta: "Duration",
    }
    if t in simple:
        return simple[t]
    origin, args = get_origin(t), get_args(t)
    if origin is Ref:
        target = args[0]
        name = (
            target.__forward_arg__
            if isinstance(target, ForwardRef)
            else target.__name__
        )
        return f"EntityRef<{identifier(name)}>"
    if origin is list and args:
        return f"List<{schema(args[0])}>"
    if origin in (Union, UnionType) and len(args) == 2 and type(None) in args:
        return "Optional<" + schema(next(a for a in args if a is not type(None))) + ">"
    if isinstance(t, type) and (issubclass(t, Enum) or is_dataclass(t)):
        return identifier(t.__name__)
    raise ValueError(f"TYPE {t}")


@dataclass(frozen=True)
class Expr:
    """Conjunction of typed equality tests on positional argument paths."""

    args: tuple[str, ...]
    tests: tuple[tuple[str, str | bool], ...]

    def export(self, name: str) -> Data:
        if not self.tests or not self.args:
            raise ValueError("EXPRESSION")
        behavior = {"all": [list(t) for t in self.tests]}
        return dict(
            args=list(self.args),
            returns="Bool",
            dependencies=sorted(
                {
                    path
                    for pair in self.tests
                    for path in pair
                    if isinstance(path, str) and path.startswith("history.")
                }
            ),
            behavior=behavior,
            implementationDigest=digest([name, self.args, behavior]),
        )


@dataclass(frozen=True)
class Limits:
    turns: int
    tokens: int
    seconds: int

    def __post_init__(self) -> None:
        if any(type(v) is not int or not 0 < v < 2**63 for v in asdict(self).values()):
            raise ValueError("LIMIT")


@dataclass(frozen=True)
class AgentSpec:
    id: str
    version: str
    runner: str
    model: str
    prompt: str
    parameters: dict[str, str]
    input: str
    output: str
    projection: tuple[str, ...]
    limits: Limits
    tools: tuple[str, ...] = ()
    retrieval: tuple[str, ...] = ()
    memory: str = "none"
    fallback: tuple[str, ...] = ()
    on_invalid: str = "abstain"
    on_timeout: str = "blocked"
    # Only `yodel.Agent` sets these. They are exported only when it does, so an
    # agent written before them keeps its digest.
    validation: list[Data] | None = None
    recovery: Data | None = None
    questions: tuple[str, ...] | None = None

    def export(self) -> Data:
        added = ("validation", "recovery", "questions")
        return {
            k: v for k, v in asdict(self).items() if k not in added or v is not None
        }

    def __post_init__(self) -> None:
        if (
            self.memory != "none"
            or self.retrieval
            or self.fallback
            or not self.projection
            or not self.model
            or not self.version
        ):
            raise ValueError("UNSUPPORTED_DEPLOYMENT")


@dataclass(frozen=True)
class Harness:
    id: str
    checks: tuple[str, ...]
    patches: tuple[str, ...]
    tags: tuple[str, ...]
    agent: str | None = None
    handler: str | None = None

    def __post_init__(self) -> None:
        if (
            bool(self.agent) == bool(self.handler)
            or not self.checks
            or not self.tags
            or len(set(self.tags)) != len(self.tags)
        ):
            raise ValueError("HARNESS")


class Graph:
    def __init__(self, id: str, entry: str):
        self.id = identifier(id)
        self.data: Data = dict(entry=identifier(entry), nodes={}, bounds={})

    def node(
        self,
        name: str,
        *,
        role: str,
        harness: str,
        input: str,
        output: str,
        tools: tuple[str, ...] = (),
        agent: str | None = None,
        requires: tuple[str, ...] = (),
    ) -> None:
        """Add a step. Its role, not its name, decides which checks apply."""
        nodes = self.data["nodes"]
        if name in nodes:
            raise ValueError("DUPLICATE_NODE")
        nodes[identifier(name)] = dict(
            role=role,
            harness=harness,
            input=input,
            output=output,
            tools=sorted(tools),
            agent=agent,
            edges={},
        )
        if requires:
            nodes[name]["requires"] = list(requires)

    def route(self, name: str, **edges: str) -> None:
        node = self.data["nodes"][name]
        if node["edges"]:
            raise ValueError("DUPLICATE_ROUTE")
        node["edges"] = edges

    def result(
        self,
        name: str,
        tag: str,
        *,
        means: str | None = None,
        provides: tuple[str, ...] = (),
        invalidates: tuple[str, ...] = (),
    ) -> None:
        """Say what a routed result means and which fields it always sets."""
        node = self.data["nodes"][name]
        results = node.setdefault("results", {})
        if tag not in node["edges"] or tag in results:
            raise ValueError("RESULT")
        lists = dict(provides=list(provides), invalidates=list(invalidates))
        results[tag] = {k: v for k, v in dict(lists, means=means).items() if v}

    def fact(self, field: str, name: str) -> None:
        """Say that a field holds a looked-up fact. Name every one, or none."""
        self.data.setdefault("facts", {})[identifier(field)] = identifier(name)

    def bound(self, key: str, n: int) -> None:
        if type(n) is not int or not 0 < n < 2**63 or key in self.data["bounds"]:
            raise ValueError("GRAPH_BOUND")
        self.data["bounds"][identifier(key)] = str(n)


@dataclass(frozen=True)
class Fixture:
    case: str
    variant: str | None = None
    seed: int = 1729

    def run(self) -> Data:
        from . import inquiry, vectors
        from .simulation import simulate

        if self.case == "inquiry":
            return inquiry.run(self.variant or "approved")
        if self.case in vectors.catalog():
            return vectors.run(self.case, self.variant)
        return simulate(self.case, self.variant, self.seed)

    def explain(self) -> list[Data]:
        return [e["decision"] for e in self.run()["events"]]

    @staticmethod
    def replay(record: Data) -> Data:
        from .replay import replay, seal

        return replay(
            seal(record) if "events" in record and "record" not in record else record
        )


def pin(ex: Data) -> Data:
    return {
        ex["module"]: dict(
            version=ex["version"],
            dependencies=ex["dependencies"],
            rawDigest=hashlib.sha256(canonical(ex)).hexdigest(),
            semanticDigest=digest(ex),
        )
    }


def compile_sealed(sources: Data, lock: Data) -> Data:
    data = decode(canonical(sources))
    if (
        set(data) - {"parameters"} != {"module", "source", "file", "exports"}
        or set(data["exports"]) != set(EXPORTS)
        or lock != pin(data["exports"])
        or data["exports"]["dependencies"]
    ):
        raise ValueError("LOCK_MISMATCH")
    for outcome in data["exports"]["outcomes"].values():
        if (
            "sourceDigest" in outcome
            and digest(data["source"]) != outcome["sourceDigest"]
        ):
            raise ValueError("SOURCE_LOCK")
        if "sourceDigest" in outcome and unlocked(outcome, data.get("parameters", {})):
            raise ValueError("PARAMETER_LOCK")
    return call("compile", lock=lock, **data)


class Package:
    def __init__(
        self,
        name: str,
        dependency: str | None = None,
        declarations: tuple[Descriptor, ...] = (),
        *,
        version: str = "1.0.0",
        root: Path | None = None,
        language: str | None = None,
        parameters: Data | None = None,
    ):
        """`language` and `parameters` go with `declarations`. Name 2.1 to use the
        blocks it adds, and set parameters in the form that yodel.toml has them."""
        for part in name.split("."):
            identifier(part)
        self.name = name
        self.version = version
        self.dependency = dependency or name.split(".")[0] + ".core"
        self.declarations = declarations
        self.language = language
        self.parameters = parameters or {}
        self.root = (root or Path.cwd()).resolve()
        self.exports: Data = {key: {} for key in EXPORTS}
        self.exports.update(
            module=self.dependency,
            version=version,
            entities=[],
            nominalIds=[],
            roles=[],
            authorities=[],
            excluded=[],
        )
        self.assets: Data = {}
        self.modules: list[str] = []
        self.agents: dict[str, AgentSpec] = {}
        self.harnesses: dict[str, Harness] = {}
        self.names: set[str] = set()

    def source(self) -> str:
        if self.modules:
            return "\n".join(read(self.root, f).decode() for f in sorted(self.modules))
        head = [f"language {self.language}"] if self.language else []
        return "\n".join(
            [
                *head,
                f"import {self.dependency}",
                *(d.render() for d in self.declarations),
            ]
        )

    def build(self, root: Path | None = None) -> Data:
        from . import directory

        ex, lock = closure(root or directory(self.name))
        return call(
            "compile",
            module=self.name,
            source=self.source(),
            file="builder.generated.yodel",
            exports=ex,
            lock=lock,
            **self.settings(),
        )

    def settings(self) -> Data:
        return dict(parameters=self.parameters) if self.parameters else {}

    def module(self, path: str) -> None:
        read(self.root, path)
        if path in self.modules:
            raise ValueError("DUPLICATE_MODULE")
        self.modules.append(path)

    def include(self, *folders: str) -> None:
        for folder in folders:
            d = self.root / folder
            if d.resolve() != d or not d.is_relative_to(self.root) or not d.is_dir():
                raise ValueError("PATH_ESCAPE")
            for p in sorted(d.rglob("*")):
                if p.is_symlink() or p.suffix in {".py", ".pyc", ".env", ".pem"}:
                    raise ValueError("DATA_ONLY")
                if p.is_file():
                    path = str(p.relative_to(self.root))
                    raw = read(self.root, path)
                    if (
                        p.suffix == ".json"
                        and isinstance((asset := decode(raw)), dict)
                        and asset.get("missing")
                    ):
                        raise ValueError("INCOMPLETE " + path)
                    self.assets[path] = hashlib.sha256(raw).hexdigest()

    def register(self, name: str) -> str:
        if identifier(name) in self.names:
            raise ValueError("DUPLICATE_EXPORT " + name)
        self.names.add(name)
        return name

    def record(self, t: type) -> str:
        if (
            not is_dataclass(t)
            or not getattr(t, "__dataclass_params__").frozen
            or "__post_init__" in vars(t)
            or any(
                f.default is not MISSING or f.default_factory is not MISSING
                for f in fields(t)
            )
        ):
            raise ValueError("CLOSED_RECORD")
        hints = (
            get_type_hints(t)
            if any(isinstance(f.type, str) for f in fields(t))
            else t.__annotations__
        )
        mapped = {f.name: schema(hints[f.name]) for f in fields(t)}
        if mapped.get("subject", "").startswith("Optional") or any(
            t.__name__ in re.findall(r"\w+", v) for v in mapped.values()
        ):
            raise ValueError("SUBJECT_OR_CYCLE")
        return self.define(t.__name__, mapped)

    def define(self, name: str, fields: dict[str, str]) -> str:
        self.exports["records"][self.register(name)] = {
            identifier(k): v for k, v in fields.items()
        }
        return name

    def enum(self, t: type[Enum]) -> str:
        self.exports["enums"][self.register(t.__name__)] = [e.name for e in t]
        return t.__name__

    def entity(self, name: str) -> str:
        self.exports["entities"].append(self.register(name))
        return name

    def constant(self, name: str, value: Any) -> str:
        ty = schema(type(value))
        text = value.name if isinstance(value, Enum) else wire(ty, value)
        self.exports["constants"][self.register(name)] = [ty, text]
        return name

    def fact(self, name: str, result: str) -> str:
        self.exports["issuers"][self.register(name)] = result
        return name

    def predicate(self, name: str, expr: Expr) -> str:
        if type(expr) is not Expr:
            raise ValueError("EXPRESSION")
        self.exports["functions"][self.register(name)] = expr.export(name)
        return name

    def outcome(self, name: str, order: tuple[str, ...]) -> str:
        self.exports["outcomes"][self.register(name)] = dict(order=list(order))
        return name

    def manifest(self, name: str, contract: Data) -> str:
        if contract.get("mode") != "SIMULATION_ONLY" or not set(contract) <= set(
            "profile mode effect requires implementation implementations costs permittedFields verificationReads amounts sums externalSupport".split()
        ):
            raise ValueError("MANIFEST")
        self.exports["connectors"][self.register(name)] = decode(canonical(contract))
        return name

    def fixture(self, f: Fixture) -> None:
        self.assets[self.register(f.case)] = asdict(f)

    def agent(self, a: "AgentSpec | Agent") -> str:
        a = self.specified(a)
        self.agents[self.register(a.id)] = a
        return a.id

    def specified(self, a: "AgentSpec | Agent") -> AgentSpec:
        """An agent in the form that is exported. Register its records first."""
        if isinstance(a, AgentSpec):
            return a
        record = a.input if isinstance(a.input, str) else a.input.__name__
        if record not in self.exports["records"]:
            raise ValueError("HANDOFF")
        return a.spec(tuple(self.exports["records"][record]))

    def described(self, a: AgentSpec) -> Data:
        """An agent as it is exported, with the prompt it was reviewed with."""
        records = self.exports["records"]
        if (
            a.output not in records
            or a.input not in records
            or set(a.projection) != set(records[a.input])
        ):
            raise ValueError("HANDOFF")
        prompt = hashlib.sha256(read(self.root, a.prompt)).hexdigest()
        return dict(a.export(), promptDigest=prompt)

    def staff(self, a: "AgentSpec | Agent") -> str:
        """Export an agent that a standard workflow can name after `with`.

        The compiler fills in the rest of the step, so it needs no harness.
        """
        a = self.specified(a)
        if a.tools:
            raise ValueError("HANDOFF A standard workflow gives its agent no tools")
        spec = self.described(a)
        self.agent(a)
        self.exports["harnesses"][a.id] = dict(agent=a.id, input=a.input, spec=spec)
        return a.id

    def harness(self, h: Harness) -> str:
        self.harnesses[self.register(h.id)] = h
        return h.id

    def graph(self, g: Graph, *, state: str = "State") -> str:
        ex = self.exports
        for n in g.data["nodes"].values():
            h = self.harnesses[n["harness"]]
            if set(h.tags) != set(n["edges"]) or n["agent"] != h.agent:
                raise ValueError("RESULT_TAG")
            spec = None
            if h.agent:
                a = self.agents[h.agent]
                if a.input != n["input"] or sorted(a.tools) != n["tools"]:
                    raise ValueError("HANDOFF")
                spec = self.described(a)
            if not set(h.patches) <= ex["records"][state].keys():
                raise ValueError("PATCH_RIGHTS")
            result = n["output"]
            self.define(
                result,
                dict(
                    tag=result + "Tag",
                    patch=result + "Patch",
                    nodeRunId="Text",
                    expectedSequence="Int64",
                    costs="List<Text>",
                    evidence="List<Text>",
                    reasons="List<Text>",
                ),
            )
            self.define(
                result + "Patch", {k: ex["records"][state][k] for k in h.patches}
            )
            ex["enums"][result + "Tag"] = sorted(h.tags)
            ex["harnesses"][h.id] = dict(
                asdict(h),
                spec=spec,
                state=state,
                tools=n["tools"],
                result=result,
                input=n["input"],
                writes=h.patches,
                clear="controller",
            )
        ex["graphs"][self.register(g.id)] = g.data
        return g.id

    def seal(self) -> tuple[Data, Data]:
        ex = decode(canonical(self.exports))
        if not ex["outcomes"] or not ex["connectors"]:
            raise ValueError("INCOMPLETE")
        for name in ("entities", "roles", "authorities", "excluded", "nominalIds"):
            ex[name].sort()
        if self.assets or self.modules:
            ex["outcomes"][min(ex["outcomes"])]["assets"] = dict(
                self.assets, version=self.version
            )
        ex["outcomes"][min(ex["outcomes"])]["sourceDigest"] = digest(self.source())
        if self.parameters:
            ex["outcomes"][min(ex["outcomes"])]["parametersDigest"] = digest(
                self.parameters
            )
        data = dict(
            module=self.name,
            source=self.source(),
            file=next(iter(sorted(self.modules)), "builder.generated.yodel"),
            exports=ex,
            **self.settings(),
        )
        lock = pin(ex)
        compile_sealed(data, lock)
        return data, lock
