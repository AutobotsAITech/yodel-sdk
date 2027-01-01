"""Score permitted paths and run one independent wave through trusted controllers."""

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from threading import Lock

from . import Data
from .adaptive import AdaptivePlanner, Capability, Path
from .adaptive_control import Controller
from .adaptive_goals import Goals


class Strategy:
    """Online success rates with a uniform prior, tied by path cost and length."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, Path], tuple[int, int]] = {}
        self._lock = Lock()

    def observe(self, goal: str, path: Path, success: bool) -> None:
        if type(success) is not bool:
            raise ValueError("OUTCOME")
        with self._lock:
            wins, total = self._counts.get((goal, path), (1, 2))
            self._counts[goal, path] = (wins + int(success), total + 1)

    def select(
        self, goal: str, paths: tuple[Path, ...], cost: Callable[[Path], int]
    ) -> int:
        with self._lock:
            history = self._counts.copy()

        def score(i: int) -> tuple[Fraction, int, int, Path]:
            path = paths[i]
            rate = Fraction(*history.get((goal, path), (1, 2)))
            return -rate, cost(path), len(path), path

        return min(range(len(paths)), key=score)


@dataclass(frozen=True)
class Route:
    controller: Controller
    resources: frozenset[str]
    fresh: Callable[[], Data]
    gateway: Callable[[str, Data, Data], Data]
    request: str
    version: str
    action: str


def wave(
    graph: Goals,
    routes: Mapping[tuple[str, str], Route],
    strategy: Strategy,
    cost: Callable[[str, Path], int],
    workers: int = 4,
) -> dict[str, Data | Exception]:
    """Single scheduler. Select at most one step per task and disjoint resource set."""
    if type(workers) is not int or not 1 <= workers <= 32:
        raise ValueError("WORKERS")
    batch: dict[str, Route] = {}
    busy: set[str] = set()
    tasks: set[tuple[str, str, str]] = set()
    for name in graph.ready():
        goal = graph.goals[name]
        planner = goal.planner

        def guarded(label: str, cap: Capability) -> Capability:
            route = routes[name, label]
            if route.controller.policy is not planner.policy or not route.resources:
                raise ValueError("ROUTE")

            def filtered(state: Data) -> Data | None:
                snap = cap.snapshot(state)
                if snap is None or snap.get("action") != route.action:
                    return None
                return snap if route.controller.available(snap) else None

            return Capability(filtered, cap.predict)

        search = AdaptivePlanner(
            planner.policy, {k: guarded(k, v) for k, v in planner.registry.items()}
        )
        path = search.propose(
            goal.read,
            goal.target,
            lambda paths: strategy.select(name, paths, lambda p: cost(name, p)),
        )
        if not path:
            continue
        route = routes[name, path[0]]
        if route.resources & busy or route.controller.scope in tasks:
            continue
        busy.update(route.resources)
        tasks.add(route.controller.scope)
        batch[name] = route
        if len(batch) == workers:
            break

    def run(route: Route) -> Data | Exception:
        def fresh() -> Data:
            snap = route.fresh()
            if snap["action"] != route.action:
                raise ValueError("WRONG_ACTION")
            return snap

        try:
            return route.controller.execute(
                route.request, route.version, fresh, route.gateway
            )
        except Exception as error:
            # Preserve sibling outcomes even when one provider times out.
            return error

    if not set(batch).issubset(graph.ready()):
        raise ValueError("STALE_GOALS")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(zip(batch, pool.map(run, batch.values()), strict=True))
