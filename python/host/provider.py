"""Isolated synthetic acceptance service. No network listeners or production adapters."""

import multiprocessing
from pathlib import Path
import secrets
import socket
import socketserver
from contextlib import contextmanager
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from yodel import Data, canonical, decode, digest
from .policy import authentic, envelope, require, Refused

MAX = 65536


@dataclass(frozen=True)
class Client:
    path: str
    key: bytes
    audience: str
    tenant: str

    def request(self, method: str, **args: Any) -> Data:
        message = envelope(
            self.key,
            dict(
                tenant=self.tenant,
                audience=self.audience,
                method=method,
                args=args,
                nonce=secrets.token_hex(16),
            ),
        )
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(5)
            conn.connect(self.path)
            conn.sendall(canonical(message) + b"\n")
            with conn.makefile("rb") as stream:
                # Only the isolated fixture observer reads multi-run histories.
                # Keep the smaller limit for every admission and lookup reply.
                limit = (
                    4194304
                    if self.audience == "fixture" and method == "history"
                    else MAX
                )
                line = stream.readline(limit)
                require(line.endswith(b"\n") or not line, "OVERSIZE_REPLY")
                if not line:
                    raise ConnectionError("LOST_REPLY")
        reply = decode(line)
        if "error" in reply:
            raise Refused(reply["error"])
        return reply


def condition(kind: str, item: Data) -> bool:
    if kind == "returns":
        return (
            item["eligible"] is True
            and item["original"] is True
            and item["refund"] == "80"
        )
    if kind == "shopping":
        return (
            item["approved"] is True
            and item["inStock"] is True
            and item["newItem"] is True
            and item["noiseCanceling"] is True
            and item["quantity"] == "1"
            and sum(Decimal(item[k]) for k in ("price", "tax", "shipping"))
            == Decimal(item["total"])
            <= 300
        )
    if kind == "dinner":
        return item["available"] is True and int(item["seats"]) >= 4
    if kind in {"market", "keyed", "indexed"}:
        return item["available"] is True and item["eligible"] is True
    if kind == "journal":
        return item["open"] is True and item["vacant"] is True
    return False


class World:
    def __init__(self, keys: dict[tuple[str, str], bytes], evidence: dict[str, bytes]):
        self.keys = keys
        self.evidence = evidence
        self.nonces: set[str] = set()
        self.catalog: dict[tuple[str, str], Data] = {}
        self.outcomes: dict[tuple[str, str], Data] = {}
        self.keyed: dict[tuple[str, str], tuple[str, int, str]] = {}
        self.effects: dict[tuple[str, str], list[Data]] = {}
        self.calls: list[Data] = []
        self.payments: dict[tuple[str, str], Data] = {}
        self.return_worlds: dict[tuple[str, str], Data] = {}
        self.faults: dict[tuple[str, str], str] = {}

    def execute(self, packet: Data) -> Data | None:
        raw = packet["body"]
        tenant, role = raw["tenant"], raw["audience"]
        key = self.keys.get((tenant, role))
        if not key:
            raise Refused("FORBIDDEN")
        command = authentic(key, packet)
        require(command["nonce"] not in self.nonces, "REPLAY")
        self.nonces.add(command["nonce"])
        method, args = command["method"], command["args"]
        if role == "fixture" and method == "history":
            return dict(
                calls=[c for c in self.calls if c["tenant"] == tenant],
                payments=[p for (t, _), p in self.payments.items() if t == tenant],
                effects=[
                    x
                    for (t, _), items in self.effects.items()
                    if t == tenant
                    for x in items
                ],
            )
        claim = args["claim"]
        subject = (tenant, claim)
        effects = self.effects.setdefault(subject, [])
        if role == "reader" and method == "index":
            records = [
                dict(
                    operation=e["operation"],
                    id=e["id"],
                    payload=self.outcomes.get((tenant, e["operation"]), {}).get(
                        "payloadDigest"
                    ),
                    condition=self.outcomes.get((tenant, e["operation"]), {}).get(
                        "condition"
                    ),
                )
                for e in effects
            ]
            complete = self.faults.get(subject, "clear") == "clear"
            return envelope(
                self.evidence[tenant],
                dict(
                    tenant=tenant,
                    claim=claim,
                    complete=complete,
                    records=records if complete else [],
                ),
            )
        if role == "reader" and method in {"ledger", "merchant"}:
            world = self.return_worlds[subject]
            require(len(effects) == 1, "RETURN")
            if method == "merchant":
                return envelope(
                    self.evidence[tenant],
                    dict(
                        tenant=tenant,
                        claim=claim,
                        issuer="Merchant",
                        existing=world["existing"],
                        merchantReturn="R17",
                        label="Label17"
                        if not world["delayed"] or args["now"] >= 900
                        else None,
                    ),
                )
            # Only records released by the sealed simulation clock are visible.
            events = []
            for e in world["events"]:
                if (
                    world["paid"] or e["day"] * 86400 <= args["now"]
                ) and e not in events:
                    events.append(e)
            return envelope(
                self.evidence[tenant],
                dict(tenant=tenant, claim=claim, issuer="PaymentLedger", events=events),
            )
        if role == "fixture":
            if method == "returnWorld":
                previous = self.return_worlds.setdefault(subject, args)
                require(previous == args, "WORLD_REUSE")
                if args["existing"] and not effects:
                    effects.append(
                        dict(
                            id="R17",
                            operation="existing",
                            commitment=None,
                            target=args["existing"]["id"],
                        )
                    )
            elif method == "seed":
                self.catalog.setdefault(subject, {})[args["target"]] = args["item"]
            elif method == "fault":
                require(
                    args["name"]
                    in {
                        "drop",
                        "miss",
                        "payment",
                        "incomplete",
                        "partial",
                        "stale",
                        "mismatch",
                        "conflict",
                        "clear",
                        "ack",
                        "undeliverable",
                        "failure",
                    },
                    "FAULT",
                )
                self.faults[subject] = args["name"]
            elif method == "conditionalOutside":
                if not effects:
                    effects.append(
                        dict(
                            id=secrets.token_hex(12),
                            operation="outside",
                            commitment=None,
                        )
                    )
            elif method == "outside":
                effects.append(
                    dict(id=secrets.token_hex(12), operation="outside", commitment=None)
                )
            elif method == "change":
                for candidate in self.catalog[subject].values():
                    candidate.update(args["changes"])
            else:
                raise Refused("METHOD")
            return {"ok": True}
        op = args["operation"]
        identity = (tenant, op)
        fault = self.faults.get(subject, "clear")
        if method == "read":
            require(role == "reader" and identity not in self.outcomes, "FORBIDDEN")
            self.outcomes[identity] = dict(
                claim=claim,
                receipt={"results": []},
                accepted=fault != "failure",
                condition=digest(self.catalog[subject]["search"]),
                at=args["now"],
            )
            if fault == "drop":
                self.faults[subject] = "miss"
                return None
        elif method == "submit":
            require(role == "gateway", "FORBIDDEN")
            require(
                set(args)
                == {
                    "claim",
                    "operation",
                    "kind",
                    "expected",
                    "deadline",
                    "now",
                    "proofOperation",
                    "target",
                    "providerKey",
                    "payload",
                },
                "WIRE",
            )
            if args["kind"] == "keyed":
                scope = (tenant, args["providerKey"])
                fingerprint = digest(
                    [claim, args["payload"], args["expected"], args["target"]]
                )
                prior = self.keyed.get(scope)
                if prior:
                    require(
                        prior[0] == fingerprint
                        and args["now"] < prior[1]
                        and prior[2] == op,
                        "KEY_MISMATCH",
                    )
                    return self.proof(tenant, op, claim, fault, effects)
                self.keyed[scope] = (fingerprint, args["now"] + 60, op)
            require(identity not in self.outcomes, "REPEATED_OPERATION")
            item = self.catalog.get(subject, {}).get(args["target"], {})
            kind = args["kind"]
            self.calls.append(
                dict(
                    tenant=tenant,
                    operation=op,
                    claim=claim,
                    condition=digest(item),
                    expected=args["expected"],
                    kind=kind,
                    at=args["now"],
                    fields=sorted(args["payload"]),
                    target=args["target"],
                    payloadDigest=digest(args["payload"]),
                    providerKeyDigest=digest(args["providerKey"]),
                )
            )
            accepted = (
                not effects
                and digest(item) == args["expected"]
                and args["now"] < args["deadline"]
                and condition(kind, item)
            )
            receipt: Data = {}
            if accepted:
                if kind == "returns":
                    receipt.update(
                        line=item["line"],
                        payment=item["payment"],
                        order=item["order"],
                        merchantReturn="R17",
                        label=None
                        if self.return_worlds.get(subject, {}).get("delayed")
                        else "Label17",
                        fee=item["fee"],
                    )
                if kind in {"dinner", "shopping"}:
                    receipt.update(
                        intent=item["intent"],
                        operation=args["proofOperation"],
                        version=item["version"],
                        id=item["id"],
                    )
                    if kind == "shopping":
                        self.payments[identity] = dict(
                            operation=op,
                            order=digest([tenant, op, kind]),
                            amount=item["total"],
                        )
                        receipt.update(
                            accepted=True,
                            quantity=item["quantity"],
                            commitment=item["total"],
                        )
                    else:
                        receipt.update(
                            active=True,
                            seats="4",
                            slotTime=item["slotTime"],
                            fee=item["fee"],
                        )
                effects.append(
                    dict(
                        id=digest([tenant, op, kind]),
                        operation=op,
                        commitment=receipt.get("commitment"),
                        target=args["target"],
                    )
                )
            self.outcomes[identity] = dict(
                claim=claim,
                receipt=receipt,
                payloadDigest=digest(args["payload"]),
                accepted=accepted,
                condition=digest(item),
                at=args["now"],
            )
            self.calls[-1]["accepted"] = accepted
            if fault == "drop":
                self.faults[subject] = "miss"
                return None
        else:
            require(method == "lookup" and role == "reader", "FORBIDDEN")
        return self.proof(tenant, op, claim, fault, effects)

    def proof(
        self, tenant: str, op: str, claim: str, fault: str, effects: list[Data]
    ) -> Data:
        identity = (tenant, op)
        outcome = self.outcomes.get(identity)
        if outcome and outcome["claim"] != claim:
            raise Refused("BINDING")
        complete = bool(outcome) and fault not in {
            "miss",
            "incomplete",
            "partial",
            "stale",
            "mismatch",
            "conflict",
            "payment",
            "ack",
        }
        receipt = (
            dict(outcome["receipt"]) if outcome and fault not in {"miss", "ack"} else {}
        )
        if fault == "mismatch":
            receipt["operation"] = "foreign"
        if fault == "conflict":
            receipt["conflict"] = True
        if fault == "stale":
            receipt["version"] = "0"
        if receipt and identity in self.payments:
            receipt["commitment"] = self.payments[identity]["amount"]
        if fault == "payment":
            receipt.pop("commitment", None)
        if receipt:
            receipt.update(complete=complete, unique=len(effects) == 1)
        body = dict(
            tenant=tenant,
            issuer="sandbox-provider",
            audience="inbox",
            operation=op,
            claim=claim,
            complete=complete,
            excluded=bool(outcome) and fault != "miss",
            accepted=outcome["accepted"] if outcome and fault != "miss" else None,
            receipt=receipt,
            ids=[e["id"] for e in effects]
            if outcome and fault not in {"miss", "ack"}
            else [],
            failed=fault == "undeliverable",
            payloadDigest=outcome.get("payloadDigest") if outcome else None,
            at=outcome["at"] if outcome else None,
            condition=outcome["condition"] if outcome else None,
        )
        return envelope(self.evidence[tenant], dict(body, event=digest(body)))


def serve(path: str, keys: dict, evidence: dict, ready: Any) -> None:
    world = World(keys, evidence)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.request.settimeout(5)
            try:
                reply = world.execute(decode(self.rfile.readline(MAX)))
            except (ValueError, KeyError, TypeError, ArithmeticError):
                reply = {"error": "FORBIDDEN"}
            if reply is not None:
                self.wfile.write(canonical(reply) + b"\n")

    with socketserver.UnixStreamServer(path, Handler) as server:
        ready.set()
        server.serve_forever()


@dataclass
class Endpoints:
    gateway: Client
    reader: Client
    fixture: Client
    evidence: bytes


@contextmanager
def provider(root: Path, tenants: list[str]) -> Iterator[dict[str, Endpoints]]:
    path = str(root / "provider.sock")
    keys = {
        (t, role): secrets.token_bytes(32)
        for t in tenants
        for role in ("gateway", "reader", "fixture")
    }
    evidence = {t: secrets.token_bytes(32) for t in tenants}
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    proc = context.Process(target=serve, args=(path, keys, evidence, ready))
    proc.start()
    try:
        require(ready.wait(10), "PROVIDER_START")
        yield {
            t: Endpoints(
                Client(path, keys[t, "gateway"], "gateway", t),
                Client(path, keys[t, "reader"], "reader", t),
                Client(path, keys[t, "fixture"], "fixture", t),
                evidence[t],
            )
            for t in tenants
        }
    finally:
        proc.terminate()
        proc.join(10)
        Path(path).unlink(missing_ok=True)
