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
    kind: Literal["claim", "fact", "strategy"]
    name: str
    body: str

    def render(self) -> str:
        return f"{self.kind} {identifier(self.name)} {self.body}"


@dataclass(frozen=True)
class Workflow:
    """A strategy that uses a standard workflow.

    `clauses` says what goes in each step, as in `dict(look=("Fares",))`. Name an
    agent instead of a list, as in `dict(choose="Chooser")`, for a step it runs. A
    step that isn't there covers every fact, or every action.
    """

    name: str
    goal: str
    use: str
    version: int
    clauses: dict[str, str | tuple[str, ...]] = field(default_factory=dict)
    limits: dict[str, int] = field(default_factory=dict)

    def render(self) -> str:
        parts = []
        for clause, names in self.clauses.items():
            with_ = "with " if isinstance(names, str) else ""
            listed = (names,) if isinstance(names, str) else names
            parts.append(
                f"{identifier(clause)} {with_}{', '.join(map(identifier, listed))}"
            )
        if self.limits:
            limits = " ".join(f"{identifier(k)}: {n}" for k, n in self.limits.items())
            parts.append(f"limit {{ {limits} }}")
        block = f" {{ {' '.join(parts)} }}" if parts else ""
        return (
            f"strategy {identifier(self.name)} for {self.goal} "
            f"{{ use {identifier(self.use)} version {self.version}{block} }}"
        )


@dataclass(frozen=True)
class Constant:
    name: str
    value: str

    def render(self) -> str:
        return f"const {identifier(self.name)} = {self.value}"


@dataclass(frozen=True)
class Param:
    """A value the project can set in yodel.toml. Its default gives it its type."""

    name: str
    default: str
    within: tuple[str, str] | None = None

    def render(self) -> str:
        bounds = (
            f" within [{self.within[0]} .. {self.within[1]}]" if self.within else ""
        )
        return f"param {identifier(self.name)} = {self.default}{bounds}"


@dataclass(frozen=True)
class Function:
    """A named expression. Without `returns` it is a condition."""

    name: str
    params: tuple[str, ...]
    value: str
    returns: str = "Bool"
    let: Names = ()

    def render(self) -> str:
        returns = "" if self.returns == "Bool" else f" returns {self.returns}"
        return f"function {identifier(self.name)}({', '.join(self.params)}){returns} {{ {lets(self.let)} {self.value} }}"


@dataclass(frozen=True)
class Field:
    """What one exported record field means. Examples use source syntax."""

    description: str | None = None
    unit: str | None = None
    uses: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()
    counterexamples: tuple[str, ...] = ()
    # Checked against the exported type. Leave it out to use that type.
    type: str | None = None
    # Why no rule reads it.
    unchecked: str | None = None

    def render(self) -> str:
        parts = [f": {self.type}"] if self.type else []
        for key in ("description", "unit", "unchecked"):
            if (text := getattr(self, key)) is not None:
                parts.append(f"{key} {json.dumps(text)}")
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
        body = " ".join(f"{identifier(k)} {f.render()}" for k, f in self.fields.items())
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
    let: Names = ()
    unique: bool = False

    def render(self) -> str:
        head = f"decision {identifier(self.name)} for {self.input}"
        head += f" returns {self.returns}" if self.returns else ""
        if self.unique:
            head += " unique"
        rows = [lets(self.let)]
        rows += [f"when {test} => {outcome}" for test, outcome in self.when]
        if self.otherwise:
            rows.append(f"otherwise => {self.otherwise}")
        return f"{head} {{ {' '.join(rows)} }}"


@dataclass(frozen=True)
class Allow:
    # Several actions share one block if this lists them.
    action: str | tuple[str, ...]
    alias: str
    require: tuple[str, ...] = ()
    prefer: tuple[str, ...] = ()
    limits: dict[str, int | str] = field(default_factory=dict)
    let: Names = ()

    def render(self) -> str:
        actions = (self.action,) if isinstance(self.action, str) else self.action
        named = ", ".join(map(identifier, actions))
        return f"allow {named} as {identifier(self.alias)} {{ {lets(self.let)} {lines('require', self.require)} {lines('prefer', self.prefer)} {budget(self.limits)} }}"


@dataclass(frozen=True)
class Goal:
    """What may be done about a request. `require` and `limits` cover every action."""

    name: str
    input: str
    subject: str
    allow: tuple[str | Allow, ...]
    require: tuple[str, ...] = ()
    limits: dict[str, int | str] = field(default_factory=dict)
    # Without this, the host's verified history finishes the goal.
    confirm: tuple[str, ...] = ()
    let: Names = ()

    def render(self) -> str:
        actions = " ".join(
            "allow " + identifier(a) if isinstance(a, str) else a.render()
            for a in self.allow
        )
        return f"goal {identifier(self.name)} for {self.input} {{ subject {self.subject} {lets(self.let)} {lines('require', self.require)} {budget(self.limits)} {actions} {lines('confirm', self.confirm)} }}"


@dataclass(frozen=True)
class Evidence:
    name: str
    input: str
    observes: str
    issuer: str
    require: tuple[str, ...]
    let: Names = ()

    def render(self) -> str:
        return f"evidence {identifier(self.name)} for {self.input} observes {self.observes} {{ issuer {self.issuer} {lets(self.let)} {lines('require', self.require)} }}"


@dataclass(frozen=True)
class Mention:
    """What to tell whoever approves, if a condition holds."""

    name: str
    text: str
    when: str

    def render(self) -> str:
        text = json.dumps(self.text, ensure_ascii=False)
        return f"mention {identifier(self.name)}: {text} when {self.when}"


@dataclass(frozen=True)
class Approval:
    """Covers the whole candidate unless `contract` names the terms."""

    role: str
    expires: str
    when: str | None = None
    contract: str | None = None
    # A name keeps the approval's ID when others move.
    name: str | None = None
    because: str | None = None
    mention: tuple[Mention, ...] = ()
    quorum: int | None = None
    exclude: tuple[Literal["principal", "actor"], ...] = ()

    def render(self) -> str:
        trigger = f"when {self.when}" if self.when else ""
        if self.because:
            trigger += f" because {json.dumps(self.because, ensure_ascii=False)}"
        name = f"{identifier(self.name)}: " if self.name else ""
        bind = f"bind {identifier(self.contract)} " if self.contract else ""
        told = "".join(m.render() + " " for m in self.mention)
        if (self.quorum is not None or self.exclude) and not self.name:
            raise ValueError("APPROVAL_NAME")
        if self.quorum is not None:
            if type(self.quorum) is not int or not 1 <= self.quorum <= 256:
                raise ValueError("APPROVAL_QUORUM")
            bind += f"quorum {self.quorum} distinct people "
        if self.exclude:
            if len(set(self.exclude)) != len(self.exclude) or set(self.exclude) - {
                "principal",
                "actor",
            }:
                raise ValueError("APPROVAL_EXCLUDE")
            bind += "exclude " + ", ".join(self.exclude) + " "
        return f"approval {name}{self.role} {trigger} {{ {told}{bind}expires {self.expires} }}"


@dataclass(frozen=True)
class Step:
    """One action of a plan and the action that undoes it."""

    name: str
    action: str
    undo: str | None = None

    def render(self) -> str:
        undo = f" undo {self.undo}" if self.undo else ""
        return f"step {identifier(self.name)}: {self.action}{undo}"


@dataclass(frozen=True)
class Plan:
    """Several actions in order, agreed to with one answer."""

    name: str
    input: str
    steps: tuple[Step, ...]
    role: str
    expires: str
    limits: dict[str, int | str] = field(default_factory=dict)
    # What undoing may cost in all without asking again.
    undo_within: str | None = None

    def render(self) -> str:
        steps = " ".join(s.render() for s in self.steps)
        undo = f"undo within {self.undo_within}" if self.undo_within else ""
        return f"plan {identifier(self.name)} for {self.input} {{ {steps} {budget(self.limits)} approval {self.role} {{ expires {self.expires} }} {undo} }}"


def rule(test: str, name: str | None = None, because: str | None = None) -> str:
    """A condition with a name and the words for a customer it refuses."""
    named = f"{identifier(name)}: " if name else ""
    said = f" because {json.dumps(because, ensure_ascii=False)}" if because else ""
    return f"{named}{test}{said}"


@dataclass(frozen=True)
class Action:
    """What it takes to act. The connector's manifest says how it is carried out."""

    name: str
    input: str
    require: tuple[str, ...]
    # The evidence that shows it was done.
    confirm: str
    approval: Approval | tuple[Approval, ...] | None = None
    acquire: str | None = None
    let: Names = ()
    # Why nobody is asked, if there is no approval.
    unasked: str | None = None

    def render(self) -> str:
        approvals = self.approval or ()
        if isinstance(approvals, Approval):
            approvals = (approvals,)
        parts = [
            lets(self.let),
            lines("require", self.require),
            *(a.render() for a in approvals),
            f"approval none because {json.dumps(self.unasked, ensure_ascii=False)}"
            if self.unasked
            else "",
            f"acquire {self.acquire}" if self.acquire else "",
            f"confirm {identifier(self.confirm)}",
        ]
        body = "\n    ".join(p for p in parts if p)
        return f"action {identifier(self.name)} for {self.input} {{\n    {body}\n}}"
