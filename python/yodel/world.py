"""Synthetic provider and immutable inputs for the offline playground."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from .registry import fixture
from .proof import credits
from . import Data, ROOT, compile, decode, directory, digest
from .snapshot import starting_usage

START = datetime.fromisoformat("2027-01-04T18:00:00.000Z")


def instant(seconds: int) -> str:
    return (
        (START + timedelta(seconds=seconds))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def usd(cents: int) -> str:
    if type(cents) is not int or cents < 0:
        raise ValueError("CENT_AMOUNT")
    return format(Decimal(cents).scaleb(-2).normalize(), "f")


def reference(kind: str, key: str, tenant: str) -> Data:
    return dict(type=kind, id=key, tenant=tenant, catalog="synthetic")


def registry() -> Data:
    return decode(fixture(ROOT / "playground", "cases.json"))


def observe(ex: Data, issuer: str, at: str, rows: list[Data]) -> Data:
    """One fact as the host saw it."""
    return dict(issuer=f"{ex['module']}.{issuer}", observed=at, rows=rows)


def snapshot(name: str, script: Data, ex: Data, tenant: str = "sandbox") -> Data:
    world = decode(fixture(directory(name), "world.json"))
    subject = reference("Intent", world["subject"], tenant)
    offers = world["offers"]
    if script.get("only"):
        offers = offers[:1]
    offers[0].update(script.get("edit", {}))
    candidates = []
    fields = ex["records"][ex["issuers"]["Catalog"]]
    for offer in offers:
        if any(v is None for v in offer.values()):
            continue
        if "total" in fields:
            offer["total"] = sum(offer[k] for k in ("price", "tax", "shipping"))
        for k, v in offer.items():
            if fields[k] == "USD":
                offer[k] = usd(v)
            elif fields[k] == "Int64":
                offer[k] = str(v)
            elif fields[k].startswith("EntityRef"):
                offer[k] = reference(fields[k][10:-1], v, tenant)
        candidates.append(dict(offer, intent=subject, version="1"))
    if script.get("reverse"):
        candidates.reverse()
    return dict(
        tenant=tenant,
        subject=subject,
        request=dict(subject=subject),
        epoch="1",
        principal="guest",
        instant=instant(0),
        cutoff=instant(0),
        deadline=instant(world["deadline"]),
        history=dict(complete=True, clear=True, verified=False),
        trusted=True,
        candidates=candidates,
        facts=dict(Current=observe(ex, "Catalog", instant(0), candidates)),
        usage=starting_usage(compile(name), ex),
        evidence=[digest(c) for c in candidates],
    )


class Provider:
    """Only this object owns provider truth and appends transport records."""

    def __init__(self, name: str, offers: list[Data]):
        self.name = name
        self.offers = {o["id"]: o.copy() for o in offers}
        self.log: list[Data] = []
        self.effects: dict[str, Data] = {}
        self.ledger: list[Data] = []
        self.capture = ""
        self.uncertain = False
        self.no_send = False
        self.label = ""
        self.return_id = ""
        self.commitments: dict[str, str] = {}

    def record(self, kind: str, operation: str, at: str, **data: Any) -> None:
        self.log.append(
            dict(
                kind=kind,
                operation=operation,
                actor=self.name,
                at=at,
                sequence=len(self.log) + 1,
                **data,
            )
        )

    def submit(self, p: Data, op: str, at: str) -> bool:
        if self.no_send:
            return False
        current = self.offers[p["id"]]
        self.record("call", op, at, version=p["version"], recipient=p["id"])
        if current != p or any(
            e["intent"] == p["intent"] for e in self.effects.values()
        ):
            self.record("refused", op, at, final=True)
            return False
        effect = dict(
            intent=p["intent"], operation=op, version=p["version"], id=p["id"]
        )
        if self.name == "dinner":
            effect.update(active=True, seats="4", slotTime=p["slotTime"], fee=p["fee"])
        elif self.name == "shopping":
            self.commitments[op] = current["total"]
            effect.update(
                accepted=True, commitment=self.commitments[op], quantity=p["quantity"]
            )
        else:
            self.label = "Label17"
            self.return_id = "R17"
            effect.update(line=p["line"], payment=p["payment"])
        self.effects[op] = effect
        self.record(
            "accepted",
            op,
            at,
            consequence=digest(effect),
            commitment=self.commitments.get(op),
        )
        return True

    def event(self, event: Data, op: str, at: str) -> None:
        if event not in self.ledger:
            self.ledger.append(event)
            self.record(event["id"], op, at, evidence=digest(event))

    def existing(self, p: Data, op: str) -> None:
        self.label = "Label17"
        self.return_id = "R17"
        self.effects[op] = dict(
            intent=p["intent"],
            operation=op,
            version=p["version"],
            id=p["id"],
            line=p["line"],
            payment=p["payment"],
        )

    def balance(self, op: str) -> Data:
        item = self.effects[op]
        return credits(
            self.ledger, item["payment"]["id"], item["line"]["id"], self.capture
        )

    def lookup(self, op: str, at: str, complete: bool) -> Data | None:
        self.record("lookup", op, at, complete=complete)
        if not complete or op not in self.effects:
            return None
        result = dict(self.effects[op], complete=True, unique=len(self.effects) == 1)
        if self.name == "returns":
            projection = self.balance(op)
            result.update(
                original=True,
                posted=projection["net"] > 0,
                complete=projection["complete"],
                net=usd(projection["net"]),
            )
        return result
