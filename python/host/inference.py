"""One-shot internal structured inference. The sandbox only accepts recorded data."""

from dataclasses import asdict
from typing import Callable
from psycopg.types.json import Jsonb
from yodel import AgentSpec, Data, digest, canonical, decode
from yodel.deployment import validate_reply
from . import store
from .telemetry import traced, step
from .controller import Deployment
from .policy import authenticate, compose, identifier, require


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
    actor = authenticate(dep.issuer, token, dep.tenant, "invoke", now)
    require(
        actor["agent"] == spec.id
        and set(projection) == set(spec.projection)
        and len(canonical(projection)) <= 65536
        and spec.limits.turns == 1,
        "PROJECTION",
    )
    key = (identifier(objective), identifier(node))
    fingerprint = digest(
        [
            actor["principal"],
            asdict(spec),
            prompt,
            projection,
            sorted(handles),
            revision,
            sorted(tools),
        ]
    )
    # Internal sandbox price is one cent per thousand tokens, rounded up.
    tokens = spec.limits.tokens
    price = (tokens + 999) // 1000
    with store.connect(dep.url) as db, store.transaction(db):
        policy = store.policy(db)
        compose(policy).check("invoke")
        require(not policy["stops"], "STOPPED")
        store.lock(db, "inference:" + objective)
        prior = db.execute(
            """SELECT fingerprint,disposition,artifact,r.tokens,r.cents FROM invocations
          LEFT JOIN replies r USING(tenant,objective,invocation)
          WHERE tenant=current_user AND objective=%s AND invocation=%s""",
            key,
        ).fetchone()
        if prior:
            require(prior.pop("fingerprint") == fingerprint, "ID_REUSE")
            if current() != revision:
                return dict(disposition="STALE")
            return prior if prior["disposition"] else dict(disposition="UNRESOLVED")
        require(current() == revision, "STALE")
        totals = store.one(
            db,
            """SELECT coalesce(sum(coalesce(r.tokens,i.tokens)),0) tokens,
            coalesce(sum(coalesce(r.cents,i.cents)),0) cents FROM invocations i
            LEFT JOIN replies r USING(tenant,objective,invocation)
            WHERE tenant=current_user AND objective=%s""",
            (objective,),
        )
        require(
            totals["tokens"] + tokens <= budget[0]
            and totals["cents"] + price <= budget[1],
            "MODEL_BUDGET",
        )
        db.execute(
            """INSERT INTO invocations(objective,invocation,principal,agent,fingerprint,revision,model,prompt,tokens,cents)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                *key,
                actor["principal"],
                spec.id,
                fingerprint,
                revision,
                spec.model,
                prompt,
                tokens,
                price,
            ),
        )
    # No lock, credential or callback is handed to the scripted runner.
    with step("model"):
        answer = decode(canonical(script))
    if answer.get("timeout") or answer.get("seconds", 0) >= spec.limits.seconds:
        return dict(disposition="TIMEOUT")
    used = answer.get("tokens")
    require(type(used) is int and 0 <= used <= tokens, "MODEL_LIMIT")
    cost = (used + 999) // 1000
    try:
        reply = validate_reply(
            answer["reply"],
            handles=handles,
            tools=set(spec.tools).intersection(tools),
            codes={"ambiguous"},
        )
        require(check(reply) is True, "CHECK")
        outcome = reply["tag"]
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        reply = {}
        outcome = "INVALID"
    with store.connect(dep.url) as db, store.transaction(db):
        if current() != revision or store.policy(db)["stops"]:
            outcome = "STALE"
            reply = {}
        db.execute(
            "INSERT INTO replies(objective,invocation,disposition,artifact,tokens,cents) VALUES(%s,%s,%s,%s,%s,%s)",
            (*key, outcome, Jsonb(reply), used, cost),
        )
        store.audit(
            db,
            dep.audit,
            actor,
            "model:" + objective,
            outcome,
            dict(
                invocation=node,
                revision=revision,
                artifact=digest(reply),
                tokens=used,
                cents=cost,
            ),
            now,
        )
    return dict(disposition=outcome, artifact=reply, tokens=used, cents=cost)
