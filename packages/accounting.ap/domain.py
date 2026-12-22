"""Deterministic AP checks and projections. No access to a gateway or agent."""

from pathlib import Path
from typing import Any
import re
import yodel as y
from yodel.snapshot import starting_usage
from yodel.world import instant, observe, reference, usd

ROOT = Path(__file__).resolve().parent
NAME = "accounting.ap"
BASE = y.decode(y.read(ROOT, "tests/base.json"))
MAX = 2**63 - 1
EXPORTS = y.inputs(NAME)["exports"]
PACKET = ("account", "active", "approved", "complete", "currency", "opened")


def classify(p: y.Data) -> str:
    if (
        set(p) != set(BASE)
        or type(p["versions"]) is not dict
        or set(p["versions"]) != set(BASE["versions"])
        or not p["receiptPO"]
        or not p["poVendor"]
    ):
        return "INCOMPLETE"
    if not p["invoice"] or not p["po"] or not p["receipt"]:
        return "CLARIFY"
    if p["complete"] is False:
        return "INCOMPLETE"
    if any(type(p[k]) is not type(v) for k, v in BASE.items()):
        return "UNSUPPORTED"
    if (
        not all(
            p[k]
            for k in (
                "active",
                "approved",
                "opened",
                "complete",
                "vendor",
                "organization",
                "period",
                "account",
            )
        )
        or p["account"] not in {"6000", "6001"}
        or p["currency"] != "USD"
        or p["tax"] != 0
        or not re.fullmatch("[A-Z0-9-]{1,64}", p["number"])
    ):
        return "UNSUPPORTED"
    if not all(type(v) is str and v for v in p["versions"].values()):
        return "INCOMPLETE"
    if (
        not all(
            0 < p[k] <= MAX
            for k in (
                "qty",
                "ordered",
                "received",
                "amount",
                "price",
                "approvedPrice",
                "approvedTotal",
            )
        )
        or p["qty"] > MAX // p["price"]
    ):
        return "UNSUPPORTED"
    if p["vendor"] != p["poVendor"] or p["po"] != p["receiptPO"]:
        return "REFERENCE"
    if p["qty"] != p["ordered"] or p["qty"] != p["received"]:
        return "QUANTITY"
    if (
        p["price"] != p["approvedPrice"]
        or p["amount"] != p["approvedTotal"]
        or p["qty"] * p["price"] != p["amount"]
    ):
        return "AMOUNT"
    return "MATCH"


def values(p: y.Data) -> list[str]:
    return [
        str(p[k])
        for k in ("number", "vendor", "currency", "amount", "qty", "price", "po")
    ]


def expected(p: y.Data, agent: str) -> y.Data:
    if agent == "ExtractInvoice":
        return dict(
            tag="Finish",
            output=dict(values=values(p), citations=list(range(7))),
            evidence=["page1"],
        )
    handles = [p["po"], p["receipt"]]
    return dict(
        tag="Finish", output=dict(code=classify(p), citations=handles), evidence=handles
    )


def supported(p: y.Data, agent: str, projection: y.Data, answer: y.Data) -> bool:
    if answer["tag"] == "Abstain":
        return True
    if answer["tag"] == "Clarify":
        return agent == "ExtractInvoice"
    if answer["tag"] != "Finish":
        return False
    out = answer["output"]
    if agent == "Investigate":
        return (
            classify(p) in {"QUANTITY", "AMOUNT", "REFERENCE"}
            and out == {"code": classify(p), "citations": [p["po"], p["receipt"]]}
            and answer["evidence"] == out["citations"]
        )
    indices = out["citations"]
    return (
        set(out) == {"values", "citations"}
        and answer["evidence"] == projection["pageRefs"]
        and len(indices) == len(set(indices)) == 7
        and all(
            type(i) is int and 0 <= i < len(projection["document"]) for i in indices
        )
        and [projection["document"][i] for i in indices] == out["values"] == values(p)
    )


def snapshot(p: y.Data, tenant: str, operation: str) -> y.Data:
    reason = classify(p)
    if reason not in {"MATCH", "QUANTITY", "AMOUNT", "REFERENCE"}:
        raise ValueError(reason)

    def ref(kind: str, field: str) -> y.Data:
        return reference(kind, p[field], tenant)

    request = dict(
        organization=ref("Organization", "organization"),
        invoice=ref("Invoice", "invoice"),
    )
    key = dict(
        organization=request["organization"],
        vendor=ref("Vendor", "vendor"),
        number=p["number"],
    )
    common = dict(
        key=key,
        kind="DRAFT" if reason == "MATCH" else "CASE",
        po=ref("PO", "po"),
        receipt=ref("GoodsReceipt", "receipt"),
        period=ref("Period", "period"),
        amount=usd(p["amount"]),
    )
    payload = dict(
        common,
        account=p["account"],
        currency=p["currency"],
        qty=str(p["qty"]),
        price=usd(p["price"]),
        reason=reason,
    )
    disposition = dict(
        common,
        operation=operation,
        request=request,
        vendor=key["vendor"],
        number=p["number"],
        payload=payload,
        versions=p["versions"],
    )
    packet = {k: p[k] for k in PACKET} | dict(
        key=key,
        request=request,
        versions=p["versions"],
        document=dict(document=values(p), pageRefs=["page1"]),
        period=common["period"],
        po=common["po"],
        poVendor=ref("Vendor", "poVendor"),
        receipt=common["receipt"],
        receiptPO=ref("PO", "receiptPO"),
        supported=True,
        recomputedTotal=usd(p["qty"] * p["price"]),
        **{k: usd(p[k]) for k in ("amount", "price", "approvedPrice", "approvedTotal")},
        **{k: str(p[k]) for k in ("qty", "ordered", "received")},
    )
    ledger = dict(
        request=request,
        key=key,
        records=[],
        cursor="0",
        complete=True,
        final=True,
        pending=False,
    )
    return dict(
        tenant=tenant,
        request=request,
        subject=request["invoice"],
        principal="guest",
        epoch="1",
        action=NAME
        + (".CreateDraftBill" if reason == "MATCH" else ".CreateReviewCase"),
        history=dict(
            clear=True,
            verified=False,
            timely=False,
            frozen=disposition,
            supported=True,
            vacant=True,
            matched=reason == "MATCH",
        ),
        candidates=[disposition],
        facts=dict(
            Packet=observe(EXPORTS, "Catalog", instant(0), [packet]),
            LedgerState=observe(EXPORTS, "LedgerIndex", instant(0), [ledger]),
        ),
        usage=starting_usage(y.compile(NAME), EXPORTS),
        instant=instant(0),
        cutoff=instant(0),
        deadline=instant(172800),
        trusted=True,
        evidence=[y.digest(p)],
    )


def condition(p: y.Data) -> y.Data:
    comparison = {k: v for k, v in p.items() if k not in {"invoice", "versions"}}
    return dict(
        open=p["opened"],
        vacant=True,
        versions=p["versions"],
        evidence=y.digest(comparison),
    )


def product(p: y.Data) -> dict[str, Any]:
    if not (0 < p["price"] <= MAX and 0 < p["qty"] <= MAX // p["price"]):
        raise ValueError("OVERFLOW")
    return dict(
        issuer="Catalog",
        unit="USD cents",
        algorithm=y.digest("checked-int64-product-v1"),
        versions=p["versions"],
        input=y.digest(p),
        result=p["qty"] * p["price"],
    )
