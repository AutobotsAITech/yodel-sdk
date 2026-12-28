"""Opt-in host controls for synthetic connectors.

Use one trusted SQLite file across workers. The host owns the clock, operation
IDs, authenticated directory lookups and provider receipt normalization.
No method sends a request or infers that a missing reply means failure.
"""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

from . import Data, canonical, decode, digest


def resolved(
    proposal: Data, *, key: str, field: str, directory: dict[str, str]
) -> Data:
    """Bind a destination from the host directory after authenticating the key."""
    if (
        not all(isinstance(x, str) and x.strip() for x in (key, field))
        or key not in directory
    ):
        raise ValueError("DESTINATION_UNKNOWN")
    value = directory[key]
    if (
        not isinstance(value, str)
        or not value.strip()
        or proposal.get(field, value) != value
    ):
        raise ValueError("DESTINATION_MISMATCH")
    return proposal | {field: value}


def positive(value: int) -> None:
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError("CONTROL_INTEGER")


class Ledger:
    """A single authoritative reservation log and durable proof collector.

    Times are integer UTC milliseconds. Money is in integer cents. Each
    operation has a fixed terms digest and an immutable set of issuers.
    """

    def __init__(self, path: Path):
        self.path = path
        with self.transaction() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, scope TEXT, cents INTEGER, created INTEGER,
                    settled INTEGER, terms TEXT, deadline INTEGER, expected BLOB,
                    conflict INTEGER DEFAULT 0)"""
            )
            db.execute(
                """CREATE INDEX IF NOT EXISTS usage
                   ON operations(scope, settled)"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS answers (
                    id TEXT PRIMARY KEY, operation TEXT)"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS consumed ON answers(operation, id)")
            db.execute(
                """CREATE TABLE IF NOT EXISTS proofs (
                    operation TEXT, issuer TEXT, receipt TEXT, recorded INTEGER,
                    PRIMARY KEY(operation, issuer))"""
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def reserve(
        self,
        *,
        operation: str,
        tenant: str,
        principal: str,
        vendor: str,
        cents: int,
        limit: int,
        window: int,
        now: int,
        deadline: int,
        terms: str,
        issuers: tuple[str, ...],
        answers: tuple[str, ...] = (),
    ) -> bool:
        """After fresh authorization, commit once. Only True admits a new send."""
        for n in (cents, limit, window, now, deadline):
            positive(n)
        if not isinstance(issuers, tuple) or not isinstance(answers, tuple):
            raise ValueError("CONTROL_IDS")
        names = (tenant, principal, vendor, operation, terms, *issuers, *answers)
        if not all(isinstance(n, str) and n.strip() for n in names):
            raise ValueError("CONTROL_ID")
        if not issuers or len(set(issuers)) != len(issuers):
            raise ValueError("PROOF_ISSUERS")
        scope = digest([tenant, principal, vendor, "USD", "spend"])
        expected = canonical(sorted(issuers))
        with self.transaction() as db:
            prior = db.execute(
                "SELECT scope,cents,terms,deadline,expected FROM operations WHERE id=?",
                (operation,),
            ).fetchone()
            if prior:
                consumed = [
                    row[0]
                    for row in db.execute(
                        "SELECT id FROM answers WHERE operation=? ORDER BY id",
                        (operation,),
                    )
                ]
                if tuple(prior) != (
                    scope,
                    cents,
                    terms,
                    deadline,
                    expected,
                ) or consumed != sorted(answers):
                    raise ValueError("OPERATION_REUSED")
                return False
            if now >= deadline:
                raise ValueError("DEADLINE")
            # Pending amounts never age out. Settlement substitutes one final charge.
            used = sum(
                row[0]
                for row in db.execute(
                    """SELECT cents FROM operations
                       WHERE scope=? AND (conflict=1 OR settled IS NULL OR settled>?)""",
                    (scope, now - window),
                )
            )
            if used + cents > limit:
                raise ValueError("BUDGET_EXHAUSTED")
            try:
                db.executemany(
                    "INSERT INTO answers VALUES (?,?)",
                    [(answer, operation) for answer in answers],
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("ANSWER_REUSED") from exc
            db.execute(
                """INSERT INTO operations
                   (id,scope,cents,created,terms,deadline,expected)
                   VALUES (?,?,?,?,?,?,?)""",
                (operation, scope, cents, now, terms, deadline, expected),
            )
            return True

    @staticmethod
    def _get(db: sqlite3.Connection, operation: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM operations WHERE id=?", (operation,)).fetchone()
        if row is None:
            raise ValueError("OPERATION_UNKNOWN")
        return row

    def observe(
        self,
        operation: str,
        *,
        issuer: str,
        receipt: Data,
        observed: int,
        now: int,
        trusted: bool,
    ) -> None:
        """Record a normalized attestation from an authenticated issuer.

        The adapter must independently verify its own provider-specific predicate,
        including the subject, amount and destination, before attesting the terms.
        """
        positive(observed)
        positive(now)
        if trusted is not True or not 0 <= now - observed < 300_000:
            raise ValueError("PROOF_UNUSABLE")
        with self.transaction() as db:
            row = self._get(db, operation)
            if issuer not in decode(row["expected"]) or observed < row["created"]:
                raise ValueError("PROOF_ISSUER_OR_TIME")
            receipt_id = receipt.get("id")
            if (
                receipt.get("operation") != operation
                or not isinstance(receipt_id, str)
                or not receipt_id.strip()
            ):
                raise ValueError("PROOF_OPERATION")
            old = db.execute(
                "SELECT receipt FROM proofs WHERE operation=? AND issuer=?",
                (operation, issuer),
            ).fetchone()
            proof = digest(receipt)
            if (
                receipt.get("terms") != row["terms"]
                or receipt.get("confirmed") is not True
                or (old and old[0] != proof)
            ):
                db.execute("UPDATE operations SET conflict=1 WHERE id=?", (operation,))
                return
            db.execute(
                "INSERT OR IGNORE INTO proofs VALUES (?,?,?,?)",
                (operation, issuer, proof, now),
            )
            # Workers may sample the clock in a different order from acquiring
            # the write lock. Do not backdate completion to the last writer.
            count, latest = db.execute(
                "SELECT COUNT(*), MAX(recorded) FROM proofs WHERE operation=?",
                (operation,),
            ).fetchone()
            if count == len(decode(row["expected"])) and not row["conflict"]:
                db.execute(
                    "UPDATE operations SET settled=? WHERE id=? AND settled IS NULL",
                    (latest, operation),
                )

    def status(self, operation: str, *, now: int) -> Data:
        """Check a pending duty on a host timer, including after a restart."""
        positive(now)
        with self.transaction() as db:
            row = self._get(db, operation)
            known = {
                entry[0]
                for entry in db.execute(
                    "SELECT issuer FROM proofs WHERE operation=?", (operation,)
                )
            }
            missing = sorted(set(decode(row["expected"])) - known)
            late = (row["settled"] or now) >= row["deadline"]
            if row["conflict"]:
                state = "INVESTIGATE"
            elif row["settled"]:
                state = "SETTLED"
            else:
                state = "DEFICIENCY" if late else "PENDING"
            return dict(state=state, missing=missing, overdue=late)
