"""Run a workflow graph that names its facts, one committed result at a time."""

from collections.abc import Callable
from typing import Any
from . import Data, call
from .journal import Journal


class Flow:
    """Where a run is, how it got there and what it has worked out.

    It keeps `node`, `path`, `generation` and `journal` in `state`, a plain JSON
    object that may hold the host's own fields too. Save it after each commit. A run
    of another program or graph is refused, because its place may mean something else
    here and a request may already have gone out.
    """

    def __init__(
        self,
        graph: Data,
        program: str,
        state: Data | None = None,
        *,
        call: Callable[..., Data] = call,
    ):
        self.graph = graph
        self.call = call
        self.state: Data = {} if state is None else state
        saved = self.state.get("journal")
        self.journal = Journal(graph, program, saved, call=call)
        begun = (
            self.state.get("path")
            or self.state.get("node", graph["entry"]) != (graph["entry"])
        )
        if self.journal.data is not saved and (saved or begun):
            raise ValueError("MIGRATION_REQUIRED Another program or graph saved this")
        for key, start in dict(node=graph["entry"], path=[], generation=0).items():
            self.state.setdefault(key, start)
        self.state["journal"] = self.journal.data

    @property
    def node(self) -> str:
        found: str = self.state["node"]
        return found

    @property
    def role(self) -> str | None:
        """What the current step does, or None once the run has ended."""
        role: str | None = self.graph["nodes"].get(self.node, {}).get("role")
        return role

    def inputs(self) -> Data:
        """What the current step may read."""
        return self.journal.inputs(self.node)

    def commit(
        self,
        tag: str,
        patch: Data | None = None,
        *,
        seen: Data | None = None,
        versions: Data | None = None,
        fingerprint: str | None = None,
        **wake: int,
    ) -> str:
        """Commit the current step's result and return the next step.

        A refresh gives every fact it looked up as `seen`, whichever way it goes, and
        the step says which ones changed. One that leads to a write can't go without.
        Nothing is kept if the graph refuses it.
        """
        node, patch = self.node, dict(patch or {})
        result = self.graph["nodes"].get(node, {}).get("results", {}).get(tag, {})
        provides = result.get("provides", [])
        step: Data = dict(tag=tag, **wake)
        if self.role == "refresh":
            step["changed"] = self.journal.changed(seen or {})
            if lost := set(provides) - (seen or {}).keys():
                raise ValueError(f"SEEN {node}.{tag} looked up {sorted(lost)}")
            patch |= {f: (seen or {})[f] for f in provides}
        elif seen is not None:
            raise ValueError(f"SEEN {node} isn't a refresh")
        after = self.call(
            "validatePath",
            graph=self.graph,
            path=[*self.state["path"], step],
            patch=sorted(k for k, v in patch.items() if v is not None),
        )
        target = self.graph["nodes"].get(after["node"], {})
        if self.role == "refresh" and target.get("role") == "effect" and not seen:
            raise ValueError(f"SEEN {node}.{tag} leads to a write, so it has to look")
        # A tag without results still replaces what the step found before.
        self.journal.record(
            node, tag, patch, versions=versions, fingerprint=fingerprint
        )
        self.journal.forget(set(result.get("invalidates", [])) - set(provides))
        self.state["path"].append(step)
        self.state.update(node=after["node"], generation=after["generation"])
        return self.node

    def reuse(self, *, fingerprint: str | None = None) -> bool:
        """Commit the current step's earlier result again, if it still holds.

        Otherwise nothing happens and the host runs the step.
        """
        if self.node not in self.graph["nodes"]:
            return False
        kept = self.journal.reuse(self.node, fingerprint=fingerprint)
        if not kept:
            return False
        tag, patch = kept
        self.commit(tag, patch, fingerprint=fingerprint)
        return True

    def plan(self, seen: Data | None = None, **more: Any) -> Data:
        """What these facts would change at this point of the run."""
        return self.journal.plan(seen, path=self.state["path"], **more)
