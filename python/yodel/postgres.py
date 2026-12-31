"""Durable Runner store. Use a separate non-owner PostgreSQL login per tenant."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import replace

from psycopg.types.json import Jsonb

from host import store
from . import Data
from .primitives import valid
from .runs import Conflict, Record


def _record(row: Data) -> Record:
    return Record(
        row["id"],
        row["module"],
        row["subject"],
        row["state"],
        row["version"],
        row["due"],
        row["unresolved"],
        row["operation"],
        tuple(row["claims"]),
        row["held"],
    )


class PostgresStore:
    """All deployments share claims. Only their original workers can advance runs.

    An empty deployment is for local use. A pinned worker must have an unexpired
    deployment row to admit new work. Recovery does not need that permission.
    """

    def __init__(
        self,
        url: str,
        tenant: str,
        *,
        deployment: str = "",
        spend_field: str | None = None,
    ):
        self._url = url
        self.tenant = tenant
        self.deployment = deployment
        self._spend_field = spend_field

    @contextmanager
    def _db(self) -> Iterator[store.DB]:
        with store.connect(self._url) as db, store.transaction(db):
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            check = store.one(
                db,
                """SELECT current_user AS login,
                row_security_active('yodel.runner_records') AND
                row_security_active('yodel.runner_admissions') AND
                row_security_active('yodel.runner_deployments') AS isolated""",
            )
            if check["login"] != self.tenant or not check["isolated"]:
                raise PermissionError("RUNNER_TENANT")
            yield db

    def add(self, record: Record) -> Record:
        with self._db() as db:
            db.execute(
                """INSERT INTO runner_records(id,module,subject,state,due,deployment)
                VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT (tenant,id) DO NOTHING""",
                (
                    record.id,
                    record.module,
                    record.subject,
                    Jsonb(record.state),
                    record.due,
                    self.deployment,
                ),
            )
            row = store.one(
                db, "SELECT * FROM runner_records WHERE id=%s", (record.id,)
            )
            if row["deployment"] != self.deployment:
                raise ValueError("RUN_DEPLOYMENT_CHANGED")
            return _record(row)

    def get(self, id: str) -> Record | None:
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM runner_records WHERE id=%s AND deployment=%s",
                (id, self.deployment),
            ).fetchone()
            return _record(row) if row else None

    def due(self, module: str, now: str) -> list[str]:
        with self._db() as db:
            rows = db.execute(
                """SELECT id FROM runner_records WHERE module=%s AND deployment=%s
                AND due<=%s AND (holder IS NULL OR leased_until<=clock_timestamp())
                ORDER BY due,id LIMIT 128""",
                (module, self.deployment, now),
            )
            return [r["id"] for r in rows]

    def lease(self, id: str, holder: str, seconds: float) -> bool:
        with self._db() as db:
            return (
                db.execute(
                    """UPDATE runner_records SET holder=%s,
                leased_until=clock_timestamp()+%s*interval '1 second'
                WHERE id=%s AND deployment=%s
                AND (holder IS NULL OR holder=%s OR leased_until<=clock_timestamp())""",
                    (holder, seconds, id, self.deployment, holder),
                ).rowcount
                == 1
            )

    def free(self, id: str, holder: str) -> None:
        with self._db() as db:
            db.execute(
                """UPDATE runner_records SET holder=NULL,leased_until=NULL
                WHERE id=%s AND deployment=%s AND holder=%s""",
                (id, self.deployment, holder),
            )

    def _save(self, db: store.DB, record: Record, holder: str | None) -> Record:
        r = record
        if (
            db.execute(
                """UPDATE runner_records SET state=%s, version=version+1,
            due=%s,unresolved=%s,operation=%s,claims=%s,held=%s
            WHERE id=%s AND module=%s AND subject=%s AND deployment=%s AND version=%s
            AND (%s::text IS NULL OR (holder=%s AND leased_until>clock_timestamp()))""",
                (
                    Jsonb(r.state),
                    r.due,
                    r.unresolved,
                    r.operation,
                    list(r.claims),
                    r.held,
                    r.id,
                    r.module,
                    r.subject,
                    self.deployment,
                    r.version,
                    holder,
                    holder,
                ),
            ).rowcount
            != 1
        ):
            raise Conflict(r.id)
        return replace(r, version=r.version + 1)

    def save(self, record: Record, holder: str | None = None) -> Record:
        with self._db() as db:
            return self._save(db, record, holder)

    @staticmethod
    def _taken(db: store.DB, record: Record, claims: Iterable[str], now: str) -> bool:
        return (
            db.execute(
                """SELECT 1 FROM runner_records WHERE id<>%s
            AND claims && %s::text[] AND (unresolved OR held>%s) LIMIT 1""",
                (record.id, list(claims), now),
            ).fetchone()
            is not None
        )

    def taken(self, record: Record, claims: Iterable[str], now: str) -> bool:
        with self._db() as db:
            return self._taken(db, record, claims, now)

    @staticmethod
    def _repeated(db: store.DB, record: Record, operation: str) -> bool:
        return (
            db.execute(
                """SELECT 1 FROM runner_records WHERE id<>%s AND operation=%s""",
                (record.id, operation),
            ).fetchone()
            is not None
        )

    def repeated(self, record: Record, operation: str) -> bool:
        with self._db() as db:
            return self._repeated(db, record, operation)

    @staticmethod
    def _clear(db: store.DB, record: Record) -> bool:
        return (
            db.execute(
                """SELECT 1 FROM runner_records WHERE id<>%s AND subject=%s
            AND unresolved LIMIT 1""",
                (record.id, record.subject),
            ).fetchone()
            is None
        )

    def clear(self, record: Record) -> bool:
        with self._db() as db:
            return self._clear(db, record)

    def _permission(self, db: store.DB, module: str) -> Data:
        row = db.execute(
            """SELECT write_limit, spend_limit_cents FROM runner_deployments
            WHERE module=%s AND pin=%s AND expires>clock_timestamp() FOR SHARE""",
            (module, self.deployment),
        ).fetchone()
        if not row:
            raise PermissionError("DEPLOYMENT_INACTIVE")
        return row

    def _cost(self, record: Record) -> int:
        if self._spend_field is None:
            return 0
        value = record.state["order"]["proposal"][self._spend_field]
        if not valid("USD", value) or value.startswith("-"):
            raise ValueError("INVALID_SPEND")
        dollars, _, fraction = value.partition(".")
        return int(dollars) * 100 + int(fraction.ljust(2, "0"))

    def check_active(self, module: str) -> None:
        with self._db() as db:
            self._permission(db, module)

    def _guard(self, db: store.DB, record: Record) -> None:
        """Additional transactional admission conditions for a composed workflow."""

    def commit(self, record: Record, holder: str, now: str, clear: bool) -> Record:
        # A queue suffix routes work to a compatible worker. The module's
        # allowance and its admission lock span every contract revision.
        module = record.module.partition(":")[0]
        with self._db() as db:
            # Lock first, then read under READ COMMITTED so the prior transaction's
            # claims and budget debit are visible. No lock crosses provider I/O.
            store.lock(
                db,
                "runner:subject:" + record.subject,
                "runner:operation:" + (record.operation or ""),
                *("runner:claim:" + c for c in record.claims),
                *(["runner:limit:" + module] if self.deployment else []),
            )
            if (
                self._taken(db, record, record.claims, now)
                or self._repeated(db, record, record.operation or "")
                or self._clear(db, record) != clear
            ):
                raise Conflict(record.id)
            if self.deployment:
                limit = self._permission(db, module)
                self._guard(db, record)
                used = store.one(
                    db,
                    """SELECT count(*) AS n,coalesce(sum(cents),0) AS spent
                      FROM runner_admissions WHERE module=%s""",
                    (module,),
                )
                cost = self._cost(record)
                if int(used["spent"]) + cost > limit["spend_limit_cents"]:
                    raise PermissionError("SPEND_LIMIT")
                if used["n"] >= limit["write_limit"]:
                    raise PermissionError("WRITE_LIMIT")
                db.execute(
                    """INSERT INTO runner_admissions(module,id,operation,deployment,cents)
                    VALUES(%s,%s,%s,%s,%s)""",
                    (module, record.id, record.operation, self.deployment, cost),
                )
            return self._save(db, record, holder)

    def operation(self, operation: str) -> Record:
        with self._db() as db:
            return _record(
                store.one(
                    db,
                    "SELECT * FROM runner_records WHERE operation=%s AND deployment=%s",
                    (operation, self.deployment),
                )
            )

    def metrics(self) -> Data:
        with self._db() as db:
            return store.one(
                db,
                """SELECT count(*) FILTER (WHERE unresolved) AS unresolved,
                count(*) FILTER (WHERE state->>'result'='HANDED_OVER') AS handed_over,
                count(*) FILTER (WHERE state->>'problem' IS NOT NULL) AS errors,
                extract(epoch from clock_timestamp() -
                  min(a.admitted) FILTER (WHERE unresolved))::bigint AS oldest_hold_seconds,
                coalesce(sum(a.cents) FILTER (WHERE unresolved),0)::bigint AS held_cents,
                coalesce(sum(a.cents),0)::bigint AS admitted_cents
                FROM runner_records LEFT JOIN runner_admissions a USING(tenant,id)""",
            )
