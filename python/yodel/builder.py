"""Typed authoring helpers. Expressions use the same literal syntax as source."""

from dataclasses import dataclass, field
from typing import Literal, Protocol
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
class Policy:
    name: str
    limits: dict[str, int | str]
    invariants: tuple[str, ...] = ()
    prohibit: tuple[str, ...] = ()
    approvals: tuple[tuple[str, str], ...] = ()
    scope: str = "objective"

    def render(self) -> str:
        roles = " ".join(
            f"approval {role} before {action}" for role, action in self.approvals
        )
        return f"policy {identifier(self.name)} scope {self.scope} {{ {lines('prohibit', self.prohibit)} {roles} {lines('invariant', self.invariants)} {budget(self.limits)} }}"


@dataclass(frozen=True)
class Allow:
    action: str
    alias: str
    require: tuple[str, ...] = ()
    prefer: tuple[str, ...] = ()
    track: tuple[str, ...] = ()
    limits: dict[str, int | str] = field(default_factory=dict)

    def render(self) -> str:
        return f"allow {identifier(self.action)} as {identifier(self.alias)} {{ {lines('track', self.track)} {lines('require', self.require)} {lines('prefer', self.prefer)} {budget(self.limits)} }}"


@dataclass(frozen=True)
class Goal:
    name: str
    input: str
    subject: str
    policy: str
    allow: tuple[str | Allow, ...]
    confirm: tuple[str, ...]

    def render(self) -> str:
        actions = " ".join(
            "allow " + identifier(a) if isinstance(a, str) else a.render()
            for a in self.allow
        )
        return f"goal {identifier(self.name)} for {self.input} {{ subject {self.subject} apply {self.policy} {actions} {lines('confirm', self.confirm)} }}"


@dataclass(frozen=True)
class Evidence:
    name: str
    input: str
    observes: str
    issuer: str
    require: tuple[str, ...]
    confirm: tuple[str, ...]

    def render(self) -> str:
        return f"evidence {identifier(self.name)} for {self.input} observes {self.observes} {{ issuer {self.issuer} {lines('require', self.require)} {lines('confirm', self.confirm)} }}"


@dataclass(frozen=True)
class Approval:
    role: str
    bind: tuple[str, ...]
    expires: str
    uses: int
    when: str | None = None

    def render(self) -> str:
        trigger = f"when {self.when}" if self.when else ""
        return f"approval {self.role} {trigger} {{ {lines('bind', self.bind)} expires {self.expires} uses {self.uses} }}"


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

    def render(self) -> str:
        return f"""action {identifier(self.name)} for {self.input} observes {self.observes} {{
    effect {{ {" ".join(self.effects)} }} authority {self.authority}
    {lines("require", self.require)}
    {self.approval.render()}
    acquire {self.acquire}
    execution {{ profile {self.profile} maxAttempts 1 retries 0 onUnknown reconcile }}
    {lines("requires", self.capabilities)}
    {lines("confirm", self.confirm)}
}}"""
