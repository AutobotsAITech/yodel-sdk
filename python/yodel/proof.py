"""Intent-wide findings. Coverage and business closure are independent of transport."""

from . import Data, digest


def conclude(
    ids: list[str],
    complete: bool,
    *,
    stopped: str | None = None,
    benefit: bool = False,
    negative: bool = False,
    ended: bool = False,
    alternatives: bool = False,
) -> Data:
    distinct = set(ids)
    if len(distinct) > 1:
        finding = "VIOLATION"
    elif not complete:
        finding = "OBSERVED" if distinct else "UNKNOWN"
    elif distinct:
        finding = "VERIFIED"
    else:
        finding = "ABSENT"
    final = ended and not alternatives and complete
    business = {"VERIFIED": "ACHIEVED", "VIOLATION": "VIOLATION"}.get(
        finding, "PENDING"
    )
    if final and finding == "ABSENT":
        business = "VALID_NEGATIVE" if negative else "PARTIAL" if benefit else "FAILED"
    return dict(
        finding=finding,
        action="DELIVERED" if distinct else finding,
        plan="COMPLETE"
        if finding == "VERIFIED"
        else "STOPPED"
        if final or stopped
        else "OPEN",
        business=business,
        liability=not complete or finding == "VIOLATION",
        closure=stopped or ("CLOSED" if business != "PENDING" else "OPEN"),
    )


def credits(events: list[Data], payment: str, line: str, capture: str) -> Data:
    """Fold authoritative ledger records independent of delivery order."""
    posted: dict[str, int] = {}
    reversed_ids: set[str] = set()
    conflict = False
    reason = "Pending"
    complete = False
    for e in events:
        if e["id"] not in {"Posted", "Reversed", "Coverage"}:
            continue
        complete = e.get("complete") is True
        if e["id"] == "Coverage":
            continue
        tx = e["transaction"]
        if not isinstance(tx, str) or not tx:
            raise ValueError("TRANSACTION")
        if e["id"] == "Reversed":
            reversed_ids.add(tx)
            reason = "Reversed"
            continue
        if (e.get("capture"), e.get("line"), e.get("destination")) != (
            capture,
            line,
            payment,
        ):
            reason = "WrongDestination"
            conflict = True
            continue
        amount = e["amount"]
        if type(amount) is not int or amount <= 0:
            raise ValueError("CREDIT")
        if posted.setdefault(tx, amount) != amount:
            conflict = True
            reason = "Conflict"
    net = sum(v for k, v in posted.items() if k not in reversed_ids)
    if not conflict:
        if not complete and posted:
            reason = "Incomplete"
        elif net:
            reason = (
                "Posted" if net == 8000 else "Partial" if net < 8000 else "Conflict"
            )
    return dict(
        net=net,
        complete=complete and not conflict,
        reason=reason,
        transactions=sorted(posted),
        reversals=sorted(reversed_ids),
        evidence=[digest(e) for e in events],
    )
