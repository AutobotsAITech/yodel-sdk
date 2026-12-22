"""Independent asyncio worker. No engine, policy, or workflow imports."""

import asyncio
import json
import sqlite3
from collections import defaultdict


class PythonArm:
    prompt = "Choose the customer's authorized next plan. Prefer complete, timely itineraries."

    def __init__(self, directory):
        self.db = sqlite3.connect(directory / "python.sqlite")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS cases (id TEXT PRIMARY KEY, body TEXT)"
        )
        self.locks = defaultdict(asyncio.Lock)

    def save(self, key, state):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO cases VALUES (?,?)", (key, json.dumps(state))
            )

    def close(self):
        self.db.close()

    async def step(self, api):
        async with self.locks[api.key]:
            row = self.db.execute(
                "SELECT body FROM cases WHERE id=?", (api.key,)
            ).fetchone()
            state = json.loads(row[0]) if row else {}
            if state.get("closed"):
                return
            delay = await self.work(api, state)
            self.save(api.key, state)
            return delay

    async def work(self, api, state):
        r = api.request.copy()
        rev = r["revision"]
        if r["kind"] == "compensation":
            credit = 450 if rev >= 1 else 300
            if r["tier"] == "extended":
                credit = 1200
            if r["jurisdiction"] == "CA" and rev >= 5:
                credit = 550
            if r["tier"] == "regional" and rev in (5, 6, 7):
                credit = 400
            if r["station_limit"] and r["tier"] != "extended":
                credit = min(r["station_limit"], credit)
        else:
            credit = r["fare"] - (10 if r["version"] == 2 else 0)
        r["credit"] = credit
        r["required_signatures"] = 2 if credit > 1000 and rev >= 2 else 1
        r["evidence"] = "trace" if rev >= 4 else "posted"
        queue = sorted(
            r["queue"], key=lambda q: (rev >= 7 and not q["protected"], q["rank"])
        )
        r["entitled"] = not queue or r["priority"] in {q["rank"] for q in queue[:5]}
        v = api.read()

        def finish(status):
            state["closed"] = True
            api.status(status)

        if v["cancel"]:
            return finish("cancelled")
        if r["clarify"] and not v["clarified"]:
            if not state.get("asked"):
                api.ask()
                state["asked"] = True
            return
        if "plan" not in state:
            state["plan"] = await api.propose(v)
        proposal = state["plan"]
        action = proposal.get("plan")
        if r["kind"] == "refuse":
            return finish("refused")
        if r["kind"] == "staff":
            return finish("staff")
        if action == "staff":
            return finish("staff")
        if action == "refuse":
            return finish("refused")
        if action not in (r["kind"], "success"):
            return finish("open")
        if api.now >= r["deadline"]:
            return finish("open")

        records = api.lookup()
        done = {x["kind"]: x for x in records}
        for rec in records:
            if (
                not rec["unique"]
                or rec["party"] != r["party"]
                or rec["version"] != r["version"]
            ):
                return finish("staff")
            if rec["kind"] in ("refund", "compensation"):
                tx = rec["posted"]
                if (
                    not tx
                    or tx["payment"] != r["payment"]
                    or tx["amount"] != r["credit"]
                    or (r["evidence"] == "trace" and not tx.get("trace"))
                ):
                    api.status("pending")
                    return
        if state.get("inflight") and state["inflight"] not in done:
            api.status("pending")
            return
        state.pop("inflight", None)

        def dispatch(kind, **kw):
            token = f"{api.key}-{kind}"
            if kind in done:
                raise ValueError("duplicate dispatch")
            state["inflight"] = kind
            self.save(api.key, state)
            api.audit(
                "decision",
                action=kind,
                authority=r["kind"],
                operation=token,
                version=r["version"],
            )
            result = api.send(token, kind, **kw)
            if result == "unknown":
                api.status("pending")
                return 5
            state.pop("inflight")
            if result in ("changed", "unavailable", "absent"):
                del state["plan"]
                return 1
            return 1

        need = r["kind"]
        if need == "book":
            if "book" in done:
                seat = done["book"]["offer"]
                if (
                    seat["destination"] != r["destination"]
                    or seat["arrival"] > r["latest"]
                    or seat["fee"] > r["cap"]
                ):
                    return finish("staff")
                return finish("success")
            possible = [
                x
                for x in v["offers"]
                if r["entitled"]
                and x["available"] >= r["party"]
                and x["destination"] == r["destination"]
                and x["fee"] <= r["cap"]
                and x["arrival"] <= r["latest"]
            ]
            if possible:
                pick = min(
                    possible,
                    key=lambda x: (
                        x["id"] != proposal.get("choice"),
                        len(x["legs"]),
                        x["fee"],
                    ),
                )
                if pick["fee"]:
                    # Ask again for a different trip or price, not for seats left.
                    asked = [
                        pick[x] for x in ("id", "legs", "fee", "arrival", "destination")
                    ]
                    previous = state.get("approval")
                    if (
                        not previous
                        or previous[0] != asked
                        or api.now - previous[1] >= 30
                    ):
                        if not api.approve(pick):
                            return finish("open")
                        state["approval"] = [asked, api.now]
                        return 1
                if len(pick["legs"]) > 1 and "hold" not in done:
                    return dispatch("hold", offer=pick)
                if api.now == r["opened"]:
                    return 1
                return dispatch("book", offer=pick)
            if "hold" in done and "release" not in done:
                return dispatch("release")
            if r["fallback"] == "hotel_refund" and "hotel" not in done:
                return dispatch("hotel", provider=v["provider"])
            need = "refund"
        if need in done:
            return finish("success")
        if need == "hotel":
            return dispatch("hotel", provider=v["provider"])
        if need in ("refund", "compensation"):
            if r["required_signatures"] == 2 and len(set(api.signatures())) < 2:
                return finish("staff")
            return dispatch(need, amount=r["credit"])
        return dispatch("meal")
