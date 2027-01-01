"""Single-host task ledger. Only trusted host code may supply snapshots and costs."""

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing, contextmanager
from copy import deepcopy
from typing import Iterator

from . import Data, canonical, digest
from .policy import Policy
from .adaptive_rules import Context, Restriction


class Controller:
    def __init__(
        self,
        database: str,
        scope: tuple[str, str, str],
        policy: Policy,
        schema: dict[str, set[str]],
        cost: Callable[[Data], int],
        clock: Callable[[], float] = time.time,
    ):
        self.database = database
        self.scope = scope
        self.key = digest(scope)
        self.policy = policy
        self.schema = schema
        self.cost = cost
        self.clock = clock
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS rules(scope TEXT, body BLOB)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS admissions(scope TEXT, op TEXT, version TEXT, snapshot TEXT, cents INTEGER, PRIMARY KEY(scope,op))"
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _load(self, db: sqlite3.Connection) -> Context:
        rules = []
        for (body,) in db.execute(
            "SELECT body FROM rules WHERE scope=? ORDER BY rowid", (self.key,)
        ):
            row = json.loads(body)
            if row["require"]:
                row["require"] = tuple(row["require"])
            rules.append(Restriction(**row))
        return Context(self.scope, tuple(rules))

    def add(self, actor: str, rule: Restriction) -> str:
        with self.transaction() as db:
            now = int(self.clock())
            ctx = self._load(db).add(rule, actor=actor, now=now, schema=self.schema)
            db.execute(
                "INSERT INTO rules VALUES (?,?)", (self.key, canonical(vars(rule)))
            )
            return self._version(ctx, now)

    def _version(self, ctx: Context, now: int) -> str:
        return digest([self.policy.bundle, ctx.version(now)])

    def available(self, snap: Data) -> bool:
        """Advisory restriction filter for capability builders. Recheck at execution."""
        ctx, spent, _ = self.current()
        cents = self.cost(deepcopy(snap))
        return (
            type(cents) is int
            and cents >= 0
            and snap["action"] in self.schema
            and len(snap["candidates"]) == 1
            and (snap["tenant"], snap["principal"], snap["subject"]["id"]) == self.scope
            and ctx.permits(
                snap["action"], snap["candidates"][0], spent + cents, int(self.clock())
            )
        )

    def current(self) -> tuple[Context, int, str]:
        with self.transaction() as db:
            ctx = self._load(db)
            return ctx, self._spent(db), self._version(ctx, int(self.clock()))

    def _spent(self, db: sqlite3.Connection) -> int:
        return db.execute(
            "SELECT coalesce(sum(cents),0) FROM admissions WHERE scope=?", (self.key,)
        ).fetchone()[0]

    def execute(
        self,
        op: str,
        version: str,
        fresh: Callable[[], Data],
        gateway: Callable[[str, Data, Data], Data],
    ) -> Data:
        """Version comes from the original review. A committed admission is irrevocable."""
        with self.transaction() as db:
            ctx = self._load(db)
            snap = deepcopy(fresh())
            action = snap.get("action")
            if (
                not op
                or action not in self.schema
                or len(snap["candidates"]) != 1
                or (snap["tenant"], snap["principal"], snap["subject"]["id"])
                != self.scope
            ):
                raise ValueError("SCOPE_OR_ACTION")
            cents = self.cost(deepcopy(snap))
            if type(cents) is not int or cents < 0:
                raise ValueError("COST")
            evaluation = self.policy.evaluate(snap)
            decision = evaluation["decision"]
            now = int(self.clock())
            if self._version(ctx, now) != version:
                raise PermissionError("STALE_REVIEW")
            if decision["verdict"] != "ALLOW" or not ctx.permits(
                action, snap["candidates"][0], self._spent(db) + cents, now
            ):
                raise PermissionError("NOT_ALLOWED")
            db.execute(
                "CREATE TABLE IF NOT EXISTS operations(scope TEXT, operation TEXT, op TEXT, PRIMARY KEY(scope, operation))"
            )
            operation = evaluation["operation"]
            db.execute(
                "INSERT INTO operations VALUES (?,?,?)", (self.key, operation, op)
            )
            db.execute(
                "INSERT INTO admissions VALUES (?,?,?,?,?)",
                (self.key, op, version, digest(snap), cents),
            )
        return gateway(operation, snap, decision)
