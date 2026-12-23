"""What an agent does after each kind of trouble. All of it is plain data."""

from dataclasses import dataclass, fields
from . import Data


@dataclass(frozen=True)
class Repair:
    """Say what was wrong and ask the same model again."""

    max_attempts: int = 1

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 3:
            raise ValueError("RECOVERY Repair takes 1 to 3 attempts")


@dataclass(frozen=True)
class Fallback:
    """Ask the next model in the deployment's list."""


@dataclass(frozen=True)
class Clarify:
    """Ask a person for what is missing."""


@dataclass(frozen=True)
class Abstain:
    """End without an answer."""


@dataclass(frozen=True)
class Escalate:
    """Hand the turn to a person."""


Action = Repair | Fallback | Clarify | Abstain | Escalate
ALLOWED: dict[str, tuple[type, ...]] = dict(
    invalid_output=(Repair, Abstain, Escalate),
    insufficient_context=(Clarify, Abstain, Escalate),
    unsupported_claim=(Repair, Abstain, Escalate),
    # The provider confirmed that it ran nothing.
    unavailable=(Fallback, Abstain, Escalate),
    # Nobody knows whether it ran or what it cost, so nothing may ask again.
    timeout=(Escalate,),
)


@dataclass(frozen=True)
class Recovery:
    invalid_output: Action = Abstain()
    insufficient_context: Action = Clarify()
    unsupported_claim: Action = Abstain()
    unavailable: Action = Escalate()
    timeout: Action = Escalate()

    def __post_init__(self) -> None:
        for f in fields(self):
            action = getattr(self, f.name)
            if type(action) not in ALLOWED[f.name]:
                names = ", ".join(t.__name__ for t in ALLOWED[f.name])
                raise ValueError(f"RECOVERY {f.name} takes {names}")

    def export(self) -> Data:
        return {
            f.name: dict(vars(getattr(self, f.name)), do=type(v).__name__)
            for f in fields(self)
            for v in [getattr(self, f.name)]
        }

    @staticmethod
    def load(data: Data) -> "Recovery":
        kinds: dict[str, type] = {
            t.__name__: t for t in (Repair, Fallback, Clarify, Abstain, Escalate)
        }
        if set(data) != set(ALLOWED):
            raise ValueError("RECOVERY")
        return Recovery(
            **{
                k: kinds[v["do"]](**{a: b for a, b in v.items() if a != "do"})
                for k, v in data.items()
            }
        )
