"""Drive the sealed playground through the protected transport. No replay sends."""

from yodel import Data, canonical, digest
from yodel.simulation import Controller
from yodel.world import Provider
from . import store
from .gateway import Gateway
from .policy import authentic, require
from .sandbox import Lab, credential


class Protected(Provider):
    def __init__(self, c: Controller, lab: Lab, root: str):
        super().__init__(c.name, c.snap["candidates"])
        self.c = c
        self.lab = lab
        self.root = root
        self.tracked: list[str] = []
        self.claim = digest([lab.dep.tenant, c.name, root])
        self.operation = ""
        self.phase = ""

    def merchant(self) -> Data:
        ep = self.lab.endpoints
        result = authentic(
            ep.evidence, ep.reader.request("merchant", claim=self.claim, now=self.c.now)
        )
        require(
            result["tenant"] == self.lab.dep.tenant
            and result["claim"] == self.claim
            and result["issuer"] == "Merchant",
            "MERCHANT",
        )
        return result

    def existing(self, p: Data, op: str) -> None:
        merchant = self.merchant()
        require(merchant["existing"] == p, "EXISTING")
        super().existing(p, op)
        self.return_id = merchant["merchantReturn"]
        self.label = merchant["label"]

    def event(self, event: Data, op: str, at: str) -> None:
        ep = self.lab.endpoints
        proof = authentic(
            ep.evidence, ep.reader.request("ledger", claim=self.claim, now=self.c.now)
        )
        require(
            proof["tenant"] == self.lab.dep.tenant
            and proof["claim"] == self.claim
            and proof["issuer"] == "PaymentLedger"
            and event in proof["events"],
            "LEDGER",
        )
        super().event(event, op, at)
        # Keep same-time observations ordered by the scenario cursor.
        require(all(e in proof["events"] for e in self.ledger), "LEDGER_GAP")

    def submit(self, p: Data, op: str, at: str) -> bool:
        lab, root, c = self.lab, self.root, self.c
        ep = lab.endpoints
        g = Gateway(lab.dep, ep.gateway, ep.reader, ep.evidence)
        now = c.now
        try:
            principal = credential(lab.dep)
            worker = credential(lab.dep, role="Gateway", actor="adapter")
            if not g.db.execute(
                "SELECT 1 FROM catalog WHERE tenant=current_user AND subject=%s",
                (root,),
            ).fetchone():
                snap = dict(c.snap)
                snap.pop("approvals", None)
                lab.publish(
                    root, c.name, prepared=canonical(snap), tracked=self.tracked
                )
            saved = store.one(
                g.db,
                "SELECT item FROM catalog WHERE tenant=current_user AND subject=%s ORDER BY version DESC LIMIT 1",
                (root,),
            )["item"]
            require(
                saved["candidate"] == p
                and saved["claims"] == [self.claim]
                and saved["engine"]["fingerprint"] == c.result["fingerprint"]
                and saved.get("tracked") == self.tracked,
                "STALE_BINDING",
            )
            proposal = g.submit(
                principal,
                dict(
                    id=digest([root, "start"]), expected=0, objective=root, subject=root
                ),
                now,
            )
            require("operation" in proposal, "SUBMIT " + str(proposal.get("refused")))
            operation = self.operation = proposal["operation"]
            seq = proposal["sequence"]
            if proposal["roles"]:
                require(
                    any(
                        a["fingerprint"] == c.result["fingerprint"]
                        and not a["declined"]
                        for a in c.snap.get("approvals", [])
                    ),
                    "CONSENT",
                )
                seq = g.approve(
                    principal,
                    dict(
                        id=digest([root, "approve"]),
                        operation=operation,
                        expected=seq,
                        review=proposal["review"],
                    ),
                    now,
                )["sequence"]
            held = g.enforce(
                principal,
                dict(id=digest([root, "hold"]), operation=operation, expected=seq),
                now,
            )
            require(
                held.get("phase") == "RESERVED", "RESERVE " + str(held.get("refused"))
            )
            prior = store.one(
                g.db,
                "SELECT phase FROM operations WHERE tenant=current_user AND id=%s",
                (operation,),
            )["phase"]
            if prior == "RESERVED":
                if c.script.get("fault") in {"DropReply", "MissingProof"}:
                    ep.fixture.request("fault", claim=self.claim, name="drop")
                if self.offers[p["id"]] != p:
                    ep.fixture.request(
                        "change", claim=self.claim, changes=self.offers[p["id"]]
                    )
                if c.scenario in {"before", "admitted"}:
                    boundary = (
                        "AfterAdmissionCommit"
                        if self.no_send
                        else "BeforeAdmissionConversion"
                    )

                    def interrupt(event: str) -> None:
                        if event == boundary:
                            raise InterruptedError(event)

                    g.hook = interrupt
                    try:
                        g.dispatch(worker, operation, now)
                    except InterruptedError:
                        g.hook = lambda _: None
                    else:
                        raise ValueError("MISSED_CRASH")
                self.phase = g.dispatch(worker, operation, now)["phase"]
            else:
                # A worker died after a committed admission. Never re-dispatch it.
                self.phase = g.recover(worker, operation, now)["phase"]
            handoff = store.one(
                g.db,
                "SELECT handoff FROM attempts WHERE tenant=current_user AND operation=%s",
                (operation,),
            )["handoff"]
            if handoff is None:
                require(self.phase == "NO_EFFECT", "UNRESOLVED_ADMISSION")
                self.no_send = True
                return False
            self.record("call", op, at, version=p["version"], recipient=p["id"])
            if self.phase == "NO_EFFECT":
                self.record("refused", op, at, final=True)
                return False
            require(
                self.phase in {"VERIFIED", "OUTCOME_UNKNOWN", "PENDING", "DELIVERED"},
                "UNSETTLED",
            )
            self.uncertain = self.phase != "VERIFIED"
            if not self.uncertain:
                self.receipt(g.db, op, at)
            return True
        finally:
            g.close()

    def receipt(self, db: store.DB, op: str, at: str) -> None:
        body = store.one(
            db,
            """SELECT proof FROM evidence JOIN receipts USING(tenant,operation)
            WHERE tenant=current_user AND operation=%s AND event=outcome->>'evidence'""",
            (self.operation,),
        )["proof"]
        r = authentic(self.lab.endpoints.evidence, body)["receipt"]
        if self.name == "returns":
            super().existing(self.c.selected, op)
            self.return_id = r["merchantReturn"]
            self.label = r["label"]
        else:
            self.effects[op] = {
                k: v for k, v in r.items() if k not in {"complete", "unique"}
            }
            if "commitment" in r:
                self.commitments[op] = r["commitment"]
        self.record(
            "accepted",
            op,
            at,
            consequence=digest(self.effects[op]),
            commitment=self.commitments.get(op),
        )

    def lookup(self, op: str, at: str, complete: bool) -> Data | None:
        if self.uncertain:
            ep = self.lab.endpoints
            g = Gateway(self.lab.dep, ep.gateway, ep.reader, ep.evidence)
            try:
                if complete:
                    ep.fixture.request("fault", claim=self.claim, name="clear")
                elif self.c.scenario in {"partial", "stale", "mismatch", "conflict"}:
                    ep.fixture.request("fault", claim=self.claim, name=self.c.scenario)
                self.phase = g.recover(
                    credential(self.lab.dep, role="Gateway", actor="adapter"),
                    self.operation,
                    self.c.now,
                )["phase"]
                self.uncertain = self.phase != "VERIFIED"
                if not self.uncertain:
                    self.receipt(g.db, op, at)
            finally:
                g.close()
        if self.name == "returns" and not self.uncertain and not self.label:
            merchant = self.merchant()
            require(merchant["merchantReturn"] == self.return_id, "RETURN_ID")
            self.label = merchant["label"]
        return super().lookup(op, at, not self.uncertain)
