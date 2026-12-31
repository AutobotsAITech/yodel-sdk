"""Carry a request from proposal to proven outcome, so that no application has to.

The policy decides. An `Application` talks to the outside world. `Runner` does what is
in between: the order of the steps, claims, approvals, sending, recovery and the final
status. It follows the standard workflow `LookAskAct version 1`.
"""

import logging
import time
import uuid
from contextlib import AbstractContextManager, nullcontext
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, NoReturn, final

from . import Data, canonical, digest
from .describe import record_view
from .flow import Flow
from .intent import IntentContract
from .plan import Plan
from .policy import Policy, stamp
from .primitives import valid
from .runs import Conflict, MemoryStore, Record, Store
from .snapshot import (
    check_candidate,
    connector,
    declaration,
    declarations,
    limits,
    provider_payload,
)

log = logging.getLogger("yodel.runner")

WAITING, DONE, STOPPED = "WAITING", "DONE", "STOPPED"
HANDED_OVER, SETTLED = "HANDED_OVER", "SETTLED"

# How long to wait after each trace. The last one repeats.
PACE = tuple(timedelta(seconds=s) for s in (10, 60, 300, 1800, 7200))
# The steps of LookAskAct version 1. A runner refuses any other graph.
STEPS: dict[str, set[str]] = dict(
    look={"found", "nothing"},
    choose={"picked", "none"},
    review={"ready", "ask", "refused"},
    approve={"yes", "no", "another", "pending"},
    refresh={"same", "changed", "blocked"},
    act={"sent", "lost", "refused"},
    verify={"proven", "pending", "unresolved"},
    recover={"found", "never", "pending", "unresolved"},
    wait={"answer", "proof", "trace", "expired"},
)
# Budgets a runner can count. A policy that sets another one is refused, because
# usage that nobody counts isn't zero.
COUNTED = set("writes steps interruptions reads elapsedSeconds spend liability".split())
PASSING = ("ALLOW", "NEEDS_APPROVAL")
PROPOSALS = 256


# What an application answers.


@dataclass(frozen=True)
class Observation:
    """Rows with the system of record's original time and version."""

    rows: list[Data]
    issuer: str
    observed: str
    version: int
    valid_until: str
    complete: bool


@dataclass(frozen=True)
class Accepted:
    """The provider has the request. It proves nothing yet."""


@dataclass(frozen=True)
class Refused:
    """The provider definitely did nothing and never will for this operation."""

    reason: str = ""


@dataclass(frozen=True)
class NotSeen:
    """The provider doesn't know the operation, or can't say. It may still arrive."""


@dataclass(frozen=True)
class Final:
    """A receipt that won't change any more. If it proves nothing, a person is next."""

    receipt: Data


# What an application is given.


class Request(Mapping[str, Any]):
    """The fields that were asked for, as the policy reads them, and who asked.

    `context` is what the application passed to `start` for itself. No rule reads it.
    `declined` has the proposals that somebody asked to replace.
    """

    def __init__(
        self,
        fields: Data,
        *,
        key: str,
        action: str,
        by: str,
        context: Data,
        declined: list[Data],
    ):
        self.fields = fields
        self.key, self.action, self.by = key, action, by
        self.context, self.declined = context, declined

    def __getitem__(self, name: str) -> Any:
        return self.fields[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self.fields)

    def __len__(self) -> int:
        return len(self.fields)


@dataclass(frozen=True)
class Question:
    """What a person has to answer. The ID stands for these terms and no others."""

    id: str
    key: str
    role: str
    action: str
    text: str
    proposal: Data
    asked: str
    rule: str | None = None


@dataclass(frozen=True)
class Order:
    """The full proposal is for the trusted adapter. Only payload goes on the wire.

    Give the provider `operation` as its idempotency key.
    """

    operation: str
    action: str
    proposal: Data
    key: str
    by: str
    payload: Data
    conditions: Data | None = None
    deadline: str | None = None


class Application:
    """One policy's connection to the outside world. Implement the first six.

    Every value is a copy, so changing one changes nothing the runner has kept. An
    exception from `send` counts as a lost reply. From any other method, it leaves
    the run where it was, to be tried again.
    """

    def look(self, fact: str, key: Data) -> list[Data] | Observation:
        """Ask the system of record for this fact's rows about one key."""
        raise NotImplementedError

    def propose(self, request: Request, facts: dict[str, list[Data]]) -> list[Data]:
        """List what could be done. A model may write this. The policy judges it."""
        raise NotImplementedError

    def describe(self, proposal: Data) -> str:
        """Put a proposal in words that the person who approves can check."""
        raise NotImplementedError

    def ask(self, question: Question) -> None:
        """Deliver a question and return. After a crash the same one may come again."""
        raise NotImplementedError

    def send(self, order: Order) -> Accepted | Refused | None:
        """Ask the provider once. Don't retry. Return None if the reply was lost."""
        raise NotImplementedError

    def trace(self, operation: str) -> Data | Final | NotSeen | Refused:
        """Look an operation up at the provider, without changing anything."""
        raise NotImplementedError

    def choose(self, request: Request, passing: list[Data]) -> Data | None:
        """Prefer one of the proposals the policy accepts, listed best first.

        Leave this out to take the first. So does any answer that isn't on the list.
        """
        return None


@dataclass(frozen=True)
class Run:
    """A copy of where a run is. Read it again after the runner has worked."""

    id: str
    key: str
    action: str
    by: str
    status: str
    # What a run that is WAITING waits for: work, an answer, a receipt or a reply.
    waits_for: str | None
    request: Data
    context: Data
    proposal: Data | None
    questions: tuple[Question, ...]
    operation: str | None
    receipt: Data | None
    # Why nothing was sent, or why a person is needed: rule, code, because, count.
    reasons: tuple[Data, ...]
    # The last exception from the application, until a later try succeeds.
    problem: str | None
    # Every answer, withdrawal and settlement, with who and when.
    history: tuple[Data, ...]


@dataclass(frozen=True)
class Preview:
    """What a request would find now. Nothing is saved, claimed or sent."""

    # Everything that was proposed, and what the policy accepts of it, best first.
    proposals: tuple[Data, ...]
    passing: tuple[Data, ...]
    # Why it refused the others.
    reasons: tuple[Data, ...]
    judge: Callable[[Data], Data]

    def snapshot(self, proposal: Data) -> Data:
        """The proposal with the facts behind it, for `Plan.review`."""
        return self.judge(proposal)


def refuse(code: str, why: str) -> NoReturn:
    raise ValueError(f"{code} {why}")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


@final
class Runner:
    """Works on every run of one policy. Several workers may share a store.

    `work` advances the runs that are due and returns those it moved. Call it from a
    loop, a timer or after an answer. `lease` is how many seconds a worker may keep a
    run before another one may take it over, so it has to exceed a provider's timeout.
    """

    def __init_subclass__(cls) -> None:
        raise TypeError("RUNNER_FINAL An application can't change the steps")

    def __init__(
        self,
        policy: Policy,
        application: Application,
        store: Store | None = None,
        *,
        clock: Callable[[], datetime] = utcnow,
        pace: tuple[timedelta, ...] = PACE,
        lease: float = 120,
        grants: Callable[[str, str, Data, str], list[Data]] | None = None,
        eligible: Callable[[str, str, Data], bool] | None = None,
        active: Callable[[], str] | None = None,
        permitted: Callable[[str, str, Data], bool] | None = None,
        max_failures: int | None = None,
        intent: IntentContract | None = None,
    ):
        if max_failures is not None and (
            type(max_failures) is not int or max_failures < 1
        ):
            raise ValueError("MAX_FAILURES")
        self.permitted, self.max_failures = permitted, max_failures
        self.eligible, self.active = eligible, active
        features = policy.bundle["semantic"]["features"]
        if "identityApprovals" in features and eligible is None:
            refuse("APPROVAL_IDENTITY", "Supply a trusted role membership check")
        if "restrictions" in features and active is None:
            refuse("RESTRICTIONS_MISSING", "Supply the active policy digest")
        self.policy, self.application = policy, application
        self.intent = intent.bind(policy.bundle, policy.exports) if intent else None
        self.grants = grants
        self.store: Store = MemoryStore() if store is None else store
        self.clock, self.pace, self.seconds = clock, pace, lease
        self.goal = declaration(policy.bundle, "goal")
        self.module: str = policy.exports["module"]
        # Legacy workers poll and accept manual commands by exact module.
        # Partition only that routing key. Keep request, subject and claim
        # identities stable across rollouts, including a return to legacy.
        self._queue = self.module
        if self.intent is not None:
            self._queue += ":intent-v1:" + self.intent.pin
        self.decls: Data = policy.bundle["semantic"]["decls"]
        self.graph = self._graph()
        self.keys = self._keys()
        history = policy.exports["records"]["History"].keys()
        if lost := history - {"clear", "complete", "verified"}:
            refuse("RUNNER_HISTORY", f"A runner doesn't know {sorted(lost)}")
        for action in self.actions:
            limited = limits(policy.bundle, policy.exports, action).keys()
            if lost := limited - COUNTED:
                refuse("RUNNER_METER", f"A runner can't count {sorted(lost)}")

    def _graph(self) -> Data:
        graphs = [*self.policy.bundle["semantic"]["graphs"].values()]
        nodes = graphs[0]["nodes"] if graphs else {}
        if {n: {*x["edges"]} for n, x in nodes.items()} != STEPS:
            refuse("RUNNER_WORKFLOW", "The policy has to `use LookAskAct version 1`")
        found: Data = graphs[0]
        writes = found["nodes"]["act"]["tools"]
        self.actions = {
            id: id.rsplit(".", 1)[1]
            for id in declarations(self.policy.bundle, "action")
            if id.rsplit(".", 1)[1] in writes
        }
        return found

    def _keys(self) -> dict[str, tuple[str, str]]:
        """Each fact's name and the field of the request that says what it is about."""
        fields = self.policy.exports["records"][self.goal["input"][1]]
        facts = {
            id.rsplit(".", 1)[1]: d["input"][1]
            for id, d in declarations(self.policy.bundle, "fact").items()
        }
        found = {}
        for state, fact in self.graph["facts"].items():
            about = [f for f, ty in fields.items() if ty == facts[fact]]
            if len(about) != 1:
                why = f"{fact} needs one {facts[fact]} in the request, not {len(about)}"
                refuse("RUNNER_KEY", why)
            found[state] = (fact, about[0])
        return found

    # What an application calls.

    def start(
        self,
        request: Data,
        key: str,
        *,
        by: str,
        actor: str | None = None,
        action: str | None = None,
        context: Data | None = None,
        deadline: datetime | str | None = None,
        spent: str = "0",
        plan: Plan | None = None,
        step: str | None = None,
        undo: bool = False,
    ) -> Run:
        """Take a request on. The same key returns the same run and starts nothing.

        `by` is the principal. For a delegate, supply its authenticated `actor`
        and configure the runner's trusted `grants` callback. `key` is the application's own name for this piece of work.
        `spent` counts against the policy's `spend`. For a step of a plan somebody has
        agreed to, give the plan and the step, and `undo` to take that step back.
        """
        found = self._begin(request, key, by, action, context, deadline, spent, actor)
        if plan:
            if step not in plan.undoes or not plan.state["consent"]:
                refuse("RUNNER_PLAN", "Name a step of a plan somebody has agreed to")
            found.state["plan"] = dict(
                state=deepcopy(plan.state), name=plan.id, step=step, undo=undo
            )
            if not undo:
                found.state["given"] = plan.approvals(step or "")
        kept = self.store.add(found)
        same = ("request", "action", "by", "actor", "intentPin")
        if any(kept.state.get(k) != found.state.get(k) for k in same):
            refuse("KEY_REUSED", f"{key} is already another request")
        return self._view(kept)

    def preview(
        self,
        request: Data,
        *,
        by: str,
        actor: str | None = None,
        key: str = "preview",
        action: str | None = None,
        context: Data | None = None,
        deadline: datetime | str | None = None,
        spent: str = "0",
    ) -> Preview:
        """Look and judge without starting anything, to put a plan together.

        The application sees `key` in its `propose`, as it would after `start`.
        """
        record = self._begin(request, key, by, action, context, deadline, spent, actor)
        job = _Job(self, record, "")
        values = job.look_up()
        proposals = job.proposals(values)
        passing, reasons = job.judged(values, proposals)
        return Preview(
            tuple(proposals),
            tuple(passing),
            tuple(reasons),
            lambda p: job.snapshot(values, [p]),
        )

    def work(self) -> list[Run]:
        """Advance every run that is due, each as far as it goes now."""
        return self._work(lambda record: nullcontext())

    def _work(self, trace: Callable[[Record], AbstractContextManager]) -> list[Run]:
        moved = []
        for id in self.store.due(self._queue, self._now()):
            before = self.store.get(id)
            if not before or not self._compatible(before):
                continue
            with trace(before):
                self._advance(id)
            after = self.store.get(id)
            if before and after and before.version != after.version:
                moved.append(self._view(after))
        return moved

    def find(self, key: str, tenant: str) -> Run | None:
        """The run that was started with this key."""
        kept = self.store.get(self._id(key, tenant))
        return self._view(kept) if kept else None

    def read(self, run: Run | str) -> Run:
        """Where a run is now."""
        return self._view(self._get(run))

    def answer(
        self, question: Question | str, *, yes: bool, by: str, at: datetime | str
    ) -> Run:
        """Record what a person said, and `at` what time they said it.

        Check first who they are and that they may answer for the question's role.
        """
        if type(yes) is not bool:
            refuse("ANSWER", "yes is either True or False")
        id = question if isinstance(question, str) else question.id
        said = stamp(at)

        def change(s: Data) -> None:
            q = self._question(s, id)
            if not q["open"]:
                refuse("QUESTION_CLOSED", id)
            if not q["asked"] <= said <= self._now():
                refuse("ANSWER_TIME", "It can't be before the question or after now")
            identity: Data = {}
            if (
                not q.get("rule")
                and self.eligible
                and not self._eligible(s, q["role"], by)
            ):
                refuse("APPROVAL_ROLE", "This person cannot answer for that role")
            if rule := q.get("rule"):
                if not isinstance(by, str) or not by.strip():
                    refuse("APPROVAL_IDENTITY", "Supply an authenticated person")
                if ("actor" in q["exclude"] and by == (s.get("actor") or s["by"])) or (
                    "principal" in q["exclude"] and by == s["by"]
                ):
                    refuse("APPROVAL_EXCLUDED", "An independent reviewer must answer")
                if not self._eligible(s, q["role"], by):
                    refuse("APPROVAL_ROLE", "This person cannot answer for that role")
                if any(
                    a.get("rule") == rule
                    and a["by"] == by
                    and (
                        a["round"] == q["round"]
                        or a["question"] in q.get("counted", [])
                    )
                    for a in s["answers"]
                ):
                    refuse("APPROVAL_DUPLICATE", "Ask another person")
                identity = dict(rule=rule, round=q["round"])
            q["open"] = False
            s["answers"].append(
                dict(question=id, role=q["role"], terms=q["terms"], yes=yes)
                | dict(by=by, at=said, withdrawn=False)
                | identity
            )
            self._note(s, "yes" if yes else "no", by, question=id, at=said)

        return self._command(id.rsplit(".", 1)[0], change, now=True)

    def revoke(self, question: Question | str, *, by: str) -> Run:
        """Take back a yes. It is too late once the request has gone out."""
        id = question if isinstance(question, str) else question.id

        def change(s: Data) -> None:
            self._question(s, id)
            self._unsent(s)
            given = [a for a in s["answers"] if a["question"] == id and a["yes"]]
            if not given:
                refuse("NOT_GIVEN", f"Nobody said yes to {id}")
            for a in given:
                a["withdrawn"] = True
            self._note(s, "revoked", by, question=id)

        return self._command(id.rsplit(".", 1)[0], change, now=True)

    def reconsider(self, run: Run | str, *, by: str, decline: bool = False) -> Run:
        """Propose again, because the request changed or another offer is wanted.

        Open questions close. With `decline`, the current proposal isn't used again.
        """

        def change(s: Data) -> None:
            self._unsent(s)
            for q in s["questions"]:
                q["open"] = False
            choice = s["journal"]["fields"].get("choice")
            if decline and choice:
                s["declined"].append(choice["value"])
            s["again"] = True
            self._note(s, "declined" if decline else "reconsider", by)

        return self._command(self._get(run).id, change, now=True)

    def settle(
        self,
        run: Run | str,
        receipt: Data | Refused,
        *,
        by: str,
        because: str | None = None,
    ) -> Run:
        """A person found out what became of a run that was handed over.

        A receipt the policy accepts makes it DONE. `Refused` says that nothing
        happened and never will, and makes it STOPPED, unless the provider has a
        receipt after all. To close it on a receipt the
        policy doesn't accept, say `because`. It is then SETTLED, never DONE.
        """
        kept = self._get(run)
        if kept.state["result"] != HANDED_OVER:
            refuse("NOT_HANDED_OVER", f"The run is {kept.state['result']}")
        s = kept.state
        self._check_intent(s)
        if isinstance(receipt, Refused):
            seen = self.application.trace(s["order"]["operation"])
            if isinstance(seen, (dict, Final)):
                refuse("RECEIPT_EXISTS", "The provider has a receipt. Settle on that")
            s["result"], extra = STOPPED, dict(reason=receipt.reason)
            kept = replace(kept, claims=(), operation=None)
        else:
            job = _Job(self, kept, "")
            proven, reasons = job.proven(receipt)
            if not proven and not because:
                codes = ", ".join(f"{r['rule']} {r['code']}" for r in reasons)
                refuse("NOT_PROVEN", f"Say `because` to close it anyway. {codes}")
            s["result"] = DONE if proven else SETTLED
            s["receipt"], extra = receipt, dict(because=because or "")
            kept = replace(kept, held=job.held_until())
        self._note(s, "settled", by, result=s["result"], **extra)
        return self._view(self.store.save(replace(kept, unresolved=False, due=None)))

    def release(self, run: Run | str, *, by: str, because: str) -> Run:
        """Free the claims of a finished run whose effect has since been undone."""
        kept = self._get(run)
        self._check_intent(kept.state)
        if kept.state["result"] not in (DONE, SETTLED):
            refuse("NOT_FINISHED", f"The run is {kept.state['result']}")
        self._note(kept.state, "released", by, because=because)
        return self._view(self.store.save(replace(kept, claims=(), held=None)))

    # The rest is the runner's own.

    def _now(self) -> str:
        return stamp(self.clock())

    def _id(self, key: str, tenant: str) -> str:
        return digest([self.module, tenant, key])

    def _begin(
        self,
        request: Data,
        key: str,
        by: str,
        action: str | None,
        context: Data | None,
        deadline: datetime | str | None,
        spent: str,
        actor: str | None,
    ) -> Record:
        request = deepcopy(request)
        field = self.goal["subject"].split(".")[1]
        subject = request.get(field)
        if not isinstance(subject, dict) or not subject.get("tenant"):
            refuse("REQUEST", f"It has to say what it is about in {field}")
        if self.policy.intake(request, subject["tenant"])["verdict"] != "ALLOW":
            refuse("REQUEST", "It has to say what it is about")
        names = {name: id for id, name in self.actions.items()} | {
            id: id for id in self.actions
        }
        if action is None and len(self.actions) == 1:
            action = next(iter(self.actions))
        if action not in names:
            refuse("ACTION", f"Name one of {sorted(self.actions.values())}")
        if actor is not None and (not actor or not isinstance(actor, str)):
            refuse("ACTOR", "An authenticated actor is required")
        if not key or not by:
            refuse("REQUEST", "It needs a key and somebody who asks")
        if not valid("USD", spent) or spent.startswith("-"):
            refuse("SPENT", "Give dollars and cents, such as 12.5")
        usage = self.policy.usage()
        if "spend" in usage:
            usage["spend"] = spent
        elif Decimal(spent):
            refuse("SPENT", "The policy sets no limit on spend")
        now = self.clock()
        lasts = timedelta(seconds=int(self.graph["bounds"]["elapsedSeconds"]))
        state: Data = dict(
            key=key,
            request=request,
            action=names[action],
            by=by,
            context=deepcopy(context or {}),
            started=stamp(now),
            deadline=stamp(deadline or now + lasts),
            usage=usage,
            plan=None,
            given=[],
            looked={},
            questions=[],
            answers=[],
            declined=[],
            again=False,
            order=None,
            # Which step a wait goes back to, and the round of questions it is for.
            asleep=None,
            asking=0,
            traces=0,
            cursor=0,
            receipt=None,
            reasons=[],
            result=WAITING,
            problem=None,
            failures=0,
            history=[],
        )
        if self.intent is not None:
            state["intentPin"] = self.intent.pin
        if actor is not None and actor != by:
            state["actor"] = actor
            if not self._authorized(state):
                refuse("NO_AUTHORITY", "The current grants do not cover this request")
        # Fill in the workflow's own fields, so that every record has them.
        Flow(self.graph, self.policy.digest, state, call=self._ask)
        return Record(
            id=self._id(key, subject["tenant"]),
            module=self._queue,
            subject=digest([self.module, subject]),
            state=state,
            due=stamp(now),
        )

    def _eligible(self, state: Data, role: str, by: str) -> bool:
        subject = state["request"][self.goal["subject"].split(".")[1]]
        allowed = self.eligible(by, role, deepcopy(subject)) if self.eligible else None
        if type(allowed) is not bool:
            refuse("APPROVAL_DIRECTORY", "Role membership could not be verified")
        return allowed

    def _compatible(self, record: Record) -> bool:
        return record.module == self._queue and record.state.get("intentPin") == (
            self.intent.pin if self.intent else None
        )

    def _check_intent(self, state: Data) -> None:
        # Addition, removal, or substitution of an independent contract is
        # a deployment change, not a way to weaken an already accepted run.
        if state.get("intentPin") != (self.intent.pin if self.intent else None):
            refuse("INTENT_CHANGED", "Use the independent contract pinned at intake")

    def _check_active(self) -> None:
        if self.active is not None and self.active() != self.policy.digest:
            refuse("RESTRICTION_CHANGED", "The active policy has changed")

    def _authority(self, state: Data) -> Data:
        if "actor" not in state:
            return {}
        subject = state["request"][self.goal["subject"].split(".")[1]]
        chain = (
            self.grants(state["by"], state["actor"], deepcopy(subject), state["action"])
            if self.grants
            else []
        )
        return dict(actor=state["actor"], delegation=deepcopy(chain))

    def _authorized(self, state: Data) -> bool:
        self._check_active()
        if self.permitted:
            subject = state["request"][self.goal["subject"].split(".")[1]]
            if (
                self.permitted(state["by"], state["action"], deepcopy(subject))
                is not True
            ):
                return False
        if "actor" not in state:
            return True
        subject = state["request"][self.goal["subject"].split(".")[1]]
        current = self._authority(state)
        check = self.policy.ask(
            "checkDelegation",
            snapshot=dict(
                request=state["request"],
                principal=state["by"],
                subject=subject,
                tenant=subject["tenant"],
                instant=self._now(),
                action=state["action"],
                **current,
            ),
        )
        return bool(check["authorized"])

    def _ask(self, op: str, **fields: Any) -> Data:
        return self.policy.core.send(canonical(dict(op=op, **fields)) + b"\n")

    def _get(self, run: Run | str) -> Record:
        kept = self.store.get(run if isinstance(run, str) else run.id)
        if kept is None or kept.module.partition(":")[0] != self.module:
            refuse("RUN_UNKNOWN", str(run if isinstance(run, str) else run.id))
        if kept.module != self._queue:
            refuse("INTENT_CHANGED", "Use the independent contract pinned at intake")
        return kept

    def _question(self, state: Data, id: str) -> Data:
        for q in state["questions"]:
            if q["id"] == id:
                found: Data = q
                return found
        refuse("QUESTION_UNKNOWN", id)

    def _unsent(self, state: Data) -> None:
        if state["order"] or state["result"] != WAITING:
            refuse("TOO_LATE", "The request has gone out, or the run has ended")

    def _note(self, state: Data, what: str, by: str, **more: Any) -> None:
        state["history"].append(dict(what=what, by=by, recorded=self._now()) | more)

    def _command(self, id: str, change: Callable[[Data], None], *, now: bool) -> Run:
        """Apply what a person said, to whatever the run is by then."""
        while True:
            kept = self._get(id)
            self._check_intent(kept.state)
            change(kept.state)
            due = self._now() if now else kept.due
            try:
                return self._view(self.store.save(replace(kept, due=due)))
            except Conflict:
                continue

    def _advance(self, id: str) -> None:
        holder = uuid.uuid4().hex
        if not self.store.lease(id, holder, self.seconds):
            return
        began = time.monotonic()
        try:
            for _ in range(5):
                record = self.store.get(id)
                if record is None or not record.due or record.due > self._now():
                    return
                # Recheck under lease. A mismatched worker must never spend
                # another deployment's retry budget or change its due time.
                if not self._compatible(record):
                    return
                try:
                    return _Job(self, record, holder, began).go()
                except Conflict:
                    continue  # Somebody answered meanwhile. Start from what they said.
                except Exception as e:
                    log.error("Run %s could not go on (%s)", id, type(e).__name__)
                    return self._put_off(id, holder, e)
        finally:
            self.store.free(id, holder)

    def _put_off(self, id: str, holder: str, error: Exception) -> None:
        """Leave the run where it was last saved and try again later."""
        kept = self._get(id)
        s = kept.state
        s["problem"] = type(error).__name__
        if isinstance(error, ValueError):
            code = str(error).split(" ", 1)[0]
            if code == "RESTRICTION_CHANGED":
                s["problem"] = code
        due = self.clock() + self._pause(s["failures"])
        s["failures"] += 1
        try:
            if self.max_failures and s["failures"] >= self.max_failures:
                s["result"] = HANDED_OVER if kept.unresolved else STOPPED
                for question in s["questions"]:
                    question["open"] = False
                self.store.save(replace(kept, due=None), holder)
            else:
                self.store.save(replace(kept, due=stamp(due)), holder)
        except Conflict:
            pass  # Somebody else has it, and will find out for themselves.

    def _pause(self, n: int) -> timedelta:
        return self.pace[min(n, len(self.pace) - 1)]

    def _view(self, record: Record) -> Run:
        s = deepcopy(record.state)
        fields = s["journal"]["fields"]
        order, waits = s["order"], None
        if s["result"] == WAITING:
            named = dict(approve="answer", verify="receipt", recover="reply")
            waits = named.get(s["asleep"], "work") if s["node"] == "wait" else "work"
            if waits == "answer" and not any(q["open"] for q in s["questions"]):
                waits = "work"
        return Run(
            id=record.id,
            key=s["key"],
            action=self.actions[s["action"]],
            by=s["by"],
            status=s["result"],
            waits_for=waits,
            request=s["request"],
            context=s["context"],
            proposal=order["proposal"]
            if order
            else fields.get("choice", {}).get("value"),
            questions=tuple(
                self._ask_about(s, q)
                for q in s["questions"]
                if q["open"] and s["result"] == WAITING
            ),
            operation=order and order["operation"],
            receipt=s["receipt"],
            reasons=tuple(s["reasons"]),
            problem=s["problem"],
            history=tuple(s["history"]),
        )

    def _ask_about(self, s: Data, q: Data) -> Question:
        subject = s["request"][self.goal["subject"].split(".")[1]]
        return Question(
            id=q["id"],
            key=s["key"],
            role=q["role"],
            action=self.actions[s["action"]],
            text=q["text"],
            proposal=record_view(
                self.policy.bundle,
                self.policy.exports,
                self.decls[s["action"]]["input"][1],
                q["proposal"],
                tenant=subject["tenant"],
                audience="reviewer",
            ),
            asked=q["asked"],
            rule=q.get("rule"),
        )


@final
class _Job:
    """One worker's turn on one run, while it holds the lease."""

    def __init__(self, runner: Runner, record: Record, holder: str, began: float = 0):
        self.runner, self.record, self.holder = runner, record, holder
        self.began = began
        self.policy, self.graph = runner.policy, runner.graph
        self.application, self.store = runner.application, runner.store
        self.load(record)
        # Set only between committing a request and sending it, and never saved.
        self.cleared: str | None = None
        # A receipt that was just traced, so that proving it needs no second look.
        self.found: Data | Final | None = None
        # One turn traces once, even if the pace is zero.
        self.slept = False
        # Whether the last snapshot found nothing else unresolved for the subject.
        self.clear = False

    def load(self, record: Record) -> None:
        self.runner._check_intent(record.state)
        self.record, self.state = record, record.state
        self.flow = Flow(
            self.graph, self.policy.digest, self.state, call=self.runner._ask
        )

    # Saving.

    def save(self, **columns: Any) -> None:
        self.state["problem"], self.state["failures"] = None, 0
        kept = self.store.save(replace(self.record, **columns), self.holder)
        self.load(kept)

    def commit(self, tag: str, patch: Data | None = None, **more: Any) -> None:
        columns = dict(due=more.pop("due", None) or self.runner._now())
        self.flow.commit(tag, patch, **more)
        self.save(**columns | self.outcome())

    def outcome(self) -> Data:
        """If the run has just ended, what that means for its claims."""
        role, s = self.flow.role, self.state
        if role is not None:
            return {}
        s["result"] = dict(report=DONE, reconcile=HANDED_OVER, stop=STOPPED)[
            self.flow.node
        ]
        for q in s["questions"]:
            q["open"] = False
        if s["result"] == HANDED_OVER:
            # Nobody knows what happened, so everything stays held.
            return dict(due=None)
        if s["result"] == DONE:
            return dict(due=None, unresolved=False, held=self.held_until())
        return dict(due=None, unresolved=False, claims=(), operation=None)

    def held_until(self) -> str:
        """How long the claims of a request that had its effect go on."""
        decls, action = self.runner.decls, self.runner.decls[self.state["action"]]
        lasts = [int(decls[c[2]]["suppress"][2]) for c in action["acquire"]]
        sent = moment(self.state["order"]["at"])
        return stamp(sent + timedelta(milliseconds=max(lasts, default=0)))

    # What the run knows.

    @property
    def request(self) -> Request:
        s = deepcopy(self.state)
        return Request(
            s["request"],
            key=s["key"],
            action=self.runner.actions[s["action"]],
            by=s["by"],
            context=s["context"],
            declined=s["declined"],
        )

    @property
    def values(self) -> Data:
        fields = self.flow.journal.fields
        return {f: fields[f]["value"] for f in self.runner.keys if f in fields}

    @property
    def choice(self) -> Data:
        found: Data = self.flow.journal.fields["choice"]["value"]
        return found

    def count(self) -> None:
        """Bring the usage up to date. The policy says how much is too much."""
        usage, now = self.state["usage"], self.runner.clock()
        elapsed = int((now - moment(self.state["started"])).total_seconds())
        for meter, n in dict(
            steps=len(self.state["path"]), elapsedSeconds=max(elapsed, 0)
        ).items():
            if meter in usage:
                usage[meter] = str(n)

    def add(self, meter: str, n: int = 1) -> None:
        usage = self.state["usage"]
        if meter in usage:
            usage[meter] = str(int(usage[meter]) + n)

    def look_up(self) -> Data:
        """Ask for every fact again. It is as old as the moment before the call."""
        values: Data = {}
        for field, (fact, about) in self.runner.keys.items():
            self.state["looked"][field] = self.runner._now()
            key = deepcopy(self.state["request"][about])
            looked = self.application.look(fact, key)
            metadata = self.state.setdefault("observations", {})
            metadata.pop(field, None)
            if isinstance(looked, Observation):
                expected = self.policy.fact(fact, [], at=looked.observed)["issuer"]
                if (
                    looked.complete is not True
                    or looked.issuer != expected
                    or type(looked.version) is not int
                    or looked.version < 0
                    or not valid("Instant", looked.observed)
                    or not valid("Instant", looked.valid_until)
                    or not looked.observed <= self.runner._now() < looked.valid_until
                ):
                    raise ValueError("FACT_INCOMPLETE")
                self.state["looked"][field] = looked.observed
                metadata[field] = dict(
                    version=looked.version, valid_until=looked.valid_until
                )
                looked = looked.rows
            values[field] = deepcopy([*(looked or [])])
        self.add("reads")
        return values

    def approvals(self) -> list[Data]:
        """Every answer so far, in the form the policy judges."""
        rows = list(self.state["given"])
        for a in self.state["answers"]:
            row: Data = dict(
                role=f"{self.runner.module}.{a['role']}",
                issued=a["at"],
                fingerprint=a["terms"],
                declined=not a["yes"],
                revoked=a["withdrawn"],
                used=a.get("used", False),
            )
            if (
                self.runner.eligible
                and a["yes"]
                and not self.runner._eligible(self.state, a["role"], a["by"])
            ):
                continue
            if "rule" in a:
                row.update(rule=a["rule"], person=a["by"], answerId=a["question"])
            rows.append(row)
        return rows

    def snapshot(self, values: Data, candidates: list[Data], **more: Any) -> Data:
        s = self.state
        # A grant can expire while the directory is responding. Sample time
        # and elapsed usage only after the lookup completes.
        verifying = "receipt" in more
        authority = {} if verifying else self.runner._authority(s)
        approvals = [] if verifying else self.approvals()
        if not verifying:
            self.runner._check_active()
        self.count()
        facts = {
            fact: [
                self.policy.fact(
                    fact,
                    values[f],
                    at=s["looked"][f],
                    subject=s["request"][about],
                    **s.get("observations", {}).get(f, {}),
                )
            ]
            for f, (fact, about) in self.runner.keys.items()
        }
        subject = s["request"][self.runner.goal["subject"].split(".")[1]]
        self.clear = self.store.clear(self.record)
        return deepcopy(
            self.policy.snapshot(
                tenant=subject["tenant"],
                principal=s["by"],
                request=s["request"],
                candidates=candidates,
                history=self.history(),
                now=self.runner.clock(),
                deadline=s["deadline"],
                trusted=True,
                facts=facts,
                usage=s["usage"],
                approvals=approvals,
                action=s["action"],
                **authority,
                **more,
            )
        )

    def history(self) -> Data:
        fields = self.policy.exports["records"]["History"]
        known = dict(clear=self.clear, complete=True, verified=False)
        return {k: known[k] for k in fields}

    def intent_admission(self, proposal: Data) -> list[Data]:
        intent, s = self.runner.intent, self.state
        if intent is None:
            return []
        subject = s["request"][self.runner.goal["subject"].split(".")[1]]
        return intent.admission(
            s["action"],
            tenant=subject["tenant"],
            request=s["request"],
            proposal=proposal,
        )

    def judge(self, values: Data, candidates: list[Data]) -> Data:
        if reasons := [r for p in candidates for r in self.intent_admission(p)]:
            return dict(
                decision=dict(
                    verdict="DENY",
                    reasons=[[r["rule"], r["code"]] for r in reasons],
                    claims=[],
                )
            )
        try:
            return self.policy.evaluate(self.snapshot(values, candidates))
        except ValueError as e:
            # Such as a record of another tenant, or a proposal with a wrong type.
            code = str(e).split("\n")[0]
            return dict(
                decision=dict(verdict="BLOCKED", reasons=[["", code]], claims=[])
            )

    def explained(self, decision: Data) -> list[Data]:
        return [dict(r, count=1) for r in self.policy.reasons(decision)]

    # Choosing.

    def proposals(self, values: Data) -> list[Data]:
        facts = {fact: deepcopy(values[f]) for f, (fact, _) in self.runner.keys.items()}
        found = deepcopy([*(self.application.propose(self.request, facts) or [])])
        if len(found) > PROPOSALS:
            refuse("PROPOSALS", f"At most {PROPOSALS} at a time")
        return [p for p in found if p not in self.state["declined"]]

    def judged(
        self, values: Data, proposals: list[Data]
    ) -> tuple[list[Data], list[Data]]:
        """Those the policy accepts, best first, and why it refused the others."""
        if not proposals:
            return [], []
        refused, words = Counter[tuple[str, str]](), {}

        def reject(row: Data) -> None:
            for r in self.explained(row):
                refused[r["rule"], r["code"]] += 1
                words[r["rule"], r["code"]] = r

        # Reject malformed proposals before building the snapshot. Assess all
        # remaining offers together so a faulty source still blocks the batch.
        s = self.state
        action = s["action"]
        record = self.runner.decls[action]["input"][1]
        subject = s["request"][self.runner.goal["subject"].split(".")[1]]
        ex = self.policy.exports
        contract = connector(self.policy.bundle, ex, action)
        checked = []
        for proposal in proposals:
            try:
                check_candidate(proposal, record, ex, subject["tenant"], contract)
            except ValueError as error:
                reject(dict(reasons=[["", str(error)]]))
            else:
                if independent := self.intent_admission(proposal):
                    reject(dict(reasons=[[r["rule"], r["code"]] for r in independent]))
                else:
                    checked.append(proposal)

        passing = []
        if checked:
            try:
                report = self.policy.assess(self.snapshot(values, checked))
            except ValueError as error:
                reject(dict(reasons=[["", str(error).split()[0]]]))
            else:
                passing = [checked[row["index"]] for row in report["ranking"]]
                for row in report["candidates"]:
                    if row["verdict"] not in PASSING:
                        reject(row)
        reasons = [dict(words[k], count=n) for k, n in refused.most_common()]
        return passing, reasons

    # Moving along the workflow.

    def go(self) -> None:
        """Take steps until somebody or something else has to answer."""
        if self.state["result"] != WAITING:
            return
        while self.flow.role is not None:
            node = self.flow.node
            if node == "wait" and not self.wake():
                return
            if node != "wait":
                getattr(self, node)()

    def restarts(self) -> bool:
        """Whether the run may start over once more."""
        used = sum(x["tag"] in ("changed", "another") for x in self.state["path"])
        return used < int(self.graph["bounds"]["replans"])

    def why(self, code: str, because: str | None = None) -> None:
        self.state["reasons"] = [dict(rule="", code=code, because=because, count=1)]

    def look(self) -> None:
        if not self.runner._authorized(self.state):
            self.why("NO_AUTHORITY")
            return self.commit("nothing")
        values = self.look_up()
        if any(values.values()):
            return self.commit("found", values)
        self.why("NOTHING_FOUND")
        self.commit("nothing")

    def choose(self) -> None:
        s, values = self.state, self.flow.inputs()
        if not self.runner._authorized(s):
            self.why("NO_AUTHORITY")
            return self.commit("none")
        if not s["again"] and self.flow.reuse():
            return self.save(due=self.runner._now())
        proposals = self.proposals(values)
        passing, s["reasons"] = self.judged(values, proposals)
        if not passing:
            if not proposals:
                self.why("NO_PROPOSAL")
            return self.commit("none")
        pick = self.application.choose(self.request, deepcopy(passing))
        s["again"] = False
        self.commit("picked", dict(choice=pick if pick in passing else passing[0]))

    def review(self) -> None:
        s, plan = self.state, self.state["plan"]
        found = self.judge(self.values, [self.choice])
        if found["decision"]["verdict"] == "NEEDS_APPROVAL" and plan and plan["undo"]:
            # The yes to a plan may cover taking a step back at this cost.
            agreed = Plan(self.policy, plan["name"], deepcopy(plan["state"]))
            snapshot = self.snapshot(self.values, [self.choice])
            s["given"] = agreed.undo(plan["step"], snapshot)["approvals"]
            found = self.judge(self.values, [self.choice])
        decision = found["decision"]
        note = dict(review=digest(decision))
        if decision["verdict"] == "ALLOW":
            return self.commit("ready", note)
        if decision["verdict"] == "NEEDS_APPROVAL":
            return self.commit("ask", note)
        s["reasons"] = self.explained(decision)
        self.commit("refused")

    def approve(self) -> None:
        s = self.state
        asked = [q for q in s["questions"] if q["round"] == s["asking"]]
        s["asking"] = 0
        if s["again"]:
            if self.restarts():
                return self.commit("another")
            self.why("TOO_MANY_CHANGES")
            return self.commit("no")
        given = {a["question"]: a["yes"] for a in s["answers"]}
        if any(given.get(q["id"]) is False for q in asked):
            self.why("DECLINED")
            return self.commit("no")
        found = self.judge(self.values, [self.choice])
        terms = found.get("fingerprint")
        if any(q.get("rule") for q in asked):
            verdict = found["decision"]["verdict"]
            if verdict == "NEEDS_APPROVAL":
                return self.question(found)
            if verdict != "ALLOW":
                s["reasons"] = self.explained(found["decision"])
                return self.commit("no")
        if found["decision"]["verdict"] == "ALLOW" or asked:
            # The refresh judges it all again, and asks again if a yes ran out.
            if not self.flow.reuse(fingerprint=terms):
                self.flow.commit("yes", dict(approval=terms), fingerprint=terms)
            return self.save(due=self.runner._now())
        self.question(found)

    def question(self, found: Data) -> None:
        """Ask every role whose yes is missing. The run is saved before anyone is."""
        s, action = self.state, self.state["action"]
        roles = {}
        rules_by_id = {}
        for i, a in enumerate(self.runner.decls[action]["approval"], 1):
            rule = f"{action}.{a['name']}" if "name" in a else f"{action}.approval.{i}"
            roles[rule] = a["role"].rsplit(".", 1)[1]
            rules_by_id[rule] = a
        rules = [rule for rule, _ in found["decision"]["reasons"]]
        rounds = max((q["round"] for q in s["questions"]), default=0)
        if not rules or any(r not in roles for r in rules):
            s["reasons"] = self.explained(found["decision"])
            return self.commit("no")
        if rounds >= int(self.graph["bounds"]["approvals"]):
            self.why("TOO_MANY_QUESTIONS")
            return self.commit("no")
        text = self.application.describe(deepcopy(self.choice))
        needs = found.get("reviewers", {})
        slots: list[tuple[str, Data]] = [
            (role, {})
            for role in dict.fromkeys(roles[r] for r in rules if r not in needs)
        ]
        for rule in dict.fromkeys(rules):
            if rule in needs:
                details = dict(
                    rule=rule,
                    exclude=rules_by_id[rule]["exclude"],
                    counted=needs[rule]["answerIds"],
                )
                slots.extend([(roles[rule], details)] * needs[rule]["remaining"])
        # Check the entire round before publishing its first question.
        if needs:
            cap = limits(self.policy.bundle, self.policy.exports, action).get(
                "interruptions"
            )
            if cap is not None and int(s["usage"]["interruptions"]) + len(slots) > int(
                cap
            ):
                self.why("BUDGET_EXHAUSTED")
                return self.commit("no")
        for role, details in slots:
            told = [
                said
                for rule, asked in roles.items()
                if asked == role
                and (rule == details["rule"] if details else rule not in needs)
                for said in self.policy.mentions(found, rule)
            ]
            s["questions"].append(
                dict(
                    id=f"{self.record.id}.{len(s['questions']) + 1}",
                    round=rounds + 1,
                    role=role,
                    **details,
                    terms=found["fingerprint"],
                    text=" ".join([text, *told]),
                    proposal=self.choice,
                    asked=self.runner._now(),
                    open=True,
                    delivered=False,
                )
            )
            self.add("interruptions")
        s["asleep"], s["asking"] = "approve", rounds + 1
        self.commit("pending")

    def refresh(self) -> None:
        """Look again just before sending, and decide on what is true now."""
        s, now = self.state, self.runner._now
        if not self.runner._authorized(s):
            self.why("NO_AUTHORITY")
            return self.commit("blocked", seen=self.values)
        seen = self.look_up()
        if s["again"] or self.flow.journal.changed(seen):
            return self.restart(seen)
        found = self.judge(seen, [self.choice])
        decision, clear = found["decision"], self.clear
        if self.store.taken(self.record, decision["claims"], now()):
            self.why("CLAIM_HELD")
            return self.commit("blocked", seen=seen)
        if decision["verdict"] in ("NEEDS_APPROVAL", "NEEDS_EVIDENCE"):
            return self.restart(seen)
        if decision["verdict"] != "ALLOW":
            s["reasons"] = self.explained(decision)
            return self.commit("blocked", seen=seen)
        operation: str = found["operation"]
        if self.store.repeated(self.record, operation):
            self.why("ALREADY_DONE")
            return self.commit("blocked", seen=seen)
        # From here on the request may have gone out, whatever happens next.
        subject = s["request"][self.runner.goal["subject"].split(".")[1]]
        payload = provider_payload(
            self.policy.bundle,
            self.policy.exports,
            s["action"],
            self.choice,
            tenant=subject["tenant"],
        )
        # Persist consumption with the operation, under the same store version
        # and claim check. A concurrent withdrawal causes the commit to retry.
        used = {
            answer
            for group in found.get("reviewers", {}).values()
            for answer in group["answerIds"]
        }
        for row in s["answers"]:
            if row["question"] in used:
                row["used"] = True
        s["order"] = dict(
            operation=operation, proposal=self.choice, payload=payload, at=now()
        )
        s["reasons"] = []
        self.flow.commit("same", seen=seen)
        self.add("writes")
        kept = replace(
            self.record,
            unresolved=True,
            operation=operation,
            claims=tuple(decision["claims"]),
            due=now(),
        )
        if self.runner.permitted and not self.runner._authorized(s):
            raise PermissionError("NO_AUTHORITY")
        self.runner._check_active()
        self.load(self.store.commit(kept, self.holder, now(), clear))
        self.cleared = operation

    def restart(self, seen: Data) -> None:
        if self.restarts():
            return self.commit("changed", seen=seen)
        self.why("TOO_MANY_CHANGES")
        self.commit("blocked", seen=seen)

    def act(self) -> None:
        s = self.state
        order, cleared, self.cleared = deepcopy(s["order"]), self.cleared, None
        reply: Any = None
        if cleared != order["operation"]:
            # A worker stopped here before, so the request may have gone out already.
            pass
        elif time.monotonic() - self.began >= self.runner.seconds:
            # Another worker may have taken over by now. Don't send behind its back.
            pass
        else:
            action = self.runner.actions[s["action"]]
            del order["at"]
            try:
                reply = self.application.send(
                    Order(
                        action=action,
                        key=s["key"],
                        by=s["by"],
                        **order,
                        conditions=deepcopy(s.get("observations")),
                        deadline=s["deadline"],
                    )
                )
            except Exception:
                log.warning("The reply to run %s was lost", self.record.id)
        if isinstance(reply, Refused):
            # A lost reply is easily taken for a refusal, so ask the provider.
            if not isinstance(self.trace(), (dict, Final)):
                self.why("PROVIDER_REFUSED", reply.reason or None)
                return self.replied("refused")
            log.warning("Run %s was called refused, but has a receipt", self.record.id)
        self.replied("sent" if isinstance(reply, Accepted) else "lost")

    def replied(self, tag: str) -> None:
        """Keep a reply even if somebody touched the run while it was on its way."""
        operation, reasons = self.state["order"]["operation"], self.state["reasons"]
        patch = {} if tag == "refused" else dict(receipt=operation)
        while True:
            try:
                return self.commit(tag, patch)
            except Conflict:
                kept = self.store.get(self.record.id)
                if kept is None or kept.version == self.record.version:
                    raise  # The lease is gone. Whoever has it traces the request.
                self.load(kept)
                order = self.state["order"]
                if self.flow.node != "act" or order["operation"] != operation:
                    raise
                self.state["reasons"] = reasons

    # Finding out what happened.

    def trace(self) -> Data | Final | NotSeen | Refused:
        self.state["traces"] += 1
        self.add("reads")
        try:
            found = self.application.trace(self.state["order"]["operation"])
        except Exception:
            log.warning("Could not trace run %s", self.record.id)
            return NotSeen()
        if isinstance(found, (Final, Refused)) or isinstance(found, dict):
            return deepcopy(found)
        return NotSeen()

    def recover(self) -> None:
        """The reply was lost. Find out what became of the request itself."""
        found = self.trace()
        if isinstance(found, Refused):
            self.why("NEVER_HAPPENED", found.reason or None)
            return self.commit("never")
        if isinstance(found, NotSeen):
            self.why("NO_REPLY")
            return self.later()
        self.found = found
        self.commit("found")

    def verify(self) -> None:
        found, self.found = self.found, None
        if found is None:
            traced = self.trace()
            if isinstance(traced, Refused):
                # It was accepted before, so somebody has to look into this.
                self.why("PROVIDER_REFUSED", traced.reason or None)
                return self.commit("unresolved")
            if isinstance(traced, NotSeen):
                self.why("NO_RECEIPT")
                return self.later()
            found = traced
        shown = found.receipt if isinstance(found, Final) else found
        proven, self.state["reasons"] = self.proven(shown)
        self.state["receipt"] = shown
        if proven:
            return self.commit("proven", dict(proof=digest(shown)))
        if isinstance(found, Final):
            return self.commit("unresolved")
        self.later()

    def proven(self, receipt: Data) -> tuple[bool, list[Data]]:
        """Whether the policy accepts this receipt for what was sent."""
        decls = self.runner.decls
        issuers: list[str] = []

        def visit(e: Any) -> None:
            if isinstance(e, list):
                if len(e) == 4 and e[1] == "call":
                    if decls.get(e[2], {}).get("kind") == "evidence":
                        issuers.append(decls[e[2]]["issuer"])
                for x in e:
                    visit(x)

        visit(decls[self.state["action"]]["confirm"])
        try:
            snapshot = self.snapshot(
                self.values,
                [self.state["order"]["proposal"]],
                receipt=receipt,
                issuer=issuers[0],
                observed=self.runner._now(),
            )
            snapshot["evidence"] = [digest(receipt)]
            decision = self.policy.verify(snapshot)["decision"]
        except (ValueError, TypeError) as e:
            why = dict(rule="", code="RECEIPT", because=None, count=1)
            log.warning(
                "A receipt for run %s cannot be read (%s)",
                self.record.id,
                type(e).__name__,
            )
            return False, [why]
        reasons = self.explained(decision)
        if self.runner.intent is not None:
            s = self.state
            subject = s["request"][self.runner.goal["subject"].split(".")[1]]
            independent = self.runner.intent.completion(
                s["action"],
                tenant=subject["tenant"],
                request=s["request"],
                proposal=s["order"]["proposal"],
                receipt=receipt,
                operation=s["order"]["operation"],
            )
            reasons.extend(independent)
            return decision["verdict"] == "ALLOW" and not independent, reasons
        return decision["verdict"] == "ALLOW", reasons

    def later(self) -> None:
        """Trace again after a while, or let a person take over."""
        s = self.state
        if s["traces"] >= int(self.graph["bounds"]["verificationReads"]):
            return self.commit("unresolved")
        s["asleep"] = self.flow.node
        due = self.runner.clock() + self.runner._pause(s["traces"] - 1)
        self.commit("pending", due=stamp(due))
        self.slept = True

    def wake(self) -> bool:
        """Leave a wait if there is something new. Says whether it did."""
        s, now = self.state, self.runner._now()
        if s["asleep"] != "approve":
            if self.slept or (self.record.due or "") > now:
                return False
            s["cursor"] += 1
            tag = "proof" if s["asleep"] == "verify" else "trace"
            self.commit(tag, generation=s["generation"], cursor=s["cursor"])
            return True
        if now >= s["deadline"]:
            self.why("EXPIRED")
            self.commit("expired", generation=s["generation"])
            return True
        asked = [q for q in s["questions"] if q["round"] == s["asking"]]
        noes = {a["question"] for a in s["answers"] if not a["yes"]}
        if not any(q["open"] for q in asked) or any(q["id"] in noes for q in asked):
            self.commit("answer", generation=s["generation"])
            return True
        for q in asked:
            if q["open"] and not q["delivered"]:
                self.runner._check_active()
                self.application.ask(self.runner._ask_about(s, q))
                q["delivered"] = True
                # Stay due until everyone is asked, in case this worker stops here.
                left = any(x["open"] and not x["delivered"] for x in asked)
                self.save(due=now if left else s["deadline"])
                return self.wake()
        self.save(due=s["deadline"])
        return False
