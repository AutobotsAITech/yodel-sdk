"""Durable storage both versions use: saved runs and one record per refund request.

`claim` is atomic. It fails if the key had a request inside the window. A request stays
`open` until somebody settles it.
"""

from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any


class Store:
    def __init__(self, hook: Callable[..., None]):
        self.runs: dict[str, Any] = {}
        self.requests: list[dict[str, Any]] = []
        self.hook = hook

    def save(self, job: str, state: Any) -> None:
        self.runs[job] = deepcopy(state)
        self.hook("saved", job, state)

    def load(self, job: str) -> Any:
        return deepcopy(self.runs.get(job))

    def recent(self, key: str, now: datetime, window: timedelta) -> bool:
        """Whether this key had a request inside the window."""
        found = any(
            r["key"] == key and r["status"] != "refused" and r["at"] + window > now
            for r in self.requests
        )
        self.hook("read")
        return found

    def record(self, key: str, line: str, operation: str, now: datetime) -> None:
        self.requests.append(
            dict(key=key, line=line, operation=operation, at=now, status="open")
        )

    def claim(
        self, key: str, line: str, operation: str, now: datetime, window: timedelta
    ) -> bool:
        """Record a request unless the key has a recent one, in one step."""
        hook, self.hook = self.hook, lambda *a: None
        try:
            if self.recent(key, now, window):
                return False
            self.record(key, line, operation, now)
            return True
        finally:
            self.hook = hook

    def settle(self, operation: str, status: str) -> None:
        """`paid`, `refused` or `handed over`. The last one still needs a person."""
        for r in self.requests:
            if r["operation"] == operation:
                r["status"] = status

    def others(self, line: str, operation: str) -> list[str]:
        """The status of every request for this line apart from this operation."""
        return [
            r["status"]
            for r in self.requests
            if r["line"] == line and r["operation"] != operation
        ]
