"""Host-owned action discovery. A path is a suggestion, never a dispatch token."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from . import Data
from .policy import Policy

Path = tuple[str, ...]


@dataclass(frozen=True)
class Capability:
    snapshot: Callable[[Data], Data | None]
    predict: Callable[[Data], Data | None]


class AdaptivePlanner:
    def __init__(self, policy: Policy, registry: Mapping[str, Capability]):
        self.policy = policy
        self.registry = dict(registry)

    def discover(self, state: Data) -> dict[str, Data]:
        """Trusted, pure builders omit capabilities unavailable to this principal."""
        return {
            name: snap
            for name, cap in self.registry.items()
            if (snap := cap.snapshot(state)) is not None
        }

    def paths(
        self, state: Data, goal: str, *, steps: int = 4, states: int = 128
    ) -> tuple[Path, ...]:
        report = self.policy.rank_actions(
            state,
            goals=[goal],
            proposals=self.discover,
            project=lambda s, name: self.registry[name].predict(s),
            max_steps=steps,
            max_states=states,
        )
        return tuple(tuple(row["path"]) for row in report["ranked"] if row["path"])

    def propose(
        self,
        read: Callable[[], Data],
        goal: str,
        choose: Callable[[tuple[Path, ...]], int],
        attempts: int = 3,
    ) -> Path | None:
        """Expose only reviewed labels. Replan when facts change during selection."""
        for _ in range(attempts):
            options = self.paths(read(), goal)
            if not options:
                return None
            index = choose(options)
            if type(index) is not int or not 0 <= index < len(options):
                raise ValueError("INVALID_PATH")
            if options[index] in self.paths(read(), goal):
                return options[index]
        return None
