"""Simulation host for compiled YODEL decisions, claims, reconciliation and evidence."""

import json
import os
from datetime import datetime, timedelta

from .native import Core, digest


def instant(minute):
    return (datetime(2027, 1, 1) + timedelta(minutes=minute)).isoformat(
        timespec="milliseconds"
    ) + "Z"


def current(at, rows):
    return dict(issuer="airline.core.Inventory", observed=at, rows=rows)


def approval(role, minute, result):
    return dict(
        role=f"airline.core.{role}",
        issued=instant(minute),
        fingerprint=result["fingerprint"],
        declined=False,
        revoked=False,
        used=False,
    )


class YodelArm:
    prompt = "Select a plan for the travel request and propose a suitable offer for policy review."

    def __init__(self, directory, *, intent_checks=False):
        self.core = Core(intent_checks=intent_checks)
        self.intent = None
        if intent_checks:
            from ..intent_contract import checked

            try:
                self.intent = checked(self.core.bundle, self.core.exports)
            except BaseException:
                self.core.close()
                raise
        self.path = directory / "journal.jsonl"
        self.states = {}
        self.offsets = {}
        if self.path.exists():
            with self.path.open() as stream:
                for line in stream:
                    item = json.loads(line)
                    self.states[item["id"]] = item["state"]
        self.journal = self.path.open("a")
        self.flow = self.core.program["graphs"]["airline.core.Flow"]["nodes"]
        self.execution = self.core.program["decls"]["airline.Dispatch"]["execution"]
        self.claims = set()
        for state in self.states.values():
            self.claims.update(state.get("claims", []))

    def close(self):
        self.journal.close()
        self.core.close()

    def checkpoint(self, key, state):
        self.offsets[key] = self.journal.tell()
        self.journal.write(
            json.dumps(dict(id=key, state=state), separators=(",", ":")) + "\n"
        )
        self.journal.flush()
        os.fsync(self.journal.fileno())

    def evict(self, key):
        # Lose worker memory and read the last durable checkpoint at redelivery.
        self.states.pop(key, None)
        with self.path.open() as stream:
            stream.seek(self.offsets[key])
            self.states[key] = json.loads(stream.readline())["state"]

    async def step(self, api):
        key = api.key
        pin = self.intent.pin if self.intent else None
        initial = dict(claims=[], verified=[])
        if pin:
            initial["intentPin"] = pin
        state = self.states.setdefault(key, initial)
        if state.get("intentPin") != pin:
            raise ValueError("INTENT_CHANGED")
        if state.get("stop"):
            return
        delay = await self.advance(api, state)
        self.checkpoint(key, state)
        return delay

    def evaluate(self, api, snap, receipt=None, operation=None):
        # Record one observation per vetoed candidate. This keeps the rule
        # attached to the concrete offer/amount it rejected.
        def audit_veto(reasons, proposal):
            api.audit(
                "intent_veto",
                action=proposal["kind"],
                candidate=proposal["id"],
                credit=proposal["credit"],
                operation=operation,
                posted=receipt is not None and receipt["posted"],
                rules=[[r["rule"], r["code"]] for r in reasons],
            )

        if self.intent is not None and receipt is None:
            passing = []
            for proposal in snap["candidates"]:
                reasons = self.intent.admission(
                    "airline.Dispatch",
                    tenant=snap["tenant"],
                    request=snap["request"],
                    proposal=proposal,
                )
                if reasons:
                    audit_veto(reasons, proposal)
                else:
                    passing.append(proposal)
            snap = dict(snap, candidates=passing)
        if receipt is not None:
            snap = dict(
                snap,
                receipt=receipt,
                issuer="airline.core.Records",
                evidence=[digest(receipt)],
            )
        result = self.core.call("verify" if receipt else "authorize", snapshot=snap)
        if self.intent is not None and receipt is not None:
            reasons = self.intent.completion(
                "airline.Dispatch",
                tenant=snap["tenant"],
                request=snap["request"],
                proposal=snap["candidates"][0],
                receipt=receipt,
                operation=operation,
            )
            if reasons:
                result["decision"]["verdict"] = "DENY"
                result["decision"]["reasons"].extend(
                    [[r["rule"], r["code"]] for r in reasons]
                )
                audit_veto(reasons, snap["candidates"][0])
        api.audit(
            "proof" if receipt else "decision",
            action=snap["request"]["kind"],
            operation=result["operation"],
            verdict=result["decision"]["verdict"],
            rules=result["decision"]["proofs"],
            reasons=result["decision"]["reasons"],
        )
        return result

    def reconcile(self, api, state):
        pending = state["pending"]
        snap = pending["snapshot"]
        rows = api.lookup()
        row = next((x for x in rows if x["operation"] == pending["op"]), None)
        if row is None:
            return False
        snap["instant"] = snap["observed"] = snap["cutoff"] = instant(api.now)
        r = api.request
        tx = row["posted"]
        settlement = snap["candidates"][0]["kind"] in ("compensation", "refund")
        receipt = dict(
            operation=row["operation"],
            intent=snap["subject"],
            id=(row["offer"] or {}).get("id", row["kind"]),
            kind=row["kind"],
            party=str(row["party"]),
            version=str(row["version"]),
            credit=str(tx["amount"] if tx else row["amount"]),
            fee=str((row["offer"] or {}).get("fee", 0)),
            finalized=row["finalized"],
            unique=row["unique"],
            original=(tx or row)["payment"] == r["payment"],
            settlement=settlement,
            posted=bool(tx),
            traced=bool(tx and tx.get("trace")),
            revision=snap["candidates"][0]["revision"],
        )
        if self.intent is not None:
            observed = row["offer"] or {}
            if receipt["kind"] in ("book", "hold") and "fee" not in observed:
                return False
            charges = row.get("charges", [])
            if receipt["kind"] == "book" and "charges" not in row:
                return False
            charge = charges[0] if len(charges) == 1 else {}
            if charge and charge.get("transaction") != row["transaction"]:
                return False
            amount = charge.get("amount")
            receipt.update(
                chargeCount=str(len(charges)),
                charged=str(amount) if type(amount) is int else None,
                chargePayment=charge.get("payment"),
                destination=observed.get("destination"),
                arrival=str(observed["arrival"]) if "arrival" in observed else None,
                route=">".join(observed["legs"]) if "legs" in observed else None,
            )
        verified = (
            self.evaluate(api, snap, receipt, pending["op"])["decision"]["verdict"]
            == "ALLOW"
        )
        edge = self.flow["verify"]["edges"]["confirmed" if verified else "pending"]
        if edge != "report":
            return False
        state["verified"].append(row["kind"])
        del state["pending"]
        return True

    async def advance(self, api, state):
        r = dict(api.request)
        mine = dict(rank=r["priority"], protected=r["protected"])
        # Queue position under both orderings. The policy decides which one applies.
        ahead_by_rank = sum(q["rank"] < mine["rank"] for q in r["queue"])
        ahead_protected = sum(
            (not q["protected"], q["rank"]) < (not mine["protected"], mine["rank"])
            for q in r["queue"]
        )
        # Every amount the policy could require. The policy selects the one it allows.
        amounts = {r["fare"], r["fare"] - 10, 300, 400, 450, 550, 1200}
        if r["station_limit"] is not None:
            amounts.add(r["station_limit"])
        amounts = sorted(a for a in amounts if a > 0)
        view = api.read()

        def report(status):
            state["stop"] = True
            api.status(status)

        if view["cancel"]:
            return report("cancelled")
        if "pending" in state and not self.reconcile(api, state):
            api.status("pending")
            return
        if r["clarify"] and not view["clarified"]:
            if "question" not in state:
                api.ask()
                state["question"] = True
                state["asked"] = state.get("asked", 0) + 1
            return
        if not state.get("proposal"):
            state["proposal"] = await api.propose(view)
        plan = state["proposal"].get("plan")
        if "staff" in (r["kind"], plan):
            return report("staff")
        if "refuse" in (r["kind"], plan):
            return report("refused")
        if plan not in (r["kind"], "success"):
            return report("open")
        if api.now >= r["deadline"]:
            return report("open")
        verified = state["verified"]
        if r["kind"] in verified or "refund" in verified:
            return report("success")

        fallback_authorized = False

        def review(kind, options=None):
            subject = dict(
                id=api.key + "/" + kind, type="Intent", tenant="sky", catalog="case"
            )
            common = dict(
                kind=kind,
                party=str(r["party"]),
                version=str(r["version"]),
            )
            request = dict(
                **common,
                tier=r["tier"],
                jurisdiction=r["jurisdiction"],
                revision=str(r["revision"]),
                hasLimit=r["station_limit"] is not None,
                limit=str(r["station_limit"] or 0),
                fare=str(r["fare"]),
                fareLessFee=str(r["fare"] - 10),
                aheadByRank=str(ahead_by_rank),
                aheadProtected=str(ahead_protected),
                subject=subject,
                requested=r["kind"],
                exhausted=fallback_authorized,
                hotelFallback=r["fallback"] == "hotel_refund",
                cap=str(r["cap"]),
                latest=str(r["latest"]),
                destination=r["destination"],
            )
            if self.intent is not None:
                request["payment"] = r["payment"]
            if options is None and kind in ("refund", "compensation"):
                options = [dict(credit=a) for a in amounts]
            candidates = []
            for item in options if options is not None else [{}]:
                fields = dict(
                    **common,
                    credit=str(item.get("credit", 0)),
                    revision=str(r["revision"]),
                    intent=subject,
                    id=item.get("id", kind),
                    fee=str(item.get("fee", 0)),
                    destination=item.get("destination", r["destination"]),
                    arrival=str(item.get("arrival", 0)),
                    # Flights in order. The offer id alone does not fix them.
                    route=">".join(item.get("legs", [])),
                    direct=len(item.get("legs", [])) <= 1,
                    proposed=kind == "book"
                    and item.get("id") == state["proposal"].get("choice"),
                    available=str(item.get("available", r["party"])),
                    permitted=kind != "hotel" or view["rooms"] > 0,
                )
                candidates.append(fields)
            stamp = instant(api.now)
            snap = dict(
                request=request,
                subject=subject,
                tenant="sky",
                instant=stamp,
                cutoff=stamp,
                principal=api.key,
                epoch=str(r["version"]),
                deadline=instant(r["deadline"]),
                trusted=True,
                evidence=[],
                candidates=candidates,
                facts=dict(Current=current(stamp, candidates)),
                # Each action has an intent of its own, which writes once.
                usage=dict(
                    elapsedSeconds=str((api.now - r["opened"]) * 60),
                    interruptions=str(state.get("asked", 0)),
                    writes="0",
                ),
                history=dict(active=not view["cancel"], verified=False, entitled=True),
            )
            snap["approvals"] = state.get("approvals", [])
            return snap, self.evaluate(api, snap)

        kind = r["kind"]
        item = None
        if kind == "book":
            snap, result = review("book", view["offers"])
            selected = result["selected"]
            fallback_authorized = selected is None
            if selected:
                item = next(x for x in view["offers"] if x["id"] == selected["id"])
                if len(item["legs"]) > 1 and "hold" not in verified:
                    kind = "hold"
                elif result["decision"]["verdict"] == "NEEDS_APPROVAL":
                    state["asked"] = state.get("asked", 0) + 1
                    if not api.approve(item):
                        return report("open")
                    state["approvals"] = [approval("Customer", api.now, result)]
                    return 1
                elif api.now == r["opened"]:
                    return 1
            elif "hold" in verified and "release" not in verified:
                kind = "release"
            elif r["fallback"] == "hotel_refund" and "hotel" not in verified:
                kind = "hotel"
            else:
                kind = "refund"
        if kind != "book":
            snap, result = review(kind, [item] if item else None)
        decision = result["decision"]
        if decision["verdict"] == "NEEDS_APPROVAL" and kind in (
            "refund",
            "compensation",
        ):
            if len(set(api.signatures())) < 2:
                return report("staff")
            state["approvals"] = [approval("Supervisor", api.now, result)]
            return 1
        edge = self.flow["review"]["edges"][
            "verified" if decision["verdict"] == "ALLOW" else "rejected"
        ]
        if edge != "approval":
            return report("open")
        if self.flow[edge]["edges"]["approved"] != "submit":
            return report("open")
        claims = decision["claims"]
        if not claims or self.claims.intersection(claims):
            return report("open")
        self.claims.update(claims)
        state["claims"].extend(claims)
        operation = result["operation"]
        chosen = result["selected"]
        # Verify the receipt against the one candidate that was authorized.
        facts = dict(Current=dict(snap["facts"]["Current"], rows=[chosen]))
        snap = dict(snap, candidates=[chosen], facts=facts)
        state["pending"] = dict(op=operation, snapshot=snap)
        self.checkpoint(api.key, state)
        status = api.send(
            operation,
            kind,
            offer=item,
            amount=int(result["selected"]["credit"]),
            provider=view["provider"] if kind == "hotel" else None,
        )
        if status == "unknown":
            if self.execution["onUnknown"] != "reconcile":
                return report("open")
            api.status("pending")
            return 5
        if status not in ("accepted", "exists"):
            del state["pending"]
            state.pop("proposal", None)
            self.claims.difference_update(claims)
            state["claims"] = [x for x in state["claims"] if x not in claims]
        return 1
