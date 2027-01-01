"""Authenticated, additive restrictions for one task. All money in USD cents."""

from dataclasses import asdict, dataclass
from . import Data, digest


@dataclass(frozen=True)
class Restriction:
    issuer: str
    expires: int
    cap: int | None = None
    deny: str | None = None
    require: tuple[str, str, str] | None = None  # action, candidate field, exact text


@dataclass(frozen=True)
class Context:
    scope: tuple[str, str, str]  # tenant, principal, task
    rules: tuple[Restriction, ...] = ()

    def __post_init__(self) -> None:
        if (
            type(self.scope) is not tuple
            or len(self.scope) != 3
            or not all(type(x) is str and x.strip() for x in self.scope)
        ):
            raise ValueError("SCOPE")

    def add(
        self, rule: Restriction, *, actor: str, now: int, schema: dict[str, set[str]]
    ) -> "Context":
        """Host authenticates and authorizes actor for this scope before calling."""
        if (
            not actor
            or actor != rule.issuer
            or type(rule.expires) is not int
            or rule.expires <= now
        ):
            raise ValueError("SOURCE_OR_EXPIRY")
        if rule.cap is not None and (type(rule.cap) is not int or rule.cap < 0):
            raise ValueError("CAP")
        if rule.deny is not None and rule.deny not in schema:
            raise ValueError("ACTION")
        if rule.require is not None:
            if (
                type(rule.require) is not tuple
                or len(rule.require) != 3
                or not all(type(x) is str and x for x in rule.require)
            ):
                raise ValueError("CLAUSE")
            name, field, _ = rule.require
            if field not in schema.get(name, set()):
                raise ValueError("FIELD")
        if rule.cap is rule.deny is rule.require is None:
            raise ValueError("EMPTY")
        return Context(self.scope, self.rules + (rule,))

    def version(self, now: int) -> str:
        return digest([asdict(self), [r.expires > now for r in self.rules]])

    def permits(self, action: str, candidate: Data, total: int, now: int) -> bool:
        if type(total) is not int or total < 0:
            raise ValueError("TOTAL")
        for rule in self.rules:
            if rule.expires <= now:
                continue
            if rule.deny == action or (rule.cap is not None and total > rule.cap):
                return False
            if rule.require:
                name, field, value = rule.require
                if name == action and candidate.get(field) != value:
                    return False
        return True
