"""Production connector contract and destructive qualification for test accounts."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Protocol
import re
from . import Data, digest
from .hosted import Endpoint, IdempotencyConflict, _Client, _require


class Transport(Protocol):
    """Trusted adapter. Enforce the scope on every call and never retry a write."""

    endpoint: Endpoint

    def request(
        self,
        path: str,
        *,
        body: Data | None = None,
        headers: dict[str, str] | None = None,
    ) -> Data: ...


@dataclass
class _Scoped:
    endpoint: Endpoint
    client: Transport

    def request(
        self,
        path: str,
        *,
        body: Data | None = None,
        headers: dict[str, str] | None = None,
    ) -> Data:
        row = self.client.request(path, body=body, headers=headers)
        _require(
            isinstance(row, dict)
            and all(
                row.get(k) == getattr(self.endpoint, k)
                for k in ("tenant", "account", "revision")
            ),
            "PROVIDER_SCOPE",
        )
        return row


@dataclass(frozen=True)
class Connector:
    endpoint: Endpoint
    token: Callable[[], str] = field(repr=False)
    factory: Callable[[Endpoint, Callable[[], str]], Transport] = _Client

    def open(self) -> Transport:
        client = self.factory(self.endpoint, self.token)
        _require(client.endpoint == self.endpoint, "CONNECTOR_SCOPE")
        return _Scoped(self.endpoint, client)

    def descriptor(self) -> Data:
        return dict(
            endpoint=asdict(self.endpoint),
            adapter=self.factory.__module__ + "." + self.factory.__qualname__,
        )


def qualify_test_account(
    connector: Connector,
    *,
    operation: str,
    payload: Data,
    changed: Data,
    headers: dict[str, str],
    stale_headers: dict[str, str],
    effects: Callable[[str], list[str]],
    issuer: str,
) -> Data:
    """Issues real writes. Supply a fresh test key and an independent effects reader.

    Run against the same build in an isolated account. A review service must
    separately attest equivalence to the deployment and the durability window.
    """
    ep = connector.endpoint
    _require(
        ep.writes
        and bool(re.fullmatch("[a-zA-Z0-9_-]{1,128}", operation))
        and payload != changed
        and not effects(operation)
        and stale_headers != headers
        and all(
            set(h) in ({"If-Match", "X-Deadline"}, {"X-Yodel-Versions", "X-Deadline"})
            for h in (headers, stale_headers)
        )
        and stale_headers["X-Deadline"] == headers["X-Deadline"],
        "TEST_SETUP",
    )
    stale = digest([operation, "stale"])
    _require(not effects(stale), "TEST_SETUP")
    client = connector.open()

    def send(
        key: str, data: Data, guard: dict[str, str], *, conflict: bool = False
    ) -> None:
        try:
            client.request(
                "operations",
                body=data,
                headers={**guard, "X-Action": ep.action, "Idempotency-Key": key},
            )
        except IdempotencyConflict:
            return
        except (TimeoutError, ConnectionError):
            pass  # A lost reply needs an independent lookup.
        # Looking up the original effect cannot establish whether a provider
        # also accepted a different payload under the same key.
        _require(not conflict, "QUALIFICATION_KEY_REUSE")

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(send, operation, payload, headers) for _ in range(2)]
        for job in jobs:
            job.result()
    send(operation, changed, headers, conflict=True)
    proof = client.request("operations/" + operation)
    actual = effects(operation)
    _require(
        len(actual) == 1
        and bool(actual[0])
        and proof.get("effects") == actual
        and proof.get("operation") == operation
        and proof.get("action") == ep.action
        and proof.get("status") == "completed"
        and proof.get("final") is True
        and proof.get("complete") is True
        and proof.get("next") is None
        and proof.get("excluded", False) is False
        and proof.get("issuer") == issuer
        and proof.get("payloadDigest") == digest(payload)
        and proof.get("receipt", {}).get("operation") == operation,
        "QUALIFICATION_EFFECT",
    )
    send(stale, payload, stale_headers)
    rejected = client.request("operations/" + stale)
    _require(
        rejected.get("status") == "refused"
        and rejected.get("operation") == stale
        and rejected.get("action") == ep.action
        and rejected.get("issuer") == issuer
        and rejected.get("payloadDigest") == digest(payload)
        and rejected.get("complete") is True
        and rejected.get("next") is None
        and rejected.get("excluded") is True
        and rejected.get("final") is True
        and rejected.get("effects") == []
        and rejected.get("receipt") is None,
        "QUALIFICATION_GUARD",
    )
    send(stale, payload, headers)
    _require(
        not effects(stale) and effects(operation) == actual, "QUALIFICATION_EXCLUSION"
    )
    return dict(
        connector=connector.descriptor(),
        proof=digest(proof),
        exclusion=digest(rejected),
        effect=digest(actual),
    )
