"""Where a `Runner` keeps its runs, and the one place that decides who may send.

A store never judges a request. It keeps four promises, and `Runner` relies on them:

* `save` and `commit` fail with `Conflict` if anybody else changed the run first
* `commit` checks and takes the claims in the same step that marks the run as sent
* a claim of a run whose outcome is unknown stays held, however old it is
* only one worker at a time holds a run's lease
"""

import json
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Protocol

from . import Data


class Conflict(Exception):
    """Somebody else changed this first. Read it again before deciding anything."""


@dataclass(frozen=True)
class Record:
    """One run as it is stored. `state` is plain JSON that belongs to the runner."""

    id: str
    # The module of the policy, and a digest of whom and what the run is about.
    module: str
    subject: str
    state: Data
    version: int = 0
    # When a worker should look at it next, or None if only a person can move it.
    due: str | None = None
    # A request may have gone out and nobody knows yet what came of it.
    unresolved: bool = False
    # What was sent, and the claims it holds: until `held` once it is resolved.
    operation: str | None = None
    claims: tuple[str, ...] = field(default=())
    held: str | None = None


class Store(Protocol):
    def add(self, record: Record) -> Record:
        """Keep a new run, or return the one that already has its ID."""
        ...

    def get(self, id: str) -> Record | None: ...

    def due(self, module: str, now: str) -> list[str]:
        """The runs to look at now, those that have waited longest first."""
        ...

    def lease(self, id: str, holder: str, seconds: float) -> bool:
        """Let one worker have the run for a while. It lapses if the worker dies."""
        ...

    def free(self, id: str, holder: str) -> None: ...

    def save(self, record: Record, holder: str | None = None) -> Record:
        """Replace the version that was read. A worker also has to hold the lease."""
        ...

    def commit(self, record: Record, holder: str, now: str, clear: bool) -> Record:
        """Save a run that is about to send, together with its claims.

        Fails if a claim is taken, if the operation was sent before, or if `clear`
        no longer says whether the subject has an unresolved request.
        """
        ...

    def taken(self, record: Record, claims: Iterable[str], now: str) -> bool:
        """Whether another run holds one of these claims."""
        ...

    def repeated(self, record: Record, operation: str) -> bool:
        """Whether another run sent this operation and it may have had an effect."""
        ...

    def clear(self, record: Record) -> bool:
        """Whether no other run about the same subject is unresolved."""
        ...


class MemoryStore:
    """For tests and examples. Threads may share it, and a process loses it.

    `dump` returns everything as JSON, and `MemoryStore(data)` starts from that.
    """

    def __init__(self, data: Data | None = None):
        self.lock = threading.RLock()
        self.records: dict[str, str] = dict(data or {})
        self.leases: dict[str, tuple[str, float]] = {}

    def dump(self) -> Data:
        with self.lock:
            return dict(self.records)

    # Runs are kept as text, so nobody can change one without saving it.

    def write(self, record: Record) -> Record:
        self.records[record.id] = json.dumps(record.__dict__)
        return self.read(record.id)

    def read(self, id: str) -> Record:
        found = json.loads(self.records[id])
        return Record(**found | dict(claims=tuple(found["claims"])))

    def others(self, record: Record) -> list[Record]:
        return [self.read(id) for id in self.records if id != record.id]

    def add(self, record: Record) -> Record:
        with self.lock:
            if record.id in self.records:
                return self.read(record.id)
            return self.write(record)

    def get(self, id: str) -> Record | None:
        with self.lock:
            return self.read(id) if id in self.records else None

    def due(self, module: str, now: str) -> list[str]:
        with self.lock:
            found = [self.read(id) for id in self.records]
        ready = [r for r in found if r.module == module and r.due and r.due <= now]
        return [r.id for r in sorted(ready, key=lambda r: r.due or "")]

    def lease(self, id: str, holder: str, seconds: float) -> bool:
        with self.lock:
            other, until = self.leases.get(id, ("", 0.0))
            if other != holder and until > time.monotonic():
                return False
            self.leases[id] = (holder, time.monotonic() + seconds)
            return True

    def free(self, id: str, holder: str) -> None:
        with self.lock:
            if self.leases.get(id, ("", 0.0))[0] == holder:
                del self.leases[id]

    def save(self, record: Record, holder: str | None = None) -> Record:
        with self.lock:
            if self.read(record.id).version != record.version:
                raise Conflict(record.id)
            if holder and self.leases.get(record.id, ("", 0.0))[0] != holder:
                raise Conflict(record.id)
            return self.write(replace(record, version=record.version + 1))

    def commit(self, record: Record, holder: str, now: str, clear: bool) -> Record:
        with self.lock:
            if (
                self.taken(record, record.claims, now)
                or self.repeated(record, record.operation or "")
                or self.clear(record) != clear
            ):
                raise Conflict(record.id)
            return self.save(record, holder)

    def taken(self, record: Record, claims: Iterable[str], now: str) -> bool:
        wanted = set(claims)
        with self.lock:
            return any(
                wanted & set(r.claims) and (r.unresolved or (r.held or "") > now)
                for r in self.others(record)
            )

    def repeated(self, record: Record, operation: str) -> bool:
        with self.lock:
            return any(r.operation == operation for r in self.others(record))

    def clear(self, record: Record) -> bool:
        with self.lock:
            return not any(
                r.unresolved and r.subject == record.subject
                for r in self.others(record)
            )
