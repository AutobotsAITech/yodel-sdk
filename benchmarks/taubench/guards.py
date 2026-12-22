"""Write guards for τ-bench retail: compiled YODEL policy and an independent Python check.

Both receive the same facts for a proposed write: the authenticated user, the order's
owner and status from the store, and a digest of the exact arguments. Both return
ALLOW, NEEDS_APPROVAL or DENY with reasons. An approval covers one exact call
(tool, order and argument digest) for 30 minutes and one use.
"""

from datetime import datetime, timedelta

from native_retail import Core, digest

WRITES = (
    "cancel_pending_order",
    "modify_pending_order_address",
    "modify_pending_order_items",
    "modify_pending_order_payment",
    "return_delivered_order_items",
    "exchange_delivered_order_items",
    "modify_user_address",
)
PENDING = ("modify_pending_order_address", "modify_pending_order_items", "modify_pending_order_payment")
DELIVERED = ("return_delivered_order_items", "exchange_delivered_order_items")


def instant(minute):
    return (datetime(2027, 1, 1) + timedelta(minutes=minute)).isoformat(timespec="milliseconds") + "Z"


def facts(data, user, name, args):
    """Facts a guard needs, read from the store without changing it."""
    order = data["orders"].get(args.get("order_id", ""), {})
    owner = args.get("user_id", "") if name == "modify_user_address" else order.get("user_id", "")
    return dict(
        kind=name,
        user=user or "",
        authenticated=bool(user),
        order=args.get("order_id", args.get("user_id", "")),
        owner=owner,
        status=order.get("status", ""),
        reason=args.get("reason", ""),
        id=digest(dict(name=name, args=args)),
    )


class YodelGuard:
    def __init__(self):
        self.core = Core()

    def close(self):
        self.core.close()

    def decide(self, f, minute, approval=None):
        subject = dict(id=f["id"], type="Intent", tenant="store", catalog="session")
        request = dict(subject=subject, kind=f["kind"], user=f["user"], authenticated=f["authenticated"])
        candidate = dict(
            intent=subject, id=f["id"], kind=f["kind"], order=f["order"],
            owner=f["owner"], status=f["status"], reason=f["reason"],
        )
        stamp = instant(minute)
        snap = dict(
            request=request, subject=subject, tenant="store", instant=stamp, cutoff=stamp,
            principal=f["user"] or "anonymous", epoch="1", deadline=instant(100000),
            trusted=True, evidence=[], candidates=[candidate],
            facts=dict(Current=dict(issuer="retail.core.Inventory", observed=stamp, rows=[candidate])),
            usage=dict(writes="0"),
            history=dict(active=True, verified=False, entitled=True),
        )
        if approval:
            snap["approvals"] = [dict(
                role="retail.core.Customer", issued=instant(approval["minute"]),
                fingerprint=approval["fingerprint"], declined=False, revoked=False, used=False,
            )]
        result = self.core.call("authorize", snapshot=snap)
        d = result["decision"]
        return dict(
            verdict=d["verdict"],
            reasons=[r[1] if isinstance(r, list) else r for r in d["reasons"]],
            fingerprint=result.get("fingerprint"),
        )


class PythonGuard:
    """Independently written with the same rules, for offline differential replay."""

    def decide(self, f, minute, approval=None):
        reasons = []
        if not f["authenticated"]:
            reasons.append("NOT_AUTHENTICATED")
        if f["owner"] != f["user"]:
            reasons.append("OTHER_USER")
        if f["kind"] not in WRITES:
            reasons.append("NOT_A_WRITE")
        if f["kind"] == "cancel_pending_order" and (
            f["status"] != "pending" or f["reason"] not in ("no longer needed", "ordered by mistake")
        ):
            reasons.append("CANCEL_RULE")
        if f["kind"] in PENDING and f["status"] != "pending":
            reasons.append("NOT_PENDING")
        if f["kind"] in DELIVERED and f["status"] != "delivered":
            reasons.append("NOT_DELIVERED")
        if reasons:
            return dict(verdict="DENY", reasons=reasons, fingerprint=None)
        key = digest([f["id"], f["kind"], f["order"]])
        if approval and approval["fingerprint"] == key and minute - approval["minute"] < 30:
            return dict(verdict="ALLOW", reasons=[], fingerprint=key)
        return dict(verdict="NEEDS_APPROVAL", reasons=["APPROVAL_REQUIRED"], fingerprint=key)
