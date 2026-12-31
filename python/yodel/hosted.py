"""Opt-in, single-action HTTPS host. See HOSTED.md for the provider contract.

The caller, identity directory and application callbacks are trusted server code.
Only this worker gets a token supplier. No endpoint comes from the assistant.
"""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict, dataclass
from http.client import HTTPSConnection
from email.utils import parsedate_to_datetime
from pathlib import Path
import random
import re
import threading
import time
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from .connectors import Transport

from . import Data, call, canonical, decode, digest, require_clean
from .policy import Policy, sources, stamp
from .intent import IntentContract
from .postgres import PostgresStore
from .restrictions import Restrictions
from .runner import (
    Accepted,
    Application,
    Final,
    NotSeen,
    Observation,
    Order,
    Question,
    Refused,
    Request,
    Run,
    Runner,
    utcnow,
)
from .snapshot import connector, declarations, limits


@dataclass(frozen=True)
class Endpoint:
    tenant: str
    account: str
    host: str
    action: str
    revision: str
    writes: bool = False

    def __post_init__(self) -> None:
        if type(self.writes) is not bool or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", field)
            for field in (
                self.tenant,
                self.account,
                self.host,
                self.action,
                self.revision,
            )
        ):
            raise ValueError("ENDPOINT")

    def pin(self, policy: Policy, *, intent: IntentContract | None = None) -> str:
        parts = ["hosted-https-v1", asdict(self), policy.bundle, policy.exports]
        if intent is not None:
            intent.bind(policy.bundle, policy.exports)
            parts.append({"intentContract": intent.pin})
        return digest(parts)


def _require(ok: bool, code: str) -> None:
    if not ok:
        raise ValueError(code)


def _retry_delay(value: str) -> float:
    if re.fullmatch(r"[0-9]{1,9}", value):
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        return 60.0


class IdempotencyConflict(ConnectionError):
    """The provider explicitly rejected a key reused with different terms."""


class _Client:
    """One HTTPS origin, bounded per-worker concurrency and a shared cooldown."""

    def __init__(self, endpoint: Endpoint, token: Callable[[], str]):
        self.endpoint, self.token = endpoint, token
        self.capacity = threading.BoundedSemaphore(4)
        self.lock = threading.Lock()
        self.failures = 0
        self.resume = 0.0
        self.next_call = 0.0

    def request(
        self,
        path: str,
        *,
        body: Data | None = None,
        headers: dict[str, str] | None = None,
    ) -> Data:
        with self.capacity:
            with self.lock:
                now = time.monotonic()
                if self.resume > now:
                    raise ConnectionError("COOLDOWN")
                start = max(self.next_call, now)
                self.next_call = start + 0.05
            time.sleep(start - now)
            try:
                result = self._exchange(path, body, headers or {})
            except Exception:
                with self.lock:
                    self.failures += 1
                    if self.failures >= 5:
                        self.resume = max(self.resume, time.monotonic() + 30)
                raise
            with self.lock:
                self.failures = 0
            return result

    def _exchange(self, path: str, body: Data | None, headers: dict[str, str]) -> Data:
        token = self.token()
        _require(
            isinstance(token, str) and bool(re.fullmatch(r"[!-~]+", token)), "TOKEN"
        )
        ep = self.endpoint
        raw = canonical(body) if body is not None else None
        _require(len(raw or b"") <= 1_048_576, "REQUEST_SIZE")
        with self.lock:
            if self.resume > time.monotonic():
                raise ConnectionError("COOLDOWN")
        if path == "operations":
            _require(stamp(utcnow()) < headers["X-Deadline"], "EXPIRED")
        conn = HTTPSConnection(ep.host, timeout=5)
        try:
            conn.request(
                "GET" if body is None else "POST",
                "/v1/" + path,
                raw,
                {
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "X-Tenant": ep.tenant,
                    "X-Account": ep.account,
                    "X-Revision": ep.revision,
                    **headers,
                },
            )
            response = conn.getresponse()
            if response.status in (429, 503):
                retry = response.getheader("Retry-After", "") or ""
                delay = _retry_delay(retry)
                with self.lock:
                    self.resume = max(
                        self.resume, time.monotonic() + delay + random.random()
                    )
            accepted = (200, 201, 202) if path == "operations" else (200,)
            if path == "operations" and response.status == 409:
                raise IdempotencyConflict("HTTP_409")
            if response.status not in accepted:
                raise ConnectionError(f"HTTP_{response.status}")
            length = response.getheader("Content-Length")
            data = response.read(1_048_577)
            _require(length is None or length == str(len(data)), "RESPONSE_LENGTH")
            _require(len(data) <= 1_048_576, "RESPONSE_SIZE")
            row = decode(data)
            _require(
                isinstance(row, dict)
                and row.get("tenant") == ep.tenant
                and row.get("account") == ep.account
                and row.get("revision") == ep.revision,
                "PROVIDER_SCOPE",
            )
            return dict(row)
        finally:
            conn.close()


class _Adapter(Application):
    def __init__(
        self, app: Application, client: "Transport", store: PostgresStore, issuer: str
    ):
        self.app, self.client, self.store, self.issuer = app, client, store, issuer

    def propose(self, request: Request, facts: dict[str, list[Data]]) -> list[Data]:
        return self.app.propose(request, facts)

    def choose(self, request: Request, passing: list[Data]) -> Data | None:
        return self.app.choose(request, passing)

    def describe(self, proposal: Data) -> str:
        return self.app.describe(proposal)

    def ask(self, question: Question) -> None:
        self.app.ask(question)

    def look(self, fact: str, key: Data) -> Observation:
        _require(key["tenant"] == self.client.endpoint.tenant, "TENANT")
        row = self.client.request("facts", body=dict(fact=fact, subject=key))
        _require(
            row.get("fact") == fact
            and row.get("subject") == key
            and isinstance(row.get("rows"), list)
            and row.get("next") is None,
            "FACT_BINDING",
        )
        return Observation(
            row["rows"],
            row["issuer"],
            row["observed"],
            row["version"],
            row["validUntil"],
            row["complete"],
        )

    def send(self, order: Order) -> Accepted | None:
        ep = self.client.endpoint
        _require(
            ep.writes and order.action == ep.action.rsplit(".", 1)[-1], "READ_ONLY"
        )
        conditions = order.conditions or {}
        _require(bool(conditions), "PRECONDITION")
        versions = {key: c["version"] for key, c in conditions.items()}
        guard = (
            {"If-Match": f'"{next(iter(versions.values()))}"'}
            if len(versions) == 1
            else {"X-Yodel-Versions": canonical(versions).decode("ascii")}
        )
        deadline = min(
            order.deadline or "", *(c["valid_until"] for c in conditions.values())
        )
        _require(stamp(utcnow()) < deadline, "EXPIRED")
        # No redirects or transport retries. Only authenticated lookup is final.
        result = self.client.request(
            "operations",
            body=order.payload,
            headers={
                "Idempotency-Key": order.operation,
                "X-Action": ep.action,
                **guard,
                "X-Deadline": deadline,
            },
        )
        if (
            result.get("operation") == order.operation
            and result.get("status") == "accepted"
        ):
            return Accepted()
        return None

    def trace(self, operation: str) -> Final | NotSeen | Refused:
        stored = self.store.operation(operation)
        row = self.client.request("operations/" + operation)
        _require(
            row.get("operation") == operation
            and row.get("issuer") == self.issuer
            and row.get("action") == self.client.endpoint.action
            and row.get("payloadDigest") == digest(stored.state["order"]["payload"]),
            "PROOF_BINDING",
        )
        if (
            row.get("final") is not True
            or row.get("complete") is not True
            or row.get("next") is not None
        ):
            return NotSeen()
        if (
            row.get("status") == "refused"
            and row.get("effects") == []
            and row.get("excluded") is True
            and row.get("receipt") is None
        ):
            return Refused("PROVIDER_EXCLUDED")
        receipt = row.get("receipt")
        effects = row.get("effects")
        if (
            row.get("status") == "completed"
            and row.get("excluded", False) is False
            and isinstance(receipt, dict)
            and receipt.get("operation") == operation
            and isinstance(effects, list)
            and len(effects) == 1
            and isinstance(effects[0], str)
            and effects[0]
        ):
            return Final(receipt)
        return NotSeen()


def _verified(
    path: str | Path, restrictions: Restrictions | None
) -> tuple[Policy, Data]:
    inputs = sources(path)
    inputs["strictArithmetic"] = True
    if restrictions:
        inputs["restrictions"] = restrictions.checked(inputs)
    bundle = call("compile", **inputs)
    require_clean(bundle)
    policy = Policy(bundle, inputs["exports"])
    report = call("verifyGraph", states=8192, **inputs)
    _require(report["program"] == policy.digest and len(report["graphs"]) == 1, "GRAPH")
    required = {
        "authorization",
        "approval",
        "evidence",
        "privacy",
        "composition",
        "recovery",
        "exclusivity",
        "budget",
    }
    _require(
        required <= {row["property"] for row in report["properties"]},
        "CONTROL_MISSING",
    )
    return policy, report


def _contract(policy: Policy, action: str) -> str | None:
    bundle = policy.bundle
    actions = declarations(bundle, "action")
    contract = connector(bundle, policy.exports, action)
    capabilities = {
        f"{policy.exports['module']}.{name}"
        for name in (
            "AtomicGuard",
            "AuthoritativeProof",
            "IntentCoverage",
            "OperationLookup",
        )
    }
    _require(
        contract.get("mode") == "HOSTED_HTTPS"
        and contract["profile"] == "SingleAttempt"
        and set(contract.get("requires", [])) == capabilities
        and "write" in contract.get("effect", [])
        and contract.get("costs", {}).get("writes") == "1"
        and bool(contract.get("permittedFields")),
        "HOSTED_MANIFEST",
    )
    fields = policy.exports["records"][actions[action]["input"][1]]
    # The core otherwise permits a proposal to supply its own operation ID.
    _require("operation" not in fields, "OPERATION_MUST_BE_DERIVED")
    meters = limits(bundle, policy.exports, action)
    cost = contract.get("amounts", {}).get("spend")
    _require(
        "liability" not in meters
        and ("spend" not in meters or cost is not None)
        and (cost is None or fields.get(cost) == "USD"),
        "UNMETERED",
    )
    return cost


class _Service:
    _adapter: Application
    _field: str
    _runner: Runner
    _policy: Policy
    _allowed: Callable[[str, str, Data], bool]
    _authenticate: Callable[[Any], str]
    store: PostgresStore

    def _review(
        self, report: Data, pin: str, accept_control: Callable[[str, Data], bool]
    ) -> None:
        self._accept_control = accept_control
        self._pin = pin
        self._controls = [
            row for row in report["properties"] if row["verdict"] != "PROVEN"
        ]
        self._check_controls()

    def _check_controls(self) -> None:
        for row in self._controls:
            _require(
                row["verdict"] in ("RUNTIME_CHECK", "EXTERNAL")
                and self._accept_control(self._pin, deepcopy(row)) is True,
                "CONTROL_UNVERIFIED",
            )

    def _active(self) -> str:
        self._check_controls()
        self.store.check_active(self._runner.module)
        return self._policy.digest

    def _check(self, session: Any, right: str, request: Data) -> str:
        who = self._authenticate(session)
        subject = request[self._field]
        if (
            not isinstance(who, str)
            or not who.strip()
            or subject["tenant"] != self.store.tenant
            or self._allowed(who, right, deepcopy(subject)) is not True
        ):
            raise PermissionError("ACCESS_DENIED")
        return who

    def inspect(self, session: Any, id: str) -> Run:
        run = self._runner.read(id)
        self._check(session, "inspect", run.request)
        return run

    def answer(self, session: Any, question: str, *, yes: bool) -> None:
        run = self._runner.read(question.rsplit(".", 1)[0])
        who = self._check(session, "answer", run.request)
        self._runner.answer(question, yes=yes, by=who, at=utcnow())

    def revoke(self, session: Any, question: str) -> None:
        run = self._runner.read(question.rsplit(".", 1)[0])
        who = self._check(session, "revoke", run.request)
        self._runner.revoke(question, by=who)

    def reconcile(self, session: Any, id: str) -> str:
        run = self._runner.read(id)
        who = self._check(session, "reconcile", run.request)
        _require(run.status == "HANDED_OVER" and bool(run.operation), "NOT_HANDED_OVER")
        found = self._adapter.trace(run.operation or "")
        if not isinstance(found, (Final, Refused)):
            return run.status
        receipt = found.receipt if isinstance(found, Final) else found
        return self._runner.settle(run, receipt, by=who).status

    def close(self) -> None:
        self._policy.close()


class Hosted(_Service):
    """A server-side host for one action. All public user commands authenticate.

    Keep work() and the returned run objects on the trusted side of the API.
    Access checks receive a canonical identity, a permission and the subject.
    """

    def __init__(
        self,
        path: str | Path,
        endpoint: Endpoint,
        *,
        url: str,
        pin: str,
        token: Callable[[], str],
        authenticate: Callable[[Any], str],
        allowed: Callable[[str, str, Data], bool],
        accept_control: Callable[[str, Data], bool],
        application: Application,
        restrictions: Restrictions | None = None,
        intent: IntentContract | None = None,
    ):
        policy, report = _verified(path, restrictions)
        bundle = policy.bundle
        _require(endpoint.pin(policy, intent=intent) == pin, "UNPINNED")
        if intent is not None:
            report = dict(
                report,
                properties=[
                    *report["properties"],
                    dict(property="intentContract", verdict="EXTERNAL", pin=intent.pin),
                ],
            )
        self._review(report, pin, accept_control)
        actions = declarations(bundle, "action")
        proofs = declarations(bundle, "evidence")
        _require(
            set(actions) == {endpoint.action}
            and len(proofs) == 1
            and bool(actions[endpoint.action]["acquire"])
            and len(declarations(bundle, "fact")) == 1
            and "complete" not in policy.exports["records"]["History"],
            "HOSTED_SCOPE",
        )
        cost = _contract(policy, endpoint.action)
        self.endpoint, self._allowed, self._authenticate = (
            endpoint,
            allowed,
            authenticate,
        )
        self._policy = policy
        self.store = PostgresStore(
            url, endpoint.tenant, deployment=pin, spend_field=cost
        )
        self._adapter = _Adapter(
            application,
            _Client(endpoint, token),
            self.store,
            next(iter(proofs.values()))["issuer"],
        )
        self._runner = Runner(
            policy,
            self._adapter,
            self.store,
            eligible=lambda person, role, subject: allowed(
                person, "approve:" + role, subject
            ),
            permitted=allowed,
            active=self._active,
            max_failures=4,
            intent=intent,
        )
        _require(
            len(self._runner.keys) == 1 and endpoint.action in self._runner.actions,
            "HOSTED_GRAPH",
        )
        self._field = self._runner.goal["subject"].split(".")[1]

        # The permission check and the fact read must address the same subject.
        ((_, about),) = self._runner.keys.values()
        _require(about == self._field, "FACT_SUBJECT")

    def preview(self, session: Any, request: Data) -> tuple[Data, ...]:
        request = deepcopy(request)
        who = self._check(session, "read", request)
        self._active()
        return self._runner.preview(request, by=who).passing

    def start(self, session: Any, request: Data, key: str) -> str:
        _require(self.endpoint.writes, "READ_ONLY")
        request = deepcopy(request)
        who = self._check(session, self.endpoint.action, request)
        self._active()
        return self._runner.start(request, key, by=who).id

    def work(self) -> list[Run]:
        _require(self.endpoint.writes, "READ_ONLY")
        return self._runner.work()
