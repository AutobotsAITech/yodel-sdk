"""What a run worked out and from what, so a change redoes only what it has to."""

from copy import deepcopy
from collections.abc import Callable, Iterable
from . import Data, call, digest


class Journal:
    """Results of one run, each with the digests of everything its node read.

    `data` is plain JSON. Save it with the run and pass it back to resume. Results
    of another program or graph are dropped, because they may mean something else.
    Values are copied in and out, so nobody can change one behind its digest.
    """

    def __init__(
        self,
        graph: Data,
        program: str,
        data: Data | None = None,
        *,
        call: Callable[..., Data] = call,
    ):
        if not graph.get("facts"):
            raise ValueError("UNTRACKED The graph doesn't say which fields hold facts")
        self.graph = graph
        self.call = call
        made_by = digest([program, graph])
        if not data or data["program"] != made_by:
            data = dict(program=made_by, fields={})
        self.data: Data = data

    @property
    def fields(self) -> Data:
        found: Data = self.data["fields"]
        return found

    def inputs(self, node: str) -> Data:
        """What this node may read, and nothing else.

        Give a node only this. A result that depends on anything more would still
        look current after that changed.
        """
        needs = self.graph["nodes"][node].get("requires", [])
        if lost := [f for f in needs if f not in self.fields]:
            raise ValueError(f"REQUIRES {node} {', '.join(lost)}")
        return {f: deepcopy(self.fields[f]["value"]) for f in needs}

    def record(
        self,
        node: str,
        tag: str,
        patch: Data,
        *,
        versions: Data | None = None,
        fingerprint: str | None = None,
    ) -> None:
        """Keep a committed result.

        Give the content of a fact without when it was seen, so that seeing the
        same thing later isn't a change. Give an approval's `fingerprint`.
        """
        n = self.graph["nodes"][node]
        provides = n.get("results", {}).get(tag, {}).get("provides", [])
        if lost := [f for f in provides if patch.get(f) is None]:
            raise ValueError(f"PROVIDES {node}.{tag} {', '.join(lost)} was not set")
        # An early exit may come before everything the node needs is there.
        read = self.inputs(node) if provides else {}
        self.forget(
            f for f, e in self.fields.items() if e["node"] == node and f not in provides
        )
        for field in provides:
            fact = field in self.graph["facts"]
            entry = dict(
                node=node,
                tag=tag,
                value=deepcopy(patch[field]),
                digest=digest(patch[field]),
                inputs={} if fact else {f: self.fields[f]["digest"] for f in read},
            )
            if fact and versions and field in versions:
                entry["version"] = str(versions[field])
            if n["role"] == "approval":
                entry["fingerprint"] = fingerprint
            self.fields[field] = entry

    def forget(self, fields: Iterable[str]) -> None:
        """Drop results, and whatever was worked out from them."""
        lost = set(fields)
        while (
            more := {f for f, e in self.fields.items() if lost & e["inputs"].keys()}
            - lost
        ):
            lost |= more
        for f in lost:
            self.fields.pop(f, None)

    def changed(self, seen: Data) -> list[str]:
        """Which of these facts differ from what the run has relied on.

        Put this on a refresh step as `changed`. The transition check then refuses
        a write if any of them was behind the review.
        """
        return sorted(
            f
            for f, v in seen.items()
            if self.fields.get(f, {}).get("digest") != digest(v)
        )

    def plan(
        self,
        seen: Data | None = None,
        *,
        versions: Data | None = None,
        path: Iterable[Data] = (),
        fingerprint: str | None = None,
    ) -> Data:
        """What `seen` changes: the results to redo, and whether consent stands.

        This runs nothing. `fingerprint` is what `evaluate` gave for the proposal as
        it is now, and `path` the steps committed so far.
        """
        observed = {
            f: dict(digest=digest(v), version=(versions or {}).get(f))
            for f, v in (seen or {}).items()
        }
        for f in observed.values():
            f["version"] = None if f["version"] is None else str(f["version"])
        return self.call(
            "replan",
            graph=self.graph,
            artifacts={
                f: {k: v for k, v in e.items() if k != "value"}
                for f, e in self.fields.items()
            },
            observed=observed,
            path=list(path),
            fingerprint=fingerprint,
        )

    def reuse(
        self, node: str, *, fingerprint: str | None = None
    ) -> tuple[str, Data] | None:
        """The tag and patch to commit again without running the node, if it can be.

        Only a step that works something out, or an approval of the same terms, can
        be reused. Reviews, lookups and writes always run. An approval needs the
        `fingerprint` of the proposal as it is now. The evaluator still has to accept
        it, because it may have expired or been used.
        """
        n = self.graph["nodes"][node]
        if n["role"] != "approval" and (n["role"] != "compute" or n["tools"]):
            return None
        kept = {f: e for f, e in self.fields.items() if e["node"] == node}
        if not kept:
            return None
        if n["role"] == "approval" and (
            fingerprint is None
            or any(e["fingerprint"] != fingerprint for e in kept.values())
        ):
            return None
        results = self.plan(fingerprint=fingerprint)["results"]
        if any(results[f]["status"] != "VALID" for f in kept):
            return None
        tag = next(iter(kept.values()))["tag"]
        return tag, {f: deepcopy(e["value"]) for f, e in kept.items()}


def explain(plan: Data) -> str:
    """Which change caused a replan, what it reaches and what it leaves alone."""
    if not plan["changes"] and plan["action"] == "NONE":
        return "Nothing changed."
    lines = []
    for c in plan["changes"]:
        known = c["from"] is not None and c["to"] is not None
        moved = f" from version {c['from']} to {c['to']}" if known else ""
        lines.append(f"{c['fact']} changed{moved}.")
    if plan["action"] == "RECONCILE":
        return "\n".join(
            [
                *lines,
                "A request may have been sent. Find out what happened to it first.",
            ]
        )
    if plan["action"] == "SETTLED":
        return "\n".join([*lines, "The request is settled, so nothing runs again."])
    done = {"STALE": "Redo", "WAITING": "Check"}
    kept = []
    new = {c["field"] for c in plan["changes"]}
    for field, r in plan["results"].items():
        if field in plan["consent"] or field in new:
            continue
        if r["status"] == "VALID":
            kept.append(field)
        else:
            lines.append(f"{done[r['status']]} {field}: {' → '.join(r['because'])}")
    said = dict(
        KEEP="It still covers the same terms.",
        PENDING="It stands if the new proposal has the same terms.",
        RENEW="Ask again, because the terms changed.",
    )
    lines += [f"{field}: {said[c]}" for field, c in plan["consent"].items()]
    if kept:
        lines.append("Keep " + ", ".join(kept))
    return "\n".join(lines)
