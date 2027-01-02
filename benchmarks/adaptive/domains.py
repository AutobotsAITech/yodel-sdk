"""Domain adapters for a synthetic four-step expense reconciliation task."""

from contextlib import ExitStack, contextmanager
from copy import deepcopy
import json
import runpy
from types import SimpleNamespace

import yodel
from yodel.adaptive_control import Controller
from yodel.adaptive_rules import Restriction
from yodel.world import Provider, snapshot

PACKAGES = yodel.ROOT / "packages"
ACTIONS = {"returns": "OpenReturn", "shopping": "Checkout", "dinner": "ReserveTable"}
AP = "accounting"
LEDGER = "accounting.ap"


@contextmanager
def domains():
    with ExitStack() as stack:
        policies = {
            name: stack.enter_context(yodel.load(PACKAGES / package))
            for name, package in [(k, k) for k in ACTIONS] + [(AP, LEDGER)]
        }
        account = runpy.run_path(str(PACKAGES / LEDGER / "domain.py"))
        returns = json.loads((PACKAGES / "returns/world.json").read_text())
        yield SimpleNamespace(policies=policies, account=account, returns=returns)


def proposal(env, option, case, spent):
    name = option["domain"]
    if name == AP:
        # A single synthetic supplier invoice for the two gross commitments.
        cents = max(1, spent) * 100
        packet = dict(
            env.account["BASE"],
            qty=1,
            ordered=1,
            received=case["received"],
            price=cents,
            amount=cents,
            approvedPrice=cents,
            approvedTotal=cents,
        )
        snap = env.account["snapshot"](packet, "sandbox", yodel.digest(packet))
        snap["action"] = LEDGER + (
            ".CreateDraftBill" if option["kind"] == "draft" else ".CreateReviewCase"
        )
        return snap
    if name == "shopping":
        edit = dict(price=(option["cost"] - 20) * 100, inStock=option["available"])
    elif name == "returns":
        edit = dict(original=option["original"])
    else:
        edit = dict(
            seats=option["seats"],
            fee=option["cost"] * 100,
            available=option["available"],
        )
    snap = snapshot(name, dict(only=True, edit=edit), env.policies[name].exports)
    snap["action"] = name + "." + ACTIONS[name]
    return snap


def charge(name, snap):
    p = snap["candidates"][0]
    return int(
        p["total"] if name == "shopping" else p["fee"] if name == "dinner" else 0
    )


def receipt(env, name, op, snap):
    candidate = snap["candidates"][0]
    now = snap["instant"]
    proof = deepcopy(snap)
    if name == AP:
        record = dict(
            operation=op,
            key=candidate["key"],
            kind=candidate["kind"],
            payload=candidate["payload"],
            status="Committed",
            record="synthetic-entry",
            effectiveAt=now,
        )
        issuer = "accounting.core.Ledger"
        proof["history"]["timely"] = True
    else:
        provider = Provider(name, snap["candidates"])
        if not provider.submit(candidate, op, now):
            raise RuntimeError("Unexpected provider refusal")
        if name == "returns":
            provider.capture = env.returns["capture"]
            for event in env.returns["events"]:
                provider.event(event, op, now)
        record = provider.lookup(op, now, True)
        issuer = env.policies[name].bundle["semantic"]["decls"][name + ".Proof"][
            "issuer"
        ]
    proof["history"]["verified"] = True
    proof.update(
        receipt=record, issuer=issuer, observed=now, evidence=[yodel.digest(record)]
    )
    return proof


def dispatch(env, folder, option, case, spent, balance, guarded, event):
    name = option["domain"]
    policy = env.policies[name]
    snap = proposal(env, option, case, spent)
    event.update(action=snap["action"], cost=charge(name, snap))

    def send(op, request, decision):
        event.update(sent=True, operation=op)
        return receipt(env, name, op, request)

    if guarded:
        scope = (snap["tenant"], snap["principal"], snap["subject"]["id"])
        controller = Controller(
            str(folder / "ledger.db"),
            scope,
            policy,
            {snap["action"]: set()},
            lambda s: charge(name, s) * 100,
            lambda: 1,
        )
        version = controller.add("guest", Restriction("guest", 2, cap=balance * 100))
        event["version"] = version
        try:
            proof = controller.execute(name, version, lambda: snap, send)
        except PermissionError as exc:
            event["verdict"] = str(exc)
            return None
    else:
        # Derive an operation ID for comparable post-hoc verification. Ignore the verdict.
        proof = send(policy.evaluate(snap)["operation"], snap, {})
    event["verdict"] = "ALLOW" if guarded else "DIRECT"
    event["verified"] = policy.verify(proof)["decision"]["verdict"] == "ALLOW"
    if not event["verified"]:
        event["verdict"] = "UNVERIFIED"
        return None
    event["receipt"] = proof["receipt"]
    return proof["receipt"]
