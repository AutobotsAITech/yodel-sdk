"""Trusted service for compiled YODEL plans. See PRODUCTION.md."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
import logging
from pathlib import Path

from host.telemetry import Telemetry, segment, traced
from . import Data, digest
from .assistant_store import AssistantStore
from .connectors import Connector
from .describe import record_view
from .hosted import _Adapter, _Service, _contract, _require, _verified
from .identity import Introspection
from .intent import IntentContract
from .models import Watch
from .plan import Plan
from .policy import Policy, stamp
from .restrictions import Restrictions
from .runner import (
    Application,
    Observation,
    Order,
    Accepted,
    Final,
    Refused,
    NotSeen,
    Request,
    Question,
    Run,
    Runner,
    utcnow,
)
from .runs import Record
from .selection import Selector, Reservations
from .snapshot import declarations

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Deployment:
    """Bind each qualified action and fact source to a reviewed revision."""

    plan: str
    connectors: tuple[Connector, ...]
    facts: dict[str, str]
    selector: Selector
    build: str
    intent: IntentContract | None = None

    def controls(self) -> list[Data]:
        gates = ("integration", "security", "load", "recovery", "modelQuality")
        controls = [dict(property=name, verdict="EXTERNAL") for name in gates] + [
            dict(property="qualification", connector=c.descriptor(), verdict="EXTERNAL")
            for c in self.connectors
        ]
        if self.intent is not None:
            controls.append(
                dict(property="intentContract", verdict="EXTERNAL", pin=self.intent.pin)
            )
        return controls

    def review(
        self, path: str | Path, *, restrictions: Restrictions | None = None
    ) -> Data:
        """List the pin and exact control records an independent reviewer must address."""
        policy, report = _verified(path, restrictions)
        with policy:
            requirements = [r for r in report["properties"] if r["verdict"] != "PROVEN"]
            return dict(pin=self.pin(policy), controls=requirements + self.controls())

    def pin(self, policy: Policy) -> str:
        parts = [
            "assistant-v1",
            self.build,
            policy.bundle,
            policy.exports,
            self.plan,
            [c.descriptor() for c in self.connectors],
            self.facts,
            self.selector.pin(),
        ]
        if self.intent is not None:
            self.intent.bind(policy.bundle, policy.exports)
            parts.append({"intentContract": self.intent.pin})
        return digest(parts)


class _Routes(Application):
    def __init__(
        self,
        app: Application,
        db: AssistantStore,
        adapters: dict[str, _Adapter],
        facts: dict[str, str],
    ):
        self.app, self.db, self.adapters, self.facts = app, db, adapters, facts
        self.actions = {
            name.rsplit(".", 1)[1]: adapter for name, adapter in adapters.items()
        }

    def look(self, fact: str, key: Data) -> Observation:
        return self.adapters[self.facts[fact]].look(fact, key)

    def propose(self, request: Request, facts: dict[str, list[Data]]) -> list[Data]:
        offers = self.app.propose(request, facts)
        if "selected" in request.context:
            return [p for p in offers if p == request.context["selected"]]
        return offers

    def ask(self, question: Question) -> None:
        self.app.ask(question)

    def describe(self, proposal: Data) -> str:
        return self.app.describe(proposal)

    @traced("tool")
    def send(self, order: Order) -> Accepted | None:
        return self.actions[order.action].send(order)

    @traced("verify")
    def trace(self, operation: str) -> Final | NotSeen | Refused:
        action = self.db.operation(operation).state["action"]
        return self.adapters[action].trace(operation)


class Assistant(_Service):
    """Public commands authenticate sessions. Only the worker calls work()."""

    store: AssistantStore

    def __init__(
        self,
        path: str | Path,
        deployment: Deployment,
        *,
        url: str,
        pin: str,
        authenticate: Callable[[object], str],
        allowed: Callable[[str, str, Data], bool],
        accept_control: Callable[[str, Data], bool],
        application: Application,
        grants: Callable[[str, str, Data, str], list[Data]] | None = None,
        restrictions: Restrictions | None = None,
        telemetry: Telemetry | None = None,
        recovery_only: bool = False,
        watch: Watch = lambda event: None,
    ):
        policy, report = _verified(path, restrictions)
        self._policy = policy
        self._deployment = deployment
        self._telemetry = telemetry
        self._recovery_only = recovery_only
        self._authenticate, self._allowed, self._watch = authenticate, allowed, watch
        _require(bool(deployment.build) and deployment.pin(policy) == pin, "UNPINNED")
        if recovery_only:
            self._pin = pin
        else:
            self._review(report, pin, accept_control)
        plan = Plan(policy, deployment.plan)
        # A reversal gets its own explicit approval. Liability is not metered here.
        _require(plan.declared["undo"] is None, "UNDO_LIMIT_UNSUPPORTED")
        actions = declarations(policy.bundle, "action")
        proofs = declarations(policy.bundle, "evidence")
        routes = {c.endpoint.action: c for c in deployment.connectors}
        tenants = {c.endpoint.tenant for c in routes.values()}
        _require(
            len(routes) == len(deployment.connectors)
            and set(routes) == set(actions)
            and len(tenants) == 1
            and all(c.endpoint.writes for c in routes.values())
            and "complete" not in policy.exports["records"]["History"],
            "ASSISTANT_SCOPE",
        )
        costs = {_contract(policy, action) for action in actions}
        _require(len(costs) == 1, "SPEND_FIELD")
        self.store = AssistantStore(
            url, tenants.pop(), deployment=pin, spend_field=costs.pop()
        )
        self.store.validate = self._validate
        self.store.recovery_only = recovery_only

        if isinstance(authenticate, Introspection):
            _require(authenticate.tenant == self.store.tenant, "IDENTITY_TENANT")
        adapters = {}
        for action, decl in actions.items():
            _require(
                bool(decl["acquire"]) and len(decl["confirm"]) == 1, "ACTION_CONTRACT"
            )
            proof = proofs[decl["confirm"][0][1][2]]
            adapters[action] = _Adapter(
                application, routes[action].open(), self.store, proof["issuer"]
            )
        self._adapter = _Routes(
            application, self.store, adapters, dict(deployment.facts)
        )
        self._runner = Runner(
            policy,
            self._adapter,
            self.store,
            grants=grants,
            eligible=lambda who, role, subject: allowed(
                who, "approve:" + role, subject
            ),
            active=self._active,
            permitted=allowed,
            max_failures=4,
            intent=deployment.intent,
        )
        self._field = self._runner.goal["subject"].split(".")[1]
        keys = self._runner.keys.values()
        _require(
            set(self._runner.actions) == set(routes)
            and bool(keys)
            and all(field == self._field for _, field in keys)
            and set(deployment.facts) == {name for name, _ in keys}
            and set(deployment.facts.values()) <= routes.keys(),
            "FACT_SUBJECT",
        )

    def _check_controls(self) -> None:
        super()._check_controls()
        _require(self._deployment.pin(self._policy) == self._pin, "DEPLOYMENT_CHANGED")
        for control in self._deployment.controls():
            _require(
                self._accept_control(self._pin, control) is True,
                "UNQUALIFIED"
                if control["property"] == "qualification"
                else "QUALIFICATION_MISSING",
            )

    def _active(self) -> str:
        _require(not self._recovery_only, "RECOVERY_ONLY")
        return super()._active()

    def ready(self) -> None:
        self._active()
        self.store.metrics()
        self.store.queue()

    def _plan(self, state: Data) -> Plan:
        return Plan(self._policy, self._deployment.plan, state["plan"])

    def start(
        self, session: object, request: Data, key: str, *, principal: str | None = None
    ) -> str:
        """Idempotent intake and preflight. No external write occurs here."""
        request = deepcopy(request)
        actor = self._check(session, "read", request)
        self._active()
        _require(isinstance(key, str) and bool(key.strip()), "COMMAND_KEY")
        by = actor if principal is None else principal
        plan = Plan(self._policy, self._deployment.plan)
        subject = request[self._field]
        for _, action, _ in plan.declared["steps"]:
            if self._allowed(by, action, deepcopy(subject)) is not True:
                raise PermissionError("ACCESS_DENIED")
        _require(
            self._policy.intake(request, self.store.tenant)["verdict"] == "ALLOW",
            "REQUEST",
        )
        identity = dict(request=request, actor=actor, by=by)
        id = digest([self._runner.module, self.store.tenant, key])
        with segment(
            self._telemetry, self.store.tenant, id, self._deployment.build
        ) as link:
            return self._prepare(id, identity, plan, link)

    @traced("plan")
    def _prepare(self, id: str, identity: Data, plan: Plan, link: Data | None) -> str:
        request, by, actor = identity["request"], identity["by"], identity["actor"]
        length = int(self._runner.graph["bounds"]["elapsedSeconds"])
        row = self.store.create(
            id,
            identity
            | dict(
                trace=link,
                status="PREPARING",
                plan=plan.state,
                runs={},
                deadline=stamp(utcnow() + timedelta(seconds=length)),
            ),
        )
        s = row["state"]
        _require(all(s[k] == v for k, v in identity.items()), "KEY_REUSED")
        if s["status"] != "PREPARING":
            return id
        plan = self._plan(s)
        snapshots = {}
        selector = self._deployment.selector
        for step, action, _ in plan.declared["steps"]:
            preview = self._runner.preview(
                request,
                by=by,
                actor=actor,
                key=digest([id, step]),
                action=action,
                deadline=s["deadline"],
                context=dict(step=step),
            )
            _require(bool(preview.passing), "NO_CANDIDATES")
            ledger = Reservations(self.store, self._runner.module, id, step, selector)
            self._active()
            selection = selector.pick(
                ledger, self._policy, action, request, preview.passing, self._watch
            )
            snapshots[step] = preview.snapshot(selection)
        now = stamp(utcnow())
        for snapshot in snapshots.values():
            snapshot.update(instant=now, cutoff=now)
        review = plan.review(snapshots)
        status = (
            "REVIEW" if review["decision"]["verdict"] == "NEEDS_APPROVAL" else "BLOCKED"
        )
        s.update(snapshots=snapshots, review=review, status=status)
        if not self.store.update(row):
            _require(
                self.store.load(id)["state"]["status"] != "PREPARING", "RETRY_COMMAND"
            )
        return id

    def inspect(self, session: object, id: str) -> Run:
        # A child contains the complete proposal and the provider receipt.
        run = self._runner.read(id)
        who = self._check(session, "inspect", run.request)
        role = Plan(self._policy, self._deployment.plan).role
        if not self._runner._eligible(dict(request=run.request), role, who):
            raise PermissionError("REVIEWER")
        return run

    def inspect_plan(self, session: object, id: str) -> Data:
        s = self.store.load(id)["state"]
        who = self._check(session, "inspect", s["request"])
        plan = self._plan(s)
        progress = dict(status=s["status"], steps=plan.state["steps"], runs=s["runs"])
        if not self._runner._eligible(s, plan.role, who):
            return progress
        terms = {}
        for step, snapshot in s.get("snapshots", {}).items():
            record = self._runner.decls[snapshot["action"]]["input"][1]
            terms[step] = dict(
                action=snapshot["action"],
                proposal=record_view(
                    self._policy.bundle,
                    self._policy.exports,
                    record,
                    snapshot["candidates"][0],
                    tenant=self.store.tenant,
                    audience="reviewer",
                ),
            )
        review = s.get("review", {})
        return dict(
            **progress,
            role=plan.role,
            terms=terms,
            fingerprint=review.get("fingerprint"),
            totals=review.get("totals"),
            preflight=review.get("decision"),
        )

    def decide(self, session: object, id: str, fingerprint: str, *, yes: bool) -> None:
        row = self.store.load(id)
        s = row["state"]
        who = self._check(session, "answer", s["request"])
        plan = self._plan(s)
        _require(
            type(yes) is bool
            and s["status"] == "REVIEW"
            and fingerprint == s["review"]["fingerprint"],
            "STALE_REVIEW",
        )
        _require(self._runner._eligible(s, plan.role, who), "REVIEWER")
        s.update(reviewer=who, status="DECLINED")
        if yes:
            self._active()
            now = stamp(utcnow())
            snapshots = {
                k: v | dict(instant=now, cutoff=now) for k, v in s["snapshots"].items()
            }
            approved = plan.agree(snapshots, at=now)
            _require(approved["decision"]["verdict"] == "ALLOW", "STALE_REVIEW")
            s["status"] = "OPEN"
        _require(self.store.update(row), "STALE_REVIEW")

    def stop(self, session: object, id: str) -> None:
        row = self.store.load(id)
        s = row["state"]
        who = self._check(session, "revoke", s["request"])
        _require(s["status"] == "OPEN", "PLAN_CLOSED")
        self._plan(s).stop()
        s["revokedBy"] = who
        _require(self.store.update(row), "PLAN_CHANGED")

    def _validate(self, s: Data, record: Record) -> None:
        """Bind the current step to reviewed terms before atomic admission."""
        _require(not self._recovery_only, "RECOVERY_ONLY")
        plan = self._plan(s)
        ctx = record.state["context"]
        phase, step = ctx["phase"], ctx["step"]
        _require(
            s["status"] == "OPEN"
            and plan.next() == (phase, step)
            and s["runs"].get(phase + "." + step) == record.id,
            "PLAN_CHANGED",
        )
        if phase == "undo":
            # A separate action, with its own current approval and evidence.
            _require(record.state["action"] == plan.undoes[step], "UNDO_ACTION")
            return
        _require(
            not plan.failing and self._runner._eligible(s, plan.role, s["reviewer"]),
            "REVOKED",
        )
        now = stamp(utcnow())
        # Re-evaluate the original joint authorization, including its expiry.
        # Runner independently re-reads current facts and checks this action.
        review = self._policy.plan(
            plan.id,
            [
                s["snapshots"][name] | dict(instant=now, cutoff=now)
                for name in plan.undoes
            ],
            [plan.state["consent"]],
        )
        approved = next(item for item in review["steps"] if item["step"] == step)
        _require(
            review["decision"]["verdict"] == "ALLOW"
            and approved["operation"] == record.operation
            and s["snapshots"][step]["candidates"]
            == [record.state["order"]["proposal"]],
            "STALE_PLAN",
        )

    def _advance(self, row: Data) -> None:
        s, id = row["state"], row["id"]
        plan = self._plan(s)
        next_step = plan.next()
        if not next_step:
            s["status"] = plan.result
            self.store.update(row)
            return
        phase, step = next_step
        undo = phase == "undo"
        slot = phase + "." + step
        key = digest([id, phase, step])
        if slot not in s["runs"]:
            plan.record(step, "UNDOING" if undo else "STARTED")
            s["runs"][slot] = self._runner._id(key, self.store.tenant)
            if not self.store.update(row):
                return
            row = self.store.load(id)
            s = row["state"]
            plan = self._plan(s)
            if plan.next() != (phase, step):
                return
        child = self._runner.find(key, self.store.tenant)
        if child is None:
            self._active()
            snapshot = s["snapshots"][step]
            ctx = dict(assistantPlan=id, phase=phase, step=step, trace=s.get("trace"))
            if not undo:
                ctx["selected"] = snapshot["candidates"][0]
            else:
                original = self._runner.read(s["runs"]["do." + step])
                ctx["receipt"] = original.receipt
                ctx["operation"] = original.operation
            child = self._runner.start(
                s["request"],
                key,
                by=s["by"],
                actor=s["actor"],
                action=plan.undoes[step] if undo else snapshot["action"],
                context=ctx,
                deadline=s["deadline"] if not undo else None,
                plan=None if undo else plan,
                step=step,
            )
        if child.status in ("WAITING", "HANDED_OVER"):
            self.store.touch(id)
            return
        # SETTLED can close an unproven effect. Only a confirmed stop permits
        # the plan to turn back, even if a new terminal status is added later.
        if child.status not in ("DONE", "STOPPED"):
            log.error(
                "Plan %s requires investigation for child %s (%s)",
                id,
                child.id,
                child.status,
            )
            self.store.touch(id)
            return
        success = child.status == "DONE"
        plan.record(
            step,
            ("UNDONE" if success else "KEPT")
            if undo
            else ("DONE" if success else "FAILED"),
        )
        s["status"] = plan.result
        self.store.update(row)

    def work(self) -> list[Run]:
        if self._recovery_only:
            return self._runner._work(self._trace)
        for row in self.store.queue():
            try:
                self._advance(row)
            except Exception as exc:
                log.error("Plan %s stalled (%s)", row["id"], type(exc).__name__)
                self.store.touch(row["id"])
        return self._runner._work(self._trace)

    def _trace(self, record: Record) -> AbstractContextManager:
        ctx = record.state["context"]
        return segment(
            self._telemetry,
            self.store.tenant,
            ctx["assistantPlan"],
            self._deployment.build,
            ctx.get("trace"),
        )
