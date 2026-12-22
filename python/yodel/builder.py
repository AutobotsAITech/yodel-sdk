"""Typed authoring helpers. Expressions use the same literal syntax as source."""

from dataclasses import dataclass, field
from typing import Literal, Protocol
import json
import re


def identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z_]\w*", value, re.ASCII):
        raise ValueError("NAME")
    return value


def lines(key: str, items: tuple[str, ...]) -> str:
    return " ".join(f"{key} {item}" for item in items)


def budget(limits: dict[str, int | str]) -> str:
    if not limits:
        return ""
    entries = []
    for k, v in limits.items():
        if type(v) not in (int, str):
            raise ValueError("LIMIT")
        entries.append(f"{identifier(k)}: {v}")
    return "budget { " + " ".join(entries) + " }"


Names = tuple[tuple[str, str], ...]


def lets(items: Names) -> str:
    return " ".join(f"let {identifier(name)} = {value}" for name, value in items)


class Descriptor(Protocol):
    def render(self) -> str: ...


@dataclass(frozen=True)
class Declaration:
    kind: Literal["claim", "fact", "binding", "connector", "strategy"]
    name: str
    body: str

    def render(self) -> str:
        return f"{self.kind} {identifier(self.name)} {self.body}"


@dataclass(frozen=True)
class Constant:
    name: str
    value: str

    def render(self) -> str:
        return f"const {identifier(self.name)} = {self.value}"


@dataclass(frozen=True)
class Predicate:
    """A reusable condition. `where` clauses are joined with `and`."""

    name: str
    params: tuple[str, ...]
    where: tuple[str, ...]
    let: Names = ()

    def render(self) -> str:
        if not self.where:
            raise ValueError("EMPTY")
        body = " and ".join(f"({w})" for w in self.where)
        return f"predicate {identifier(self.name)}({', '.join(self.params)}) {{ {lets(self.let)} {body} }}"


@dataclass(frozen=True)
class Function:
    name: str
    params: tuple[str, ...]
    returns: str
    value: str
    let: Names = ()

    def render(self) -> str:
        return f"function {identifier(self.name)}({', '.join(self.params)}) returns {self.returns} {{ {lets(self.let)} {self.value} }}"


@dataclass(frozen=True)
class Field:
    """What one exported record field means. Examples use source syntax."""

    type: str
    description: str | None = None
    unit: str | None = None
    source: str | None = None
    trust: Literal["authoritative", "principal", "provider", "model"] | None = None
    freshness: str | None = None
    sensitivity: Literal["public", "internal", "confidential", "restricted"] | None = (
        None
    )
    uses: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()
    counterexamples: tuple[str, ...] = ()

    def render(self) -> str:
        parts = [self.type]
        for key in ("description", "unit"):
            if (text := getattr(self, key)) is not None:
                parts.append(f"{key} {json.dumps(text)}")
        for key in ("source", "trust", "freshness", "sensitivity"):
            if (word := getattr(self, key)) is not None:
                parts.append(f"{key} {word}")
        if self.uses:
            parts.append(f"uses [{', '.join(self.uses)}]")
        parts += [f"example {x}" for x in self.examples]
        parts += [f"counterexample {x}" for x in self.counterexamples]
        return " ".join(parts)


@dataclass(frozen=True)
class Record:
    name: str
    fields: dict[str, Field]

    def render(self) -> str:
        body = " ".join(
            f"{identifier(k)}: {f.render()}" for k, f in self.fields.items()
        )
        return f"record {identifier(self.name)} {{ {body} }}"


@dataclass(frozen=True)
class Contract:
    """Material terms that several approvals can share."""

    name: str
    version: int
    input: str
    terms: tuple[str, ...]

    def render(self) -> str:
        return f"contract {identifier(self.name)} version {self.version} for {self.input} {{ {' '.join(self.terms)} }}"


@dataclass(frozen=True)
class Decision:
    """An ordered table. The first `when` pair whose condition holds wins."""

    name: str
    input: str
    when: Names
    otherwise: str | None = None
    returns: str | None = None
    # The waiting outcome, the instant it ends and the outcome after that.
    waits: tuple[str, str, str] | None = None
    exclusive: bool = False
    let: Names = ()

    def render(self) -> str:
        head = f"decision {identifier(self.name)} for {self.input}"
        head += f" returns {self.returns}" if self.returns else ""
        head += " exclusive" if self.exclusive else ""
        rows = [lets(self.let)]
        if self.waits:
            wait, until, then = self.waits
            rows.append(f"waits {wait} until {until} => {then}")
        rows += [f"when {test} => {outcome}" for test, outcome in self.when]
        if self.otherwise:
            rows.append(f"otherwise => {self.otherwise}")
        return f"{head} {{ {' '.join(rows)} }}"


@dataclass(frozen=True)
class Policy:
    name: str
    limits: dict[str, int | str]
    invariants: tuple[str, ...] = ()
    prohibit: tuple[str, ...] = ()
    approvals: tuple[tuple[str, str], ...] = ()
    scope: str = "objective"
    let: Names = ()

    def render(self) -> str:
        roles = " ".join(
            f"approval {role} before {action}" for role, action in self.approvals
        )
        return f"policy {identifier(self.name)} scope {self.scope} {{ {lets(self.let)} {lines('prohibit', self.prohibit)} {roles} {lines('invariant', self.invariants)} {budget(self.limits)} }}"


@dataclass(frozen=True)
class Allow:
    action: str
    alias: str
    require: tuple[str, ...] = ()
    prefer: tuple[str, ...] = ()
    track: tuple[str, ...] = ()
    limits: dict[str, int | str] = field(default_factory=dict)
    let: Names = ()

    def render(self) -> str:
        return f"allow {identifier(self.action)} as {identifier(self.alias)} {{ {lets(self.let)} {lines('track', self.track)} {lines('require', self.require)} {lines('prefer', self.prefer)} {budget(self.limits)} }}"


@dataclass(frozen=True)
class Goal:
    name: str
    input: str
    subject: str
    policy: str
    allow: tuple[str | Allow, ...]
    confirm: tuple[str, ...]
    let: Names = ()

    def render(self) -> str:
        actions = " ".join(
            "allow " + identifier(a) if isinstance(a, str) else a.render()
            for a in self.allow
        )
        return f"goal {identifier(self.name)} for {self.input} {{ subject {self.subject} apply {self.policy} {lets(self.let)} {actions} {lines('confirm', self.confirm)} }}"


@dataclass(frozen=True)
class Evidence:
    name: str
    input: str
    observes: str
    issuer: str
    require: tuple[str, ...]
    confirm: tuple[str, ...]
    let: Names = ()

    def render(self) -> str:
        return f"evidence {identifier(self.name)} for {self.input} observes {self.observes} {{ issuer {self.issuer} {lets(self.let)} {lines('require', self.require)} {lines('confirm', self.confirm)} }}"


@dataclass(frozen=True)
class Approval:
    role: str
    bind: tuple[str, ...]
    expires: str
    uses: int
    when: str | None = None
    # Without a mode, `bind` lists fields to show while the whole candidate is bound.
    mode: Literal["all", "material", "contract"] | None = None
    contract: str | None = None

    def render(self) -> str:
        trigger = f"when {self.when}" if self.when else ""
        if (self.mode == "contract") != bool(self.contract) or (
            self.mode in ("all", "contract") and self.bind
        ):
            raise ValueError("BINDING")
        bind = {
            None: lines("bind", self.bind),
            "all": "bind all",
            "material": f"bind material {{ {' '.join(self.bind)} }}",
            "contract": f"bind contract {self.contract}",
        }[self.mode]
        return f"approval {self.role} {trigger} {{ {bind} expires {self.expires} uses {self.uses} }}"


@dataclass(frozen=True)
class Action:
    name: str
    input: str
    observes: str
    effects: tuple[str, ...]
    authority: str
    require: tuple[str, ...]
    approval: Approval
    acquire: str
    capabilities: tuple[str, ...]
    confirm: tuple[str, ...]
    profile: Literal["SingleAttempt"] = "SingleAttempt"
    let: Names = ()

    def render(self) -> str:
        return f"""action {identifier(self.name)} for {self.input} observes {self.observes} {{
    effect {{ {" ".join(self.effects)} }} authority {self.authority}
    {lets(self.let)}
    {lines("require", self.require)}
    {self.approval.render()}
    acquire {self.acquire}
    execution {{ profile {self.profile} maxAttempts 1 retries 0 onUnknown reconcile }}
    {lines("requires", self.capabilities)}
    {lines("confirm", self.confirm)}
}}"""
