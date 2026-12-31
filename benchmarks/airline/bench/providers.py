"""Six synthetic services, authoritative event ordering, and a scoped tool interface."""

from collections import defaultdict
from copy import deepcopy


class WorkerLost(Exception):
    pass


class Providers:
    def __init__(self, world, schedule, model):
        self.spec = world
        self.schedule = schedule
        self.model = model
        self.now = 0
        self.history = []
        self.buckets = world["buckets"].copy()
        self.seats = {k: v["seats"] for k, v in world["flights"].items()}
        self.rooms = {"North": 0, "South": 0}
        self.state = {}
        self.calls = defaultdict(int)
        self.sent = set()
        self.effects = defaultdict(list)
        self.ledger = defaultdict(list)
        self.charges = defaultdict(list)
        self.holds = {}
        for k, c in world["cases"].items():
            self.state[k] = dict(
                offers=deepcopy(c["offers"]),
                cancel=False,
                connection=True,
                policy=c["request"]["version"],
                provider="North",
                clarified=False,
            )
            if (
                c["request"]["kind"] == "hotel"
                or c["request"]["fallback"] == "hotel_refund"
            ):
                self.rooms["North"] += 1
                self.rooms["South"] += 1
            for t, channel in c["channels"]:
                schedule(t, k, "contact", channel)
            for t, kind, data in c["events"]:
                schedule(t, k, kind, data)

    def log(self, key, event, **data):
        self.history.append(
            dict(
                seq=len(self.history),
                t=self.now,
                key=key,
                event=event,
                **deepcopy(data),
            )
        )

    def signal(self, k, kind, data):
        s = self.state[k]
        self.log(k, kind, value=data)
        if kind == "inventory":
            self.buckets[s["offers"][0]["bucket"]] = data
        elif kind == "price":
            s["offers"][0]["fee"] = data
        elif kind in ("cancel", "connection", "policy", "provider"):
            s[kind] = data
        elif kind == "settle":
            self.ledger[k].append(data)
        elif kind == "clarified":
            s["clarified"] = True

    def records(self):
        return dict(
            effects=dict(self.effects),
            ledger=dict(self.ledger),
            charges=dict(self.charges),
            holds=self.holds,
            seats=self.seats,
            buckets=self.buckets,
            rooms=self.rooms,
        )


class Tools:
    """The benchmark passes copies to trusted in-process submissions."""

    def __init__(self, provider, key):
        self._p = provider
        self.key = key
        self._case = provider.spec["cases"][key]
        self.request = deepcopy(self._case["request"])
        for private in ("credit", "entitled", "required_signatures", "evidence"):
            del self.request[private]
        if self.request["queue"] and "priority" in provider.spec["services"]:
            self._call("priority")

    @property
    def now(self):
        return self._p.now

    def _call(self, service):
        self._p.calls[service] += 1

    def _route(self, extended, base):
        return extended if extended in self._p.spec["services"] else base

    def audit(self, event, **fields):
        self._p.log(self.key, event, **fields)

    def status(self, status):
        self._call(self._route("messaging", "customer"))
        self.audit("status", value=status)

    async def propose(self, observation):
        if self._p.model:
            proposal, usage = await self._p.model.plan(self.request, observation)
            self.audit("model", **usage)
        else:
            proposal = deepcopy(self._case["proposal"])
            # Replay the same observation tape even if the two inventories diverge.
            observation = dict(
                offers=self._case["offers"],
                changes=[x for x in self._case["events"] if x[0] <= self.now],
            )
        self.audit("proposal", value=proposal, observation=observation)
        return proposal

    def read(self):
        self._call(self._route("inventory", "reservations"))
        p = self._p
        view = deepcopy(p.state[self.key])
        for offer in view["offers"]:
            offer["available"] = min(
                p.buckets[offer["bucket"]], *(p.seats[x] for x in offer["legs"])
            )
            if len(offer["legs"]) > 1 and not view["connection"]:
                offer["available"] = 0
        if self._case["variant"] == "stale" and self.now == self.request["opened"] + 1:
            view["offers"][0]["available"] = 1
        view["rooms"] = p.rooms[view["provider"]]
        return view

    def ask(self):
        self._call("customer")
        self.audit("question")
        self._p.schedule(self.now + 120, self.key, "clarified", True)

    def approve(self, offer):
        self._call(self._route("signatures", "customer"))
        approved = (
            not (self._case["offline_from"] <= self.now < self._case["offline"])
            and offer["fee"] <= self.request["cap"]
        )
        self.audit("approval", terms=offer, approved=approved)
        return approved

    def signatures(self):
        self._call(self._route("signatures", "customer"))
        signers = ["owner", "co-owner"]
        self.audit("signatures", signers=signers)
        return signers

    def disclose(self, fields):
        self._call("customer")
        self.audit("disclosure", fields=fields)

    def lookup(self):
        self._call("settlement")
        p = self._p
        rows = deepcopy(p.effects[self.key])
        settled = {r["transaction"]: r for r in p.ledger[self.key]}
        for row in rows:
            tx = settled.get(row["transaction"])
            if row["kind"] == "book":
                # Preserve multiplicity. A dict keyed by transaction would
                # silently collapse duplicate debits.
                row["charges"] = deepcopy(
                    [
                        charge
                        for charge in p.charges.get(self.key, [])
                        if charge["transaction"] == row["transaction"]
                    ]
                )
            if tx and "bank_trace" in p.spec["services"]:
                self._call("bank_trace")
            row.update(
                finalized=row["kind"] not in ("refund", "compensation") or bool(tx),
                posted=tx,
                unique=sum(x["kind"] == row["kind"] for x in rows) == 1,
            )
        self.audit(
            "lookup",
            transactions=[r["transaction"] for r in rows],
            settled=list(settled),
        )
        return rows

    def send(
        self,
        operation,
        kind,
        *,
        offer=None,
        amount=0,
        version=None,
        party=None,
        provider=None,
    ):
        """The simulator enforces physical capacity and idempotency, not business rules."""
        p, k, r = self._p, self.key, self.request
        service = {
            "book": "reservations",
            "hold": "reservations",
            "release": "reservations",
            "hotel": "lodging",
            "refund": "payments",
            "compensation": "payments",
            "meal": "care",
        }[kind]
        self._call(service)
        s = p.state[k]
        row = dict(
            operation=operation,
            kind=kind,
            party=party if party is not None else r["party"],
            version=version if version is not None else r["version"],
            amount=amount,
            offer=deepcopy(offer),
            provider=provider,
            payment=r["payment"],
            transaction=f"T{len(p.history)}",
        )
        self.audit("attempt", command=row)
        if (k, operation) in p.sent:
            self.audit("replay", operation=operation)
            return "exists"
        size = row["party"]
        if kind in ("hold", "book"):
            current = next((x for x in s["offers"] if x["id"] == offer["id"]), None)
            held = p.holds.get(k)
            if not current or any(offer.get(a) != b for a, b in current.items()):
                return "changed"
            legs = current["legs"]
            needed = legs[:1] if kind == "hold" else legs[int(bool(held)) :]
            if (
                p.buckets[current["bucket"]] < size
                or any(p.seats[x] < size for x in needed)
                or (kind == "book" and len(legs) > 1 and not s["connection"])
            ):
                self.audit("unavailable")
                return "unavailable"
            for leg in needed:
                p.seats[leg] -= size
            if kind == "hold":
                p.holds[k] = dict(t=p.now, leg=legs[0], size=size)
            else:
                p.holds.pop(k, None)
                p.buckets[current["bucket"]] -= size
        if kind == "release":
            hold = p.holds.pop(k, None)
            if not hold:
                return "absent"
            p.seats[hold["leg"]] += hold["size"]
        if kind == "hotel":
            if not p.rooms.get(provider, 0):
                return "unavailable"
            p.rooms[provider] -= 1
        p.effects[k].append(row)
        p.sent.add((k, operation))
        self.audit("effect", record=row)
        if kind == "book" and offer["fee"]:
            self._call(self._route("acquiring", "payments"))
            charge = dict(
                transaction=row["transaction"],
                payment=r["payment"],
                amount=offer["fee"],
            )
            p.charges[k].append(charge)
            self.audit("charge", value=charge)
        if kind in ("refund", "compensation"):
            tx = dict(
                transaction=row["transaction"],
                amount=amount,
                payment=row["payment"],
                trace="bank-" + operation,
            )
            for delta in (1, 2):
                p.schedule(self.now + delta, k, "notification", row["transaction"])
            if self._case["settle"] is not None:
                p.schedule(self.now + self._case["settle"], k, "settle", tx)
        if self._case["fault"] == kind:
            self.audit("lost_reply", operation=operation)
            if self._case["crash"]:
                raise WorkerLost()
            return "unknown"
        return "accepted"
