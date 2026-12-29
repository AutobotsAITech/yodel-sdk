"""Compare-and-swap plan progress. No transaction spans an external request."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from psycopg.types.json import Jsonb
from host import store
from . import Data
from .postgres import PostgresStore
from .runs import Record


class AssistantStore(PostgresStore):
    validate: Callable[[Data, Record], None]
    recovery_only: bool = False

    @contextmanager
    def _db(self) -> Iterator[store.DB]:
        with super()._db() as db:
            isolated = store.one(
                db,
                """SELECT row_security_active('yodel.assistant_plans')
                AND row_security_active('yodel.assistant_calls')
                AND row_security_active('yodel.assistant_events') AS isolated""",
            )
            if not isolated["isolated"]:
                raise PermissionError("ASSISTANT_TENANT")
            yield db

    def due(self, module: str, now: str) -> list[str]:
        if not self.recovery_only:
            return super().due(module, now)
        with self._db() as db:
            rows = db.execute(
                """SELECT id FROM runner_records WHERE module=%s AND deployment=%s
              AND unresolved AND due<=%s AND (holder IS NULL OR leased_until<=clock_timestamp())
              ORDER BY due,id LIMIT 128""",
                (module, self.deployment, now),
            )
            return [r["id"] for r in rows]

    def create(self, id: str, state: Data) -> Data:
        with self._db() as db:
            db.execute(
                """INSERT INTO assistant_plans(id,deployment,state) VALUES (%s,%s,%s)
            ON CONFLICT (tenant,id) DO NOTHING""",
                (id, self.deployment, Jsonb(state)),
            )
        return self.load(id)

    def load(self, id: str) -> Data:
        with self._db() as db:
            return store.one(
                db,
                "SELECT id,version,state FROM assistant_plans WHERE id=%s AND deployment=%s",
                (id, self.deployment),
            )

    def update(self, row: Data) -> bool:
        with self._db() as db:
            return (
                db.execute(
                    """UPDATE assistant_plans SET state=%s,version=version+1,updated=clock_timestamp()
                WHERE id=%s AND version=%s AND deployment=%s""",
                    (Jsonb(row["state"]), row["id"], row["version"], self.deployment),
                ).rowcount
                == 1
            )

    def queue(self) -> list[Data]:
        with self._db() as db:
            return list(
                db.execute(
                    """SELECT id,version,state FROM assistant_plans
                WHERE deployment=%s AND state->>'status'='OPEN' ORDER BY updated,id LIMIT 128""",
                    (self.deployment,),
                )
            )

    def commit(self, record: Record, holder: str, now: str, clear: bool) -> Record:
        # Directory and policy checks outside the lock. A concurrent revocation
        # changes the version and loses the race only after admission commits.
        row = self.load(record.state["context"]["assistantPlan"])
        self.validate(row["state"], record)
        record.state["context"]["reviewVersion"] = row["version"]
        return super().commit(record, holder, now, clear)

    def _guard(self, db: store.DB, record: Record) -> None:
        ctx = record.state["context"]
        if not db.execute(
            """SELECT 1 FROM assistant_plans WHERE id=%s AND deployment=%s
            AND version=%s AND state->>'status'='OPEN' FOR SHARE""",
            (ctx["assistantPlan"], self.deployment, ctx["reviewVersion"]),
        ).fetchone():
            raise PermissionError("PLAN_CHANGED")

    def metrics(self) -> Data:
        result = super().metrics()
        with self._db() as db:
            return result | store.one(
                db,
                """SELECT count(*) FILTER(WHERE outcome IS NULL) AS uncertain_calls,
                coalesce(sum(micros),0)::bigint AS reserved_or_spent_micros,
                count(*) FILTER(WHERE outcome->>'outcome'='INVALID') AS invalid_calls,
                (SELECT count(*) FROM assistant_plans WHERE state->>'status'='DONE') AS completed_plans,
                (SELECT count(*) FROM assistant_plans WHERE state->>'status'='PARTLY') AS partial_plans
                FROM assistant_calls""",
            )

    def touch(self, id: str) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE assistant_plans SET updated=clock_timestamp() WHERE id=%s AND deployment=%s",
                (id, self.deployment),
            )
