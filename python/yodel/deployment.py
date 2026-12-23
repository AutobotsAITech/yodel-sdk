"""Explicit trusted deployment registrations, never discovered from package code."""

from typing import Any
from dataclasses import dataclass
from . import Data, canonical, decode, digest
from .models import Binding


class Registry:
    def __init__(self, tenant: str, pins: dict[str, str], *, live_models: bool = False):
        """`live_models` lets a pinned model be a real one. Everything that can write
        stays in the sandbox either way."""
        self.tenant = tenant
        self.live_models = live_models
        self.pins = dict(pins)
        self._entries: dict[str, tuple[str, Any]] = {}

    def _add(self, kind: str, name: str, descriptor: Data, implementation: Any) -> None:
        key = kind + "." + name
        environments = {"sandbox"}
        if kind == "model" and self.live_models:
            environments.add("live")
        if (
            set(descriptor) != {"scope", "version", "identity", "digest", "environment"}
            or descriptor["scope"] != self.tenant
            or not all(type(x) is str and x for x in descriptor.values())
            or descriptor["environment"] not in environments
        ):
            raise ValueError("DEPLOYMENT")
        revision = digest(descriptor)
        if self.pins.get(key) != revision:
            raise ValueError("UNPINNED " + key)
        if key in self._entries and self._entries[key][1] is not implementation:
            raise ValueError("CONFLICT " + key)
        self._entries[key] = (revision, implementation)

    def resolve(self, kind: str, name: str, revision: str) -> Any:
        key = kind + "." + name
        if key not in self._entries or self._entries[key][0] != revision:
            raise ValueError("UNREGISTERED " + key)
        return self._entries[key][1]

    def catalog(self, name: str, descriptor: Data, implementation: Any) -> None:
        self._add("catalog", name, descriptor, implementation)

    def facts(self, name: str, descriptor: Data, implementation: Any) -> None:
        self._add("facts", name, descriptor, implementation)

    def handler(self, name: str, descriptor: Data, implementation: Any) -> None:
        self._add("handler", name, descriptor, implementation)

    def runner(self, name: str, descriptor: Data, implementation: Any) -> None:
        self._add("runner", name, descriptor, implementation)

    def model(self, name: str, descriptor: Data, binding: Binding) -> None:
        """Say which models a profile means. The pin covers each model, its price and
        the order to try them in. One that can reach a provider needs a live descriptor."""
        if descriptor.get("digest") != binding.digest or (
            binding.live and descriptor.get("environment") != "live"
        ):
            raise ValueError("DEPLOYMENT")
        self._add("model", name, descriptor, binding)

    def adapter(self, name: str, descriptor: Data, implementation: Any) -> None:
        self._add("adapter", name, descriptor, implementation)

    def issuer(self, name: str, descriptor: Data, implementation: Any) -> None:
        self._add("issuer", name, descriptor, implementation)


@dataclass(frozen=True)
class ProposedCall:
    action: str
    arguments: Data


@dataclass(frozen=True)
class Clarify:
    code: str
    options: list[str]


@dataclass(frozen=True)
class Finish:
    output: Data
    evidence: list[str]


@dataclass(frozen=True)
class Abstain:
    reason: str


def validate_reply(
    reply: Data,
    *,
    handles: set[str],
    tools: set[str],
    codes: set[str],
    limit: int = 16384,
) -> Data:
    wire = canonical(reply)
    if len(wire) > limit:
        raise ValueError("SIZE")
    result = decode(wire)
    cls = {t.__name__: t for t in [ProposedCall, Clarify, Finish, Abstain]}.get(
        result.get("tag")
    )
    if not cls or set(result) != {"tag", *cls.__annotations__}:
        raise ValueError("REPLY_SCHEMA")
    for key, ty in cls.__annotations__.items():
        value = result[key]
        if ty == list[str]:
            if type(value) is not list or any(
                type(x) is not str or x not in handles for x in value
            ):
                raise ValueError("CITATION")
        elif type(value) is not (dict if ty == Data else ty):
            raise ValueError("REPLY_SCHEMA")
    if cls is ProposedCall and result["action"] not in tools:
        raise ValueError("FORBIDDEN_TOOL")
    if cls is Clarify and result["code"] not in codes:
        raise ValueError("CLARIFICATION")
    return result
