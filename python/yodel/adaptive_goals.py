"""Runtime composition of independently verified, host-owned goals."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from graphlib import TopologicalSorter

from . import Data
from .adaptive import AdaptivePlanner, Path


@dataclass(frozen=True)
class Goal:
    planner: AdaptivePlanner
    target: str
    read: Callable[[], Data]
    proof: Callable[[], Data | None]
    matches: Callable[[Data], bool]
    requires: tuple[str, ...] = ()

    def verified(self) -> bool:
        # None means safe to plan. An unresolved operation must stop the run.
        snap = self.proof()
        if snap is None:
            return False
        if (
            self.matches(snap) is not True
            or self.planner.policy.verify(snap)["decision"]["verdict"] != "ALLOW"
        ):
            raise ValueError("UNVERIFIED_RESULT")
        return True


class Goals:
    def __init__(self, goals: Mapping[str, Goal]):
        self.goals = dict(goals)
        if not self.goals or any(
            not name
            or goal.target not in goal.planner.registry
            or set(goal.requires) - self.goals.keys()
            for name, goal in self.goals.items()
        ):
            raise ValueError("GOAL_GRAPH")
        self.order = tuple(
            TopologicalSorter(
                {k: v.requires for k, v in self.goals.items()}
            ).static_order()
        )

    def ready(self) -> tuple[str, ...]:
        done: set[str] = set()
        pending = []
        for name in self.order:
            goal = self.goals[name]
            if done.issuperset(goal.requires):
                if goal.verified():
                    done.add(name)
                else:
                    pending.append(name)
        return tuple(pending)

    def complete(self) -> bool:
        return not self.ready()

    def propose(
        self, name: str, choose: Callable[[tuple[Path, ...]], int]
    ) -> Path | None:
        if name not in self.ready():
            raise ValueError("NOT_READY")
        goal = self.goals[name]
        return goal.planner.propose(goal.read, goal.target, choose)
