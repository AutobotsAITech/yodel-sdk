"""PostgreSQL transactions, ordered locks and append-only cost conversions."""

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from yodel import Data
from .policy import METERS, amount, identifier, require, sign

DB = psycopg.Connection[dict[str, Any]]


def connect(url: str) -> DB:
    return psycopg.connect(
        url,
        row_factory=dict_row,
        autocommit=True,
        options="-c search_path=yodel,pg_catalog -c lock_timeout=3000 -c statement_timeout=10000",
    )


def one(db: DB, sql: str, args: tuple = ()) -> Data:
    row = db.execute(sql, args).fetchone()
    require(row is not None, "NOT_FOUND")
    return dict(row or {})


def lock(db: DB, *keys: str) -> None:
    db.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(current_user||':'||k,0)) FROM (SELECT DISTINCT unnest(%s::text[]) k ORDER BY k) q",
        (list(keys),),
    )


@contextmanager
def transaction(db: DB) -> Iterator[None]:
    # Never retry a transaction that may have issued a sender continuation.
    require(
        db.info.transaction_status == psycopg.pq.TransactionStatus.IDLE,
        "NESTED_TRANSACTION",
    )
    try:
        with db.transaction():
            yield
    except (
        psycopg.errors.LockNotAvailable,
        psycopg.errors.SerializationFailure,
        psycopg.errors.DeadlockDetected,
    ) as e:
        raise RuntimeError("CONTENTION_RETRY_BY_COMMAND_KEY") from e


def policy(db: DB, exclusive: bool = False) -> Data:
    if exclusive:
        lock(db, "policy")
    else:
        db.execute(
            "SELECT pg_advisory_xact_lock_shared(hashtextextended(current_user||':policy',0))"
        )
    return one(
        db,
        "SELECT body FROM controls WHERE tenant=current_user ORDER BY version DESC LIMIT 1",
    )["body"]


def audit(
    db: DB,
    key: bytes,
    identity: Data,
    aggregate: str,
    event: str,
    projection: Data,
    now: int,
) -> None:
    lock(db, "audit:" + aggregate)
    prev = db.execute(
        "SELECT seq,seal FROM audit WHERE tenant=current_user AND aggregate=%s ORDER BY seq DESC LIMIT 1",
        (aggregate,),
    ).fetchone()
    seq = prev["seq"] + 1 if prev else 1
    previous = prev["seal"] if prev else ""
    entry = dict(
        tenant=identity["tenant"],
        principal=identity["principal"],
        agent=identity["agent"],
        actor=identity["actor"],
        event=event,
        at=now,
        projection=projection,
    )
    seal = sign(key, dict(aggregate=aggregate, seq=seq, previous=previous, entry=entry))
    db.execute(
        "INSERT INTO audit(aggregate,seq,previous,entry,seal) VALUES(%s,%s,%s,%s,%s)",
        (aggregate, seq, previous, Jsonb(entry), seal),
    )


def rebuild(key: bytes, history: list[Data]) -> Data:
    previous = ""
    state: Data = {}
    for seq, row in enumerate(history, 1):
        require(
            row["seq"] == seq
            and row["aggregate"] == history[0]["aggregate"]
            and row["previous"] == previous
            and row["seal"]
            == sign(
                key, {k: row[k] for k in ("aggregate", "seq", "previous", "entry")}
            ),
            "AUDIT_INTEGRITY",
        )
        state.update(row["entry"]["projection"])
        previous = row["seal"]
    return state


# Visit keys in owner,meter order and lock each row with its own primary-key
# lookup. The LATERAL locking subquery keeps the nested loop, so lock order and
# cost never depend on table statistics.
LOCK_BUDGETS = """SELECT b.ctid::text id,b.owner,b.meter,b.used,b.held,b.ceiling,c.cost
    FROM (SELECT * FROM unnest(%s::text[],%s::text[],%s::numeric[]) k(owner,meter,cost)
      ORDER BY owner,meter) c
    CROSS JOIN LATERAL (SELECT ctid,* FROM budgets x WHERE x.tenant=current_user
      AND x.owner=c.owner AND x.meter=c.meter FOR UPDATE) b"""


def lock_budgets(db: DB, keys: list[tuple[str, str]]) -> None:
    # Lock existing rows in the same owner,meter order that reserve, recheck
    # and convert use, before any upsert can take a row out of that order.
    require(
        db.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS,
        "TRANSACTION",
    )
    db.execute(
        LOCK_BUDGETS,
        ([k[0] for k in keys], [k[1] for k in keys], [Decimal(0)] * len(keys)),
    )


def configure_budget(db: DB, owner: str, meter: str, limit: str) -> None:
    require(meter in METERS, "METER")
    db.execute(
        """INSERT INTO budgets(owner,meter,ceiling) VALUES(%s,%s,%s)
      ON CONFLICT(tenant,owner,meter) DO UPDATE SET ceiling=excluded.ceiling""",
        (identifier(owner), meter, amount(limit)),
    )


def reserve(db: DB, operation: str, charges: dict[tuple[str, str], Decimal]) -> None:
    # Acquire every owner in canonical order before changing any balance.
    # One set operation per stage keeps the transaction short under contention.
    require(
        charges and db.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS,
        "TRANSACTION",
    )
    params = ([k[0] for k in charges], [k[1] for k in charges], list(charges.values()))
    rows = db.execute(LOCK_BUDGETS, params).fetchall()
    require(len(rows) == len(charges), "MISSING_BUDGET")
    for row in rows:
        require(
            row["cost"] >= 0
            and row["used"] + row["held"] + row["cost"] <= row["ceiling"],
            "BUDGET_EXHAUSTED " + row["owner"] + "." + row["meter"],
        )
    # Update the rows locked above by their tuple IDs.
    db.execute(
        """WITH held AS (
              UPDATE budgets b SET held=b.held+c.cost
              FROM unnest(%s::tid[],%s::numeric[]) c(id,cost)
              WHERE b.ctid=c.id
              RETURNING b.owner,b.meter,c.cost
            ), created AS (
              INSERT INTO meter_groups(operation,owner,meter,remaining)
                SELECT %s,owner,meter,cost FROM held
              RETURNING operation,owner,meter,remaining
            )
            INSERT INTO entries(operation,owner,meter,event,held_delta,used_delta)
            SELECT operation,owner,meter,'hold',remaining,0 FROM created""",
        ([r["id"] for r in rows], [r["cost"] for r in rows], operation),
    )


def recheck(db: DB, operation: str) -> None:
    rows = db.execute(
        """SELECT b.* FROM budgets b JOIN meter_groups g USING(tenant,owner,meter)
      WHERE g.tenant=current_user AND g.operation=%s ORDER BY owner,meter FOR UPDATE OF b""",
        (operation,),
    ).fetchall()
    require(
        rows and all(r["used"] + r["held"] <= r["ceiling"] for r in rows),
        "BUDGET_EXHAUSTED",
    )


def convert(
    db: DB, operation: str, event: str, usage: dict[str, Decimal], *, final: bool
) -> None:
    rows = db.execute(
        """SELECT * FROM meter_groups WHERE tenant=current_user AND operation=%s
       ORDER BY owner,meter FOR UPDATE""",
        (operation,),
    ).fetchall()
    require(rows and set(usage) <= {r["meter"] for r in rows}, "METER_GROUP")
    for row in rows:
        owner, meter = row["owner"], row["meter"]
        used = usage.get(meter, Decimal(0))
        require(used >= 0, "AMOUNT")
        if not final and not used:
            continue
        key = (operation, owner, meter, event)
        prior = db.execute(
            "SELECT used_delta FROM entries WHERE tenant=current_user AND (operation,owner,meter,event)=(%s,%s,%s,%s)",
            key,
        ).fetchone()
        if prior:
            require(prior["used_delta"] == used, "ID_REUSE")
            continue
        release = row["remaining"] if final else min(row["remaining"], used)
        db.execute(
            "INSERT INTO entries(operation,owner,meter,event,held_delta,used_delta) VALUES(%s,%s,%s,%s,%s,%s)",
            (*key, -release, used),
        )
        db.execute(
            "UPDATE meter_groups SET remaining=remaining-%s WHERE tenant=current_user AND operation=%s AND owner=%s AND meter=%s",
            (release, operation, owner, meter),
        )
        db.execute(
            "UPDATE budgets SET held=held-%s,used=used+%s WHERE tenant=current_user AND owner=%s AND meter=%s",
            (release, used, owner, meter),
        )


def claim(db: DB, operation: str, keys: list[str], start: int, end: int) -> None:
    require(start < end and keys, "CLAIM")
    lock(db, *["claim:" + k for k in keys])
    for k in sorted(set(keys)):
        match = db.execute(
            """SELECT 1 FROM claims WHERE tenant=current_user AND business_key=%s
            AND protection && int8range(%s,%s,'[)') LIMIT 1""",
            (k, start, end),
        ).fetchone()
        require(not match, "CLAIM_CONFLICT")
        db.execute(
            "INSERT INTO claims(operation,business_key,protection) VALUES(%s,%s,int8range(%s,NULL,'[)'))",
            (operation, k, start),
        )


def close_claim(db: DB, operation: str, end: int | None) -> None:
    db.execute(
        """UPDATE claims SET protection=CASE WHEN %s::bigint IS NULL THEN 'empty'::int8range
      ELSE int8range(lower(protection),%s,'[)') END WHERE tenant=current_user AND operation=%s""",
        (end, end, operation),
    )
