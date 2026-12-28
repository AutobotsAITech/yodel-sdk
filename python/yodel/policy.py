"""One policy, compiled once and kept ready to decide."""

import os
import select
import subprocess
import threading
import time
import tomllib
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from typing import Any

from . import CORE, Data, answer, call, canonical, digest, gather, read
from .builder import identifier
from .restrictions import Restrictions
from .snapshot import (
    declaration,
    declarations,
    starting_usage,
    trusted_decide,
    trusted_intake,
    trusted_parameters,
)


class Core:
    """A yodel-core process that stays open between requests.

    Threads may share one. A request that takes too long ends the process, and the
    next request starts another. Requests only compute, so asking again is safe.
    """

    def __init__(self, timeout: float = 15):
        self.timeout = timeout
        self.process: subprocess.Popen[bytes] | None = None
        self.owner = 0
        self.lock = threading.Lock()

    def start(self) -> subprocess.Popen[bytes]:
        # A forked child must not share its parent's pipes.
        if self.process and self.owner == os.getpid():
            if self.process.poll() is None:
                return self.process
        self.stop()
        self.process = subprocess.Popen(
            [CORE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={}, bufsize=0
        )
        self.owner = os.getpid()
        assert self.process.stdin
        os.set_blocking(self.process.stdin.fileno(), False)
        return self.process

    def stop(self) -> None:
        process, self.process = self.process, None
        if not process:
            return
        for pipe in (process.stdin, process.stdout):
            if pipe:
                pipe.close()
        if self.owner == os.getpid():
            process.kill()
            process.wait()
        else:
            process.returncode = 0  # the parent's to stop, not ours

    def exchange(self, line: bytes) -> bytes:
        process = self.start()
        assert process.stdin and process.stdout
        end = time.monotonic() + self.timeout

        def ready(fd: int, event: int) -> None:
            poll = select.poll()
            poll.register(fd, event)
            if not poll.poll(max(0, end - time.monotonic()) * 1000):
                raise TimeoutError(f"CORE_TIMEOUT {self.timeout:g}s")

        fd, left = process.stdin.fileno(), memoryview(line)
        while left:
            ready(fd, select.POLLOUT)
            left = left[os.write(fd, left) :]
        fd = process.stdout.fileno()
        parts: list[bytes] = []
        while not parts or not parts[-1].endswith(b"\n"):
            ready(fd, select.POLLIN)
            parts.append(os.read(fd, 1 << 16))
            if not parts[-1]:
                raise BrokenPipeError("CORE_STOPPED")
        return b"".join(parts)

    def send(self, line: bytes) -> Data:
        with self.lock:
            for last in (False, True):
                try:
                    return answer(self.exchange(line))
                except BrokenPipeError:
                    self.stop()
                    if last:
                        raise
                except ValueError:
                    raise
                except BaseException:
                    # The reply may still arrive and must not answer a later request.
                    self.stop()
                    raise
        raise AssertionError

    def close(self) -> None:
        with self.lock:
            self.stop()


def stamp(at: datetime | str) -> str:
    """The one way an instant is written: UTC, with milliseconds."""
    if isinstance(at, str):
        return at
    if at.tzinfo is None:
        raise ValueError("INSTANT Give the time a timezone")
    text = at.astimezone(timezone.utc).isoformat(timespec="milliseconds")
    return text.replace("+00:00", "Z")


class Policy:
    """A compiled policy. Make one with `yodel.load` and share it between threads."""

    def __init__(self, bundle: Data, exports: Data, *, timeout: float = 15):
        self.bundle = bundle
        self.exports = exports
        self.digest: str = bundle["semanticDigest"]
        self.warnings = [c for c in bundle["checks"] if c["result"] == "WARNING"]
        self.core = Core(timeout)
        self.head = canonical(dict(exports=exports, program=bundle["semantic"]))[:-1]

    def __enter__(self) -> "Policy":
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self.core.close()

    def ask(self, op: str, **fields: Any) -> Data:
        # The program and exports are the same every time, so encode them once.
        fields = {k: v for k, v in fields.items() if k not in ("program", "exports")}
        rest = canonical(dict(op=op, **fields))
        return self.core.send(self.head + b"," + rest[1:] + b"\n")

    def check(self, op: str, snapshot: Data) -> Data:
        return self.ask(op, **trusted_parameters(self.bundle, self.exports, snapshot))

    def authorize(self, snapshot: Data) -> Data:
        """May this action run now? Returns the verdict and the rules behind it."""
        decision: Data = self.check("authorize", snapshot)["decision"]
        return decision

    def evaluate(self, snapshot: Data) -> Data:
        """`authorize`, plus the chosen proposal, its operation and fingerprint."""
        return self.check("evaluate", snapshot)

    def assess(self, snapshot: Data) -> Data:
        """Rank once and explain each proposal without returning its contents.

        This advisory view cannot authorize a dispatch. Recheck the selected
        proposal on fresh state. A batch-wide source fault blocks every choice.
        """
        offers = snapshot["candidates"]
        if len(offers) > 256 or snapshot.get("search"):
            raise ValueError("ASSESS_PROPOSALS")
        batch = self.check("assess", snapshot)
        decision = batch["decision"]
        ranking = batch.get("ranking", [])
        allowed = ("ALLOW", "NEEDS_APPROVAL")
        rows = []
        # The core checks claims and approval fingerprints on the winner.
        # Evaluate each other offer in isolation with exactly the same facts.
        blocked = decision["verdict"] == "BLOCKED" or any(
            r[0] == "delegation.scope" for r in decision["reasons"]
        )
        for i, proposal in enumerate(offers):
            judged = decision
            if not blocked and (len(offers) > 1 and proposal != batch["selected"]):
                single = dict(snapshot, candidates=[proposal])
                judged = self.check("assess", single)["decision"]
            rows.append(
                dict(index=i, verdict=judged["verdict"], reasons=judged["reasons"])
            )
        # Never substitute another proposal for a refusal or unknown outcome.
        passing = (
            [row for row in ranking if rows[row["index"]]["verdict"] in allowed]
            if decision["verdict"] in allowed
            else []
        )
        return dict(
            verdict=decision["verdict"],
            reasons=decision["reasons"],
            candidates=rows,
            ranking=passing,
            tieBreak=batch.get("tieBreak") or [],
        )

    def selection_report(self, snapshot: Data) -> Data:
        """A redacted advisory view. A selected offer can still require consent."""
        report = self.assess(snapshot)
        eligible = [row["index"] for row in report["ranking"]]
        return dict(
            eligible=eligible,
            selected=eligible[0] if eligible else None,
            verdict=report["verdict"],
            candidates=report["candidates"],
        )

    def verify(self, snapshot: Data) -> Data:
        """Does the receipt prove the action succeeded?"""
        return self.check("verify", snapshot)

    def plan(
        self, name: str, steps: Iterable[Data], approvals: Iterable[Data] = ()
    ) -> Data:
        """Judge every step of a plan together. `yodel.plan.Plan` calls this.

        Give one snapshot for each step, in order, with the proposal to use.
        """
        checked = [
            trusted_parameters(self.bundle, self.exports, s)["snapshot"] for s in steps
        ]
        return self.ask(
            "plan", plan=self.full(name), steps=checked, approvals=[*approvals]
        )

    def undo(
        self,
        name: str,
        step: str,
        snapshot: Data,
        *,
        consent: Data,
        fingerprint: str,
        paid: str,
    ) -> Data:
        """Decide whether the yes to a plan covers undoing one of its steps."""
        checked = trusted_parameters(self.bundle, self.exports, snapshot)
        return self.ask(
            "planUndo",
            plan=self.full(name),
            step=step,
            snapshot=checked["snapshot"],
            consent=consent,
            fingerprint=fingerprint,
            paid=paid,
        )

    def full(self, name: str) -> str:
        for id in declarations(self.bundle, "plan"):
            if name in (id, id.rsplit(".", 1)[1]):
                return id
        raise ValueError(f"NAME_UNKNOWN plan {name}")

    def reasons(self, decision: Data) -> list[Data]:
        """Each rule behind a decision, its code and the words the policy gives it.

        `because` is None for a rule without words. A rule that couldn't be checked
        isn't the same as one that refused, so look at the code before showing it.
        """
        words = self.bundle.get("messages", {})
        return [
            dict(rule=rule, code=code, because=words.get(rule))
            for rule, code in decision["reasons"]
        ]

    def feedback(
        self, decision: Data, *, alternatives: Iterable[tuple[str, Data]] = ()
    ) -> Data:
        """Explain a refusal and check host-supplied, single-proposal alternatives.

        Only supply labels and rule wording safe for the recipient. Suggestions
        are advisory. Reauthorize the chosen proposal against current facts.
        """
        verdict = decision["verdict"]
        messages = [
            reason["because"]
            for reason in self.reasons(decision)
            if reason["because"]
            and reason["code"] in ("REQUIREMENT_FAILED", "APPROVAL_REQUIRED")
        ]
        allowed = []
        if verdict == "DENY":
            for label, snapshot in alternatives:
                if len(snapshot["candidates"]) != 1:
                    raise ValueError("EXPECTED_ONE_CANDIDATE")
                if self.authorize(snapshot)["verdict"] == "ALLOW":
                    allowed.append(label)
        return dict(verdict=verdict, messages=messages, alternatives=allowed)

    def rank_actions(
        self,
        state: Data,
        *,
        goals: Iterable[str],
        proposals: Callable[[Data], Mapping[str, Data]],
        project: Callable[[Data, str], Data | None],
        max_steps: int = 4,
        max_states: int = 128,
    ) -> Data:
        """Find short permitted paths to a goal action using pure host callbacks.

        proposals maps unique labels to single-candidate snapshots. project
        predicts the next state, or returns None for an unknown effect. The
        step bound includes the goal. Recheck each action against live facts.
        """
        if type(max_steps) is not int or max_steps < 1:
            raise ValueError("STEPS")
        if type(max_states) is not int or max_states < 1:
            raise ValueError("STATES")
        targets = {goals} if isinstance(goals, str) else set(goals)
        if not targets or any(not isinstance(g, str) or not g for g in targets):
            raise ValueError("GOALS")

        # Explore each distinct state at its least depth, including states
        # reached through several different first actions.
        root = canonical(state)
        seen = {root}
        pending = deque([(root, state, 0)])
        incoming: dict[bytes, list[tuple[bytes, str]]] = defaultdict(list)
        first: dict[str, bytes | None] = {}
        paths: dict[bytes, list[str]] = {}
        checks = unknown = 0
        truncated = False
        while pending:
            key, current, depth = pending.popleft()
            options = proposals(deepcopy(current))
            if any(not isinstance(label, str) or not label for label in options):
                raise ValueError("ACTION_LABEL")
            for label, snapshot in sorted(options.items()):
                if len(snapshot["candidates"]) != 1:
                    raise ValueError("EXPECTED_ONE_CANDIDATE")
                checks += 1
                if self.authorize(snapshot)["verdict"] != "ALLOW":
                    continue
                if key == root:
                    first[label] = None
                if label in targets:
                    paths.setdefault(key, [label])
                    continue
                if depth + 1 >= max_steps:
                    continue
                after = project(deepcopy(current), label)
                if after is None:
                    unknown += 1
                    continue
                child = canonical(after)
                if child not in seen:
                    if len(seen) == max_states:
                        truncated = True
                        continue
                    seen.add(child)
                    pending.append((child, deepcopy(after), depth + 1))
                incoming[child].append((key, label))
                if key == root:
                    first[label] = child

        # A reverse breadth-first pass finds one shortest suffix for every
        # explored state. Self-loops and converging branches retain their costs.
        queue = deque(paths)
        while queue:
            child = queue.popleft()
            for parent, label in incoming[child]:
                if parent not in paths:
                    paths[parent] = [label, *paths[child]]
                    queue.append(parent)

        ranked: list[Data] = []
        for label, successor in first.items():
            path = [label] if label in targets else []
            if (
                successor is not None
                and successor in paths
                and len(paths[successor]) < max_steps
            ):
                path = [label, *paths[successor]]
            ranked.append(dict(action=label, steps=len(path) or None, path=path))
        ranked.sort(key=lambda row: (row["steps"] or max_steps + 1, row["action"]))
        best = ranked[0]["path"] if ranked else []
        return dict(
            ranked=ranked,
            recommended=best[0] if best else None,
            prerequisites=best[:-1],
            states=len(seen),
            checks=checks,
            unknown=unknown,
            truncated=truncated,
        )

    def mentions(self, result: Data, approval: str | None = None) -> list[str]:
        """What the policy wants whoever approves this to be told, in its own words.

        Show it with the proposal. The yes covers it. `approval` leaves out what is
        for the people another approval asks.
        """
        words = self.bundle.get("messages", {})
        return [
            words[mention]
            for asked, mention in result.get("mentions", [])
            if approval in (None, asked)
        ]

    def decide(
        self, decision: str, state: Data, *, instant: datetime | str, tenant: str
    ) -> Data:
        """Choose an outcome. This plans the next step and authorizes nothing."""
        return trusted_decide(
            self.bundle,
            self.exports,
            decision,
            state,
            instant=stamp(instant),
            tenant=tenant,
            call=self.ask,
        )

    def intake(self, request: Data, tenant: str) -> Data:
        return trusted_intake(self.bundle, self.exports, request, tenant)

    def usage(self, **used: int | str) -> Data:
        """Zero for every budget the policy sets, then what has been used so far."""
        return starting_usage(self.bundle, self.exports, **used)

    def fact(
        self,
        name: str,
        rows: Iterable[Data],
        *,
        at: datetime | str,
        subject: Any = None,
        recorded: datetime | str | None = None,
        valid_until: datetime | str | None = None,
        version: int | None = None,
        evidence: str | None = None,
    ) -> Data:
        """The rows one fact returned and when its issuer was asked.

        Name the `subject` if you asked about just one, and pass a list of these
        for the fact. No rows then means that the subject has none.
        """
        more = dict(
            subject=subject,
            recorded=recorded and stamp(recorded),
            validUntil=valid_until and stamp(valid_until),
            version=None if version is None else str(version),
            evidence=evidence,
        )
        for id, fact in declarations(self.bundle, "fact").items():
            if id.rsplit(".", 1)[1] == name:
                return dict(issuer=fact["from"], observed=stamp(at), rows=[*rows]) | {
                    k: v for k, v in more.items() if v is not None
                }
        raise ValueError(f"NAME_UNKNOWN fact {name}")

    def snapshot(
        self,
        *,
        tenant: str,
        principal: str,
        request: Data,
        candidates: list[Data],
        history: Data,
        now: datetime | str,
        deadline: datetime | str,
        trusted: bool,
        facts: Data | None = None,
        usage: Data | None = None,
        approvals: Iterable[Data] = (),
        **more: Any,
    ) -> Data:
        """Collect what the host knows into the form a decision needs.

        `trusted` says that the host, not the model, looked these values up.
        """
        key = declaration(self.bundle, "goal")["subject"].split(".")[1]
        return (
            dict(
                tenant=tenant,
                principal=principal,
                request=request,
                subject=request[key],
                epoch="1",
                instant=stamp(now),
                cutoff=stamp(now),
                deadline=stamp(deadline),
                history=history,
                trusted=trusted,
                candidates=candidates,
                evidence=[digest(c) for c in candidates],
                facts=facts or {},
                # An omitted meter blocks the action, so never fill in a zero here.
                usage=usage or {},
                approvals=[*approvals],
            )
            | more
        )

    def approval(
        self,
        result: Data,
        role: str,
        *,
        at: datetime | str,
        rule: str | None = None,
        person: str | None = None,
        answer_id: str | None = None,
    ) -> Data:
        """Record that `role` said yes to exactly what `evaluate` returned."""
        if role not in self.exports["roles"]:
            raise ValueError(f"NAME_UNKNOWN role {role}")
        identity: Data = {}
        if any(x is not None for x in (rule, person, answer_id)):
            if not all(
                isinstance(x, str) and x.strip() for x in (rule, person, answer_id)
            ):
                raise ValueError("APPROVAL_IDENTITY")
            if rule not in result.get("reviewers", {}):
                raise ValueError("APPROVAL_RULE")
            identity = dict(rule=rule, person=person, answerId=answer_id)
        return dict(
            **identity,
            role=f"{self.exports['module']}.{role}",
            issued=stamp(at),
            fingerprint=result["fingerprint"],
            declined=False,
            revoked=False,
            used=False,
        )


def sources(path: str | Path) -> Data:
    """What to compile for a folder, or for one `.yodel` file in it."""
    path = Path(path).resolve()
    file = "module.yodel"
    if path.is_file():
        path, file = path.parent, path.name
    if not (path / file).is_file():
        raise FileNotFoundError(f"No {file} in {path}")
    name = path.name
    if (path / "yodel.toml").is_file():
        name = tomllib.loads(read(path, "yodel.toml").decode())["id"]
    for part in name.split("."):
        identifier(part)
    source = None if file == "module.yodel" else read(path, file).decode()
    return gather(path, name, source, file)


def load(
    path: str | Path,
    *,
    timeout: float = 15,
    restrictions: "Restrictions | None" = None,
    strict_arithmetic: bool = False,
) -> Policy:
    """Compile the policy in a folder. Raises `CompileError` if it has mistakes."""
    found = sources(path)
    if restrictions is not None:
        found["restrictions"] = restrictions.checked(found)
    if strict_arithmetic:
        found["strictArithmetic"] = True
    return Policy(call("compile", **found), found["exports"], timeout=timeout)
