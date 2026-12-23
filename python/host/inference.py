"""Structured inference with a durable reservation for every request to a model.

`invoke` runs one recorded turn. `run` drives an agent declared with `yodel.Agent`,
through the same ledger.
"""

from dataclasses import dataclass, replace
from typing import Any, Callable
from psycopg.types.json import Jsonb
from yodel import AgentSpec, Data, digest, canonical, decode
from yodel import turn
from yodel.deployment import Registry, validate_reply
from yodel.models import Answer, Binding, Model, Price, Request, Usage, Watch
from yodel.turn import Attempt, Claim, Result, unknown
from . import store
from .telemetry import traced, step
from .controller import Deployment
from .policy import authenticate, compose, identifier, require

# Millionths of a dollar in a cent.
CENT = 10_000
TAGS = {"ProposedCall", "Clarify", "Finish", "Abstain"}


def cents(micros: int) -> int:
    return -(-micros // CENT)


class WholeCents(Price):
    """Charges each call in whole cents, so a budget counts what callers are told."""

    def cost(self, usage: Usage) -> int:
        return cents(super().cost(usage)) * CENT


@dataclass(frozen=True)
class Ledger:
    """Reservations of one objective. Nothing here is held while a model runs."""

    dep: Deployment
    actor: Data
    objective: str
    revision: str
    current: Callable[[], str]
    budget: tuple[int, int]
    now: int

    def reserve(self, claim: Claim) -> Attempt | None:
        key = (identifier(self.objective), identifier(claim.key))
        with store.connect(self.dep.url) as db, store.transaction(db):
            policy = store.policy(db)
            compose(policy).check("invoke")
            require(not policy["stops"], "STOPPED")
            store.lock(db, "inference:" + self.objective)
            prior = db.execute(
                """SELECT fingerprint,disposition,artifact,detail,r.tokens,
              coalesce(r.micros,r.cents::bigint*10000) micros FROM invocations
              LEFT JOIN replies r USING(tenant,objective,invocation)
              WHERE tenant=current_user AND objective=%s AND invocation=%s""",
                key,
            ).fetchone()
            if prior:
                require(prior["fingerprint"] == claim.fingerprint, "ID_REUSE")
                if self.current() != self.revision:
                    return Attempt("STALE", reason="CHANGED")
                return restore(prior, claim)
            if self.current() != self.revision:
                return Attempt("STALE", reason="MOVED")
            # What was spent, plus all of any reservation that never settled.
            totals = store.one(
                db,
                """SELECT coalesce(sum(coalesce(r.tokens,i.tokens)),0)::bigint tokens,
                coalesce(sum(coalesce(r.micros,r.cents::bigint*10000,
                  i.micros,i.cents::bigint*10000)),0)::bigint micros
                FROM invocations i LEFT JOIN replies r USING(tenant,objective,invocation)
                WHERE tenant=current_user AND objective=%s""",
                (self.objective,),
            )
            if (
                totals["tokens"] + claim.tokens > self.budget[0]
                or totals["micros"] + claim.micros > self.budget[1] * CENT
            ):
                return Attempt("REFUSED", reason="MODEL_BUDGET")
            db.execute(
                """INSERT INTO invocations(objective,invocation,principal,agent,fingerprint,revision,model,prompt,tokens,cents,micros)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    *key,
                    self.actor["principal"],
                    claim.agent,
                    claim.fingerprint,
                    self.revision,
                    claim.model,
                    claim.prompt,
                    claim.tokens,
                    cents(claim.micros),
                    claim.micros,
                ),
            )
        return None

    def settle(self, claim: Claim, attempt: Attempt) -> Attempt:
        with store.connect(self.dep.url) as db, store.transaction(db):
            if self.current() != self.revision or store.policy(db)["stops"]:
                attempt = Attempt("STALE", attempt.tokens, attempt.micros)
            disposition = named(attempt)
            db.execute(
                "INSERT INTO replies(objective,invocation,disposition,artifact,tokens,cents,micros,detail) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    self.objective,
                    claim.key,
                    disposition,
                    Jsonb(attempt.reply),
                    attempt.tokens,
                    cents(attempt.micros),
                    attempt.micros,
                    Jsonb(dict(problems=attempt.problems, reason=attempt.reason)),
                ),
            )
            store.audit(
                db,
                self.dep.audit,
                self.actor,
                "model:" + self.objective,
                disposition,
                dict(
                    invocation=claim.key,
                    revision=self.revision,
                    artifact=digest(attempt.reply),
                    tokens=attempt.tokens,
                    cents=cents(attempt.micros),
                ),
                self.now,
            )
        return attempt


def named(attempt: Attempt) -> str:
    """The stored name of a settled attempt. A valid one is named after its reply."""
    if attempt.outcome == "VALID":
        return str(attempt.reply["tag"])
    if attempt.reason == "OVERRUN":
        return "OVERRUN"
    return attempt.outcome


def restore(row: Data, claim: Claim) -> Attempt:
    """The attempt a stored row stands for."""
    name = row["disposition"]
    if name is None:
        return unknown(claim, "UNRESOLVED")
    outcome = "VALID" if name in TAGS else "INVALID" if name == "OVERRUN" else name
    detail = row["detail"] or dict(problems=[], reason="")
    return Attempt(
        outcome,
        row["tokens"],
        row["micros"],
        row["artifact"],
        detail["problems"],
        detail["reason"],
    )


class Traced:
    """Marks the part of a turn that waits for a model."""

    def __init__(self, adapter: Any):
        self.adapter = adapter

    def bound(self, model: Model, request: Request) -> int:
        found: int = self.adapter.bound(model, request)
        return found

    def send(self, model: Model, request: Request, watch: Watch) -> Answer:
        with step("model"):
            answer: Answer = self.adapter.send(model, request, watch)
            return answer


class Script:
    """One recorded reply, with the time and the tokens it is meant to take."""

    def __init__(self, script: Data):
        self.script = script

    def bound(self, model: Model, request: Request) -> int:
        return 0

    def send(self, model: Model, request: Request, watch: Watch) -> Answer:
        answer = decode(canonical(self.script))
        if answer.get("timeout"):
            raise TimeoutError
        seconds = answer.get("seconds", 0)
        if seconds >= request.seconds:
            raise TimeoutError
        return Answer(answer.get("reply"), Usage(0, answer.get("tokens")), model.id)


@traced("agent")
def invoke(
    dep: Deployment,
    token: Data,
    objective: str,
    node: str,
    now: int,
    *,
    spec: AgentSpec,
    prompt: str,
    projection: Data,
    handles: set[str],
    script: Data,
    check: Callable[[Data], bool],
    revision: str,
    current: Callable[[], str],
    budget: tuple[int, int] = (8000, 200),
    tools: frozenset[str] = frozenset(),
) -> Data:
    """One turn with a recorded reply. The sandbox never calls a provider."""
    actor = authenticate(dep.issuer, token, dep.tenant, "invoke", now)
    require(
        actor["agent"] == spec.id
        and set(projection) == set(spec.projection)
        and len(canonical(projection)) <= 65536
        and spec.limits.turns == 1,
        "PROJECTION",
    )
    tokens = spec.limits.tokens
    fingerprint = digest(
        [
            actor["principal"],
            spec.export(),
            prompt,
            projection,
            sorted(handles),
            revision,
            sorted(tools),
        ]
    )
    # Internal sandbox price is one cent per thousand tokens, rounded up.
    price = WholeCents("10", "10")
    whole = price.cost(Usage(0, tokens))
    claim = Claim(
        identifier(node), fingerprint, spec.id, spec.model, prompt, tokens, whole
    )

    def examine(answer: Answer) -> Attempt:
        try:
            reply = validate_reply(
                answer.reply,
                handles=handles,
                tools=set(spec.tools).intersection(tools),
                codes={"ambiguous"},
            )
            require(check(reply) is True, "CHECK")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as e:
            return Attempt("INVALID", reason=type(e).__name__)
        return Attempt("VALID", reply=reply)

    found = turn.ask(
        Ledger(dep, actor, objective, revision, current, budget, now),
        claim,
        Model(spec.model, price, Traced(Script(script))),
        Request("", projection, {}, {}, tokens, spec.limits.seconds),
        examine,
        lambda event: None,
    )
    if found.outcome == "REFUSED" or found.reason == "MOVED":
        require(False, "STALE" if found.reason == "MOVED" else found.reason)
    if found.outcome == "UNKNOWN":
        timeout = found.reason in ("TIMEOUT", "TimeoutError")
        return dict(disposition="TIMEOUT" if timeout else "UNRESOLVED")
    if found.reason == "CHANGED":
        return dict(disposition="STALE")
    return dict(
        disposition=named(found),
        artifact=found.reply,
        tokens=found.tokens,
        cents=cents(found.micros),
    )


@traced("agent")
def run(
    dep: Deployment,
    token: Data,
    objective: str,
    node: str,
    now: int,
    *,
    spec: AgentSpec,
    registry: Registry,
    revision: str,
    current: Callable[[], str],
    budget: tuple[int, int],
    **more: Any,
) -> Result:
    """Run a turn of a declared agent, with every attempt in the durable ledger.

    The models are the ones `registry` has pinned for the agent's profile. `budget` is
    the most tokens and cents the whole objective may use. The rest is what
    `yodel.turn.run` takes.
    """
    actor = authenticate(dep.issuer, token, dep.tenant, "invoke", now)
    require(actor["agent"] == spec.id, "PROJECTION")
    require(registry.tenant == dep.tenant, "DEPLOYMENT")
    pin = registry.pins.get("model." + spec.model, "")
    binding: Binding = registry.resolve("model", spec.model, pin)
    return turn.run(
        spec,
        key=identifier(node),
        binding=Binding(
            tuple(replace(m, adapter=Traced(m.adapter)) for m in binding.models)
        ),
        ledger=Ledger(dep, actor, objective, revision, current, budget, now),
        tenant=dep.tenant,
        scope=digest([actor["principal"], revision]),
        **more,
    )
