"""Describe an agent once, without naming a provider or a model."""

from dataclasses import dataclass, is_dataclass
from . import Data
from .builder import identifier
from .recover import Clarify, Recovery
from .sdk import AgentSpec, Limits
from .validation import Check, SchemaValid, export


@dataclass(frozen=True)
class ModelProfile:
    """A name for the kind of model. The deployment decides which models it means."""

    name: str

    def __post_init__(self) -> None:
        identifier(self.name)


def named(record: type | str) -> str:
    if isinstance(record, str):
        return identifier(record)
    if not is_dataclass(record):
        raise ValueError("CLOSED_RECORD")
    return record.__name__


@dataclass(frozen=True)
class Agent:
    """One typed question for a model, how to check the answer and what to do if it fails.

    `input` and `output` are record types, or their names. `instructions` is a file in
    the package. `questions` are the codes the agent may ask about.
    """

    name: str
    model: ModelProfile
    input: type | str
    output: type | str
    instructions: str
    validation: tuple[Check, ...] | list[Check] = (SchemaValid(),)
    recovery: Recovery = Recovery()
    limits: Limits = Limits(1, 8000, 60)
    tools: tuple[str, ...] = ()
    questions: tuple[str, ...] = ("ambiguous",)
    version: str = "1.0.0"

    def __post_init__(self) -> None:
        if self.limits.turns != 1:
            raise ValueError("LIMIT An agent takes one turn")
        kinds = [type(c) for c in self.validation]
        if SchemaValid not in kinds:
            raise ValueError("VALIDATION List SchemaValid, which always runs")
        if not self.questions and self.recovery.insufficient_context == Clarify():
            raise ValueError("RECOVERY Clarify needs a question the agent may ask")

    def spec(self, projection: tuple[str, ...]) -> AgentSpec:
        """The form that a package exports, given the fields of the input record."""
        return AgentSpec(
            self.name,
            self.version,
            "Agent",
            self.model.name,
            self.instructions,
            {},
            named(self.input),
            named(self.output),
            projection,
            self.limits,
            tools=tuple(sorted(self.tools)),
            validation=export(tuple(self.validation)),
            recovery=self.recovery.export(),
            questions=tuple(sorted(self.questions)),
        )
