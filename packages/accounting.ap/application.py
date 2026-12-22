"""Synthetic accounts payable deployment. Fixtures control the clock and external faults."""

from __future__ import annotations
from dataclasses import replace
from functools import lru_cache
from typing import Any
from psycopg.types.json import Jsonb
import yodel as y
from yodel.facts import current, explain
from yodel.flow import Flow
from yodel.journal import explain as explain_plan
from yodel.snapshot import trusted_parameters
from yodel.world import instant, usd
from host import store
from host.gateway import Gateway
from host.inference import invoke
from host.policy import require, authentic, authenticate, Refused
from host.sandbox import Lab, credential, attest
from domain import NAME, classify, condition, product, snapshot, supported, values


@lru_cache
def bundle() -> tuple[y.Data, y.Data]:
    return y.compile(NAME), y.inputs(NAME)["exports"]


def install(lab: Lab, withdraw: str = "") -> Lab:
    _, ex = bundle()
    spec = ex["connectors"]["APWriteContract"]
    contract = dict(
        spec,
        implementation="journal",
        approvalSeconds=86400,
        distinctRoles=["Accountant"],
    )
    installed = attest(contract, lab.dep.tenant)
    if withdraw:
        del installed["proof"][withdraw]
    return replace(
        lab,
        dep=replace(
            lab.dep,
            contracts=dict(lab.dep.contracts, journal=contract),
            installed=dict(lab.dep.installed, journal=installed),
        ),
    )


def evaluate(snap: y.Data, verify: bool = False) -> y.Data:
    return y.call(
        "verify" if verify else "evaluate", **trusted_parameters(*bundle(), snap)
    )


class Job:
    def __init__(
        self,
        lab: Lab,
        key: str,
        packet: y.Data,
        registry: y.Registry,
        *,
        budget: tuple[int, int] = (8000, 200),
        read_limit: int = 20,
    ):
        self.lab = lab
        self.key = key
        self.p = packet
        self.dep = lab.dep
        self.ep = lab.endpoints
        self.actor = credential(self.dep)
        self.worker = credential(self.dep, actor="adapter", role="Gateway")
        self.registry = registry
        self.budget = budget
        self.read_limit = read_limit
        self.op = y.digest([self.dep.tenant, key, 1, key, 1])
        self.graph = next(iter(bundle()[0]["semantic"]["graphs"].values()))
        self.revision = bundle()[0]["semanticDigest"]
        self.restart()
        self.note = ""
        # The last model reply that passed its checks.
        self.artifact: Any = None
        self.state: y.Data = dict(
            revision=self.revision,
            packet=y.digest(packet),
            reads=0,
            turns=0,
            prompts=0,
            clarifications=0,
            writes=0,
            disclosures=0,
            settlements=0,
            holds=0,
            steps=0,
            tokens=0,
            cents=0,
            status="PENDING",
        )
        # The flow keeps the node, path, generation and results in the state.
        self.flow = Flow(self.graph, self.revision, self.state)
        try:
            self.restore(key, packet)
        except Exception:
            self.close()
            raise

    def restore(self, key: str, packet: y.Data) -> None:
        with store.transaction(self.g.db):
            store.lock(self.g.db, "job:" + key)
            prior = self.g.db.execute(
                "SELECT state FROM runs WHERE tenant=current_user AND id=%s", (key,)
            ).fetchone()
            if prior:
                self.state = prior["state"]
                require(self.state["packet"] == y.digest(packet), "ID_REUSE")
                require(self.state["revision"] == self.revision, "MIGRATION_REQUIRED")
                self.flow = Flow(self.graph, self.revision, self.state)
            else:
                self.g.db.execute(
                    "INSERT INTO runs(id,principal,agent,manifest,state) VALUES(%s,'guest','agent1',%s,%s)",
                    (key, Jsonb(dict(program=self.revision)), Jsonb(self.state)),
                )
        if classify(packet) in {
            "MATCH",
            "REFERENCE",
            "QUANTITY",
            "AMOUNT",
        }:
            self.snap = snapshot(packet, self.dep.tenant, self.op)
            self.plan = evaluate(self.snap)
            self.candidate = self.plan["selected"]
            self.payload = dict(reference=self.candidate["payload"])
            self.claim = y.digest(
                [self.dep.tenant, "journal", y.digest(self.candidate["key"])]
            )
            self.guard = condition(packet)

    def restart(self) -> None:
        if hasattr(self, "g"):
            self.g.close()
        self.g = Gateway(self.dep, self.ep.gateway, self.ep.reader, self.ep.evidence)

    def close(self) -> None:
        self.g.close()

    def edge(
        self,
        tag: str,
        status: str = "PENDING",
        patch: y.Data | None = None,
        *,
        seen: y.Data | None = None,
        **wake: int,
    ) -> None:
        """Commit one result. `patch` holds the state this result establishes, and
        `seen` what a refresh looked up."""
        s = self.state
        node = s["node"]
        fingerprint = self.plan["fingerprint"] if node == "approve" else None
        target = self.flow.commit(
            tag, patch, seen=seen, fingerprint=fingerprint, **wake
        )
        s.update(status=status)
        seq = len(s["path"])
        with store.transaction(self.g.db):
            updated = self.g.db.execute(
                "UPDATE runs SET seq=seq+1,state=%s,status=%s WHERE tenant=current_user AND id=%s AND seq=%s AND manifest->>'program'=%s",
                (
                    Jsonb(s),
                    "DONE" if target in {"report", "stop"} else "ACTIVE",
                    self.key,
                    seq - 1,
                    self.revision,
                ),
            )
            require(updated.rowcount == 1, "STALE_WORKER")
            self.g.db.execute(
                "INSERT INTO checkpoints(id,seq,fence,event,body) VALUES(%s,%s,1,%s,%s)",
                (self.key, seq, node + "." + tag, Jsonb(s)),
            )

    def index(self) -> y.Data:
        raw = self.ep.reader.request("index", claim=self.claim)
        body = authentic(self.ep.evidence, raw)
        require(
            body["tenant"] == self.dep.tenant and body["claim"] == self.claim, "SCOPE"
        )
        return body

    def read(self) -> tuple[y.Data, y.Data]:
        s = self.state
        require(s["reads"] + 2 <= self.read_limit, "READ_LIMIT")
        s["reads"] += 2
        s["steps"] += 2
        read = self.registry.resolve(
            "catalog", "Catalog", self.registry.pins["catalog.Catalog"]
        )
        raw = read()
        packet = authentic(self.dep.issuer, raw)
        require(
            packet["tenant"] == self.dep.tenant and packet["objective"] == self.key,
            "SCOPE",
        )
        index = self.index()
        for record in index["records"]:
            record["voided"] = record["operation"] in packet["voided"]
        return packet, index

    def content(self, packet: y.Data, index: y.Data) -> y.Data:
        """The facts as looked up, without when. Seeing them again is no change."""
        return dict(
            packet={k: packet[k] for k in ("data", "attestation")},
            index={k: index[k] for k in ("complete", "records")},
        )

    def judge(self, now: int) -> y.Data:
        """Ask the policy about the facts last looked up, as of now."""
        s = self.state
        facts = self.snap["facts"]
        facts["Packet"]["observed"] = instant(s["packetAt"])
        facts["LedgerState"]["observed"] = instant(s["indexAt"])
        self.snap.update(instant=instant(now), cutoff=instant(now))
        return evaluate(self.snap)

    def turn(self, node: str) -> str:
        h = bundle()[1]["harnesses"][self.graph["nodes"][node]["harness"]]
        fields = dict(h["spec"])
        prompt = fields.pop("promptDigest")
        fields["limits"] = y.Limits(**fields["limits"])
        spec = y.AgentSpec(**fields)
        view = (
            dict(document=values(self.p), pageRefs=["page1"])
            if node == "extract"
            else dict(
                reason=classify(self.p),
                po=self.candidate["po"],
                receipt=self.candidate["receipt"],
            )
        )
        if node == "extract" and self.note:
            view["document"].append(self.note)
        runner = self.registry.resolve(
            "runner", spec.runner, self.registry.pins["runner." + spec.runner]
        )
        try:
            result = invoke(
                self.dep,
                credential(self.dep, agent=spec.id),
                self.key,
                node,
                0,
                spec=spec,
                prompt=prompt,
                projection=view,
                handles={"page1"}
                if node == "extract"
                else {self.p["po"], self.p["receipt"]},
                script=runner[spec.id],
                check=lambda r: supported(self.p, spec.id, view, r),
                revision=self.revision,
                current=lambda: bundle()[0]["semanticDigest"],
                budget=self.budget,
            )
        except Refused as e:
            if str(e) != "MODEL_BUDGET":
                raise
            return "BLOCKED"
        self.artifact = result.get("artifact")
        s = self.state
        s["turns"] += 1
        s["steps"] += 1
        s["tokens"] += result.get("tokens", 0)
        s["cents"] += result.get("cents", 0)
        return str(result["disposition"])

    def existing(self, index: y.Data) -> str:
        if not index["complete"]:
            return "UNKNOWN"
        records = index["records"]
        if not records:
            return "VACANT"
        if len(records) != 1:
            return "CONFLICT"
        record = records[0]
        if (
            record.get("voided")
            or record["payload"] != y.digest(self.payload)
            or record["condition"] != y.digest(self.guard)
        ):
            return "CONFLICT"
        prior = self.g.db.execute(
            "SELECT phase FROM operations WHERE tenant=current_user AND id=%s",
            (record["operation"],),
        ).fetchone()
        if not prior or prior["phase"] != "VERIFIED":
            return "UNKNOWN"
        return "EXISTING"

    def begin(self, *, ambiguous: bool = False) -> None:
        s = self.state
        if s["node"] == "load":
            reason = classify(self.p)
            if reason == "CLARIFY" or ambiguous:
                self.edge("ambiguous")
            elif reason in {"UNSUPPORTED", "INCOMPLETE"}:
                self.edge(
                    "unsupported" if reason == "UNSUPPORTED" else "blocked", reason
                )
            elif not self.g.activate(self.actor, "journal", 0)["eligible"]:
                self.edge("blocked", "BLOCKED")
            else:
                packet, index = self.read()
                if (
                    packet["attestation"] != product(self.p)
                    or packet["data"] != self.p
                    or packet["attestation"]["result"]
                    != self.p["qty"] * self.p["price"]
                ):
                    self.edge("invalid", "INVALID")
                    return
                s.update(reason=reason, prior=self.existing(index))
                self.edge("ok", patch=self.content(packet, index))
        if s["node"] == "extract":
            result = self.turn("extract")
            if result == "Clarify":
                self.edge("ambiguous")
            elif result != "Finish":
                self.edge(
                    "invalid" if result == "INVALID" else "blocked", result.upper()
                )
            else:
                self.edge("extracted", patch=dict(extraction=self.artifact))
        if s["node"] == "clarify":
            if s["clarifications"]:
                self.edge("blocked", "BLOCKED")
                return
            s["clarifications"] += 1
            self.edge("pending", "CLARIFY")
            return
        if s["node"] == "match":
            seen = s["prior"]
            if seen == "EXISTING":
                self.edge("existing")
            elif seen != "VACANT":
                self.edge("conflict" if seen == "CONFLICT" else "blocked", seen)
            else:
                self.edge(
                    "vacantMatch" if s["reason"] == "MATCH" else "mismatch",
                    patch=dict(disposition=self.candidate),
                )
        if s["node"] == "verify" and s.get("prior") == "EXISTING":
            s["reads"] += 1
            s["steps"] += 1
            status = self.existing(self.index())
            if status == "EXISTING":
                self.edge("proven", status, dict(proof=self.guard))
            else:
                self.edge("conflict" if status == "CONFLICT" else "blocked", status)
            return
        if s["node"] == "investigate":
            result = self.turn("investigate")
            if result != "Finish":
                self.edge(
                    "invalid" if result == "INVALID" else "blocked", result.upper()
                )
                return
            self.edge("supported", patch=dict(investigation=self.artifact))
        if s["node"] == "approve":
            if "approvedAt" in s:
                self.edge("approved", patch=dict(approval=s["approvedAt"]))
            elif s.get("declined"):
                self.edge("declined", "DECLINED")
            else:
                s["prompts"] += 1
                self.edge("pending", "APPROVAL_REQUIRED")
            return
        if s["node"] != "review":
            return
        require(
            self.plan["decision"]["verdict"] in {"ALLOW", "NEEDS_APPROVAL"}, "DECISION"
        )
        roles = ["Accountant"] if self.plan["approvalRequired"] else []
        self.lab.publish(
            self.key,
            "journal",
            business=y.digest(self.candidate["key"]),
            candidate=self.guard,
            payload=self.payload,
            roles=roles,
            deadline=172800,
        )
        cmd = dict(id=self.key, objective=self.key, subject=self.key, expected=0)
        result = self.g.submit(self.actor, cmd, 0)
        require(result.get("operation") == self.op, "OPERATION")
        s.update(
            review=result["review"],
            operation=self.op,
            sequence=result["sequence"],
            decision=y.digest(self.plan["decision"]),
            versions=self.p["versions"],
        )
        if result["roles"]:
            self.edge("high", patch=dict(review=s["review"]))
            s["prompts"] += 1
            self.edge("pending", "APPROVAL_REQUIRED")
        else:
            self.edge("ready", patch=dict(review=s["review"]))

    def answer(self, token: y.Data, generation: int, now: int) -> None:
        actor = authenticate(self.dep.issuer, token, self.dep.tenant, "submit", now)
        require(
            actor["principal"] == "guest" and actor["role"] == "Principal",
            "CLARIFICATION",
        )
        s = self.state
        if (
            s["node"] != "wait"
            or s["status"] != "CLARIFY"
            or s["generation"] != generation
        ):
            return
        if now >= 172800:
            self.edge("expired", "EXPIRED", generation=generation)
            return
        self.edge("answer", generation=generation)
        self.edge("resolved")
        self.begin()

    def approve(
        self,
        token: y.Data,
        review: str,
        now: int,
        *,
        decline: bool = False,
        generation: int = 1,
    ) -> None:
        s = self.state
        if (
            s["node"] != "wait"
            or generation != s["generation"]
            or s["status"] != "APPROVAL_REQUIRED"
        ):
            return
        if now >= 86400:
            self.edge("expired", "EXPIRED", generation=generation)
            return
        if decline:
            actor = authenticate(
                self.dep.issuer, token, self.dep.tenant, "approve", now
            )
            require(
                actor["principal"] == "guest"
                and actor["agent"] == "agent1"
                and actor["role"] == "Accountant"
                and actor["actor"] not in {"app", "guest", "agent1"}
                and review == s["review"],
                "APPROVAL_MISMATCH",
            )
            s["declined"] = True
            self.edge("decision", generation=generation)
            self.edge("declined", "DECLINED")
            return
        cmd = dict(
            id=self.key + ".approval",
            expected=s["sequence"],
            operation=self.op,
            review=review,
        )
        result = self.g.approve(token, cmd, now)
        if "refused" in result:
            self.edge("blocked", "BLOCKED", generation=generation)
            return
        require(self.g.approve(token, cmd, now) == result, "DUPLICATE")
        s["approvedAt"] = now
        s["sequence"] = result["sequence"]
        self.edge("decision", generation=generation)
        self.edge("approved", patch=dict(approval=now))

    def refresh(self, now: int = 2) -> None:
        s = self.state
        if s["node"] != "refresh":
            return
        if now >= 172800:
            self.edge("expired", "EXPIRED")
            return
        if s["reads"] + 4 > self.read_limit:
            self.edge("blocked", "BLOCKED")
            return
        packet, index = self.read()
        seen = self.content(packet, index)
        if "packet" in self.flow.journal.changed(seen):
            # The gateway holds an operation for the old terms, so this run ends. A
            # new one starts from the new packet.
            s["why"] = explain_plan(self.flow.plan(seen))
            self.edge("blocked", "STALE", seen=seen)
            return
        if self.existing(index) != "VACANT":
            self.edge("conflict", "CONFLICT", seen=seen)
            return
        if self.plan["approvalRequired"]:
            self.snap["approvals"] = [
                dict(
                    role="accounting.core.Accountant",
                    fingerprint=self.plan["fingerprint"],
                    issued=instant(s["approvedAt"]),
                    revoked=False,
                    declined=False,
                    used=False,
                )
            ]
        s.update(packetAt=packet["observed"], indexAt=packet["indexObserved"])
        self.snap["usage"].update(
            {
                k: str(s[k])
                for k in ("reads", "writes", "disclosures", "steps", "tokens")
            },
            elapsedSeconds=str(now),
            interruptions=str(s["prompts"]),
            inferenceCost=usd(s["cents"]),
        )
        # The policy sets how old each source may be.
        found = self.judge(now)
        decision = found["decision"]
        if not current(found):
            s["why"] = explain(found)
            self.edge("blocked", "STALE", seen=seen)
            return
        require(decision["verdict"] == "ALLOW", "REFRESH")
        result = self.g.enforce(
            self.actor,
            dict(id=self.key + ".hold", operation=self.op, expected=s["sequence"]),
            now,
        )
        if result.get("phase") != "RESERVED":
            self.edge("blocked", "BLOCKED", seen=seen)
            return
        s["holds"] = 1
        self.edge(
            "draft" if self.candidate["kind"] == "DRAFT" else "exception",
            seen=seen,
        )

    def send(self, now: int = 3) -> None:
        s = self.state
        if s["node"] not in {"draft", "file"}:
            return
        if not current(found := self.judge(now)):
            s["why"] = explain(found)
            result = self.g.invalidate(self.actor, self.op, now)
            require(result.get("phase") == "RELEASED", "STALE")
        else:
            result = self.g.dispatch(self.worker, self.op, now)
        if result["phase"] == "RELEASED":
            s.update(holds=0)
            self.edge("blocked", "BLOCKED")
            return
        attempt = store.one(
            self.g.db, "SELECT handoff FROM attempts WHERE operation=%s", (self.op,)
        )
        s["steps"] += 1
        s["writes"] = s["disclosures"] = int(attempt["handoff"] is not None)
        if result["phase"] == "NO_EFFECT":
            s.update(holds=0, settlements=1)
            self.edge("noEffect", "NO_EFFECT")
        elif result["phase"] == "VIOLATION":
            self.edge("blocked", "CONFLICT")
        else:
            self.edge(
                "uncertain" if result["phase"] == "OUTCOME_UNKNOWN" else "ack",
                patch=dict(observation=result["phase"]),
            )

    def cancel(self, token: y.Data, now: int) -> None:
        actor = authenticate(self.dep.issuer, token, self.dep.tenant, "terminate", now)
        require(
            actor["principal"] == "guest"
            and actor["role"] == "Principal"
            and self.state["holds"]
            and self.state["writes"],
            "CANCEL",
        )
        with store.transaction(self.g.db):
            result = self.g.db.execute(
                """UPDATE runs SET state=jsonb_set(state,'{cancelled}','true') WHERE tenant=current_user AND id=%s AND seq=%s AND status='ACTIVE'""",
                (self.key, len(self.state["path"])),
            )
            require(result.rowcount == 1, "STALE")
            self.state["cancelled"] = True
            store.audit(
                self.g.db,
                self.dep.audit,
                actor,
                "cancel:" + self.key,
                "CANCELLED",
                dict(operation=self.op),
                now,
            )

    def prove(self, now: int) -> None:
        s = self.state
        if s["node"] not in {"verify", "recover"}:
            return
        s["reads"] += 1
        s["steps"] += 1
        result = self.g.recover(self.worker, self.op, now)
        if result["phase"] != "VERIFIED":
            if result["phase"] == "VIOLATION":
                self.edge("blocked", "CONFLICT")
            elif s["reads"] < 6:
                self.edge("pending", "UNKNOWN")
            else:
                self.edge("blocked", "UNKNOWN")
            return
        if s["node"] == "recover":
            self.edge("observed", patch=dict(observation=result["phase"]))
        packet = store.one(
            self.g.db,
            "SELECT proof FROM evidence JOIN receipts USING(tenant,operation) WHERE operation=%s AND event=outcome->>'evidence'",
            (self.op,),
        )["proof"]
        proof = authentic(self.ep.evidence, packet)
        require(
            proof["operation"] == self.op
            and proof["claim"] == self.claim
            and proof["complete"]
            and len(proof["ids"]) == 1
            and proof["condition"] == y.digest(self.guard)
            and proof["payloadDigest"] == y.digest(self.payload),
            "PROOF",
        )
        p = self.candidate
        receipt = dict(
            operation=self.op,
            key=p["key"],
            kind=p["kind"],
            payload=p["payload"],
            status="Committed",
            record=proof["ids"][0],
            effectiveAt=instant(proof["at"]),
        )
        self.snap.update(
            receipt=receipt,
            issuer="accounting.core.Ledger",
            evidence=[y.digest(receipt)],
            observed=instant(now),
            instant=instant(now),
            cutoff=instant(now),
        )
        self.snap["history"].update(timely=0 <= proof["at"] < 172800, verified=True)
        require(evaluate(self.snap, True)["decision"]["verdict"] == "ALLOW", "RECEIPT")
        s.update(
            holds=0,
            settlements=1,
            receipt=y.digest(receipt),
            observed=p["kind"] + "_VERIFIED",
        )
        self.edge(
            "proven",
            "CANCELLED" if s.get("cancelled") else s["observed"],
            dict(proof=s["receipt"]),
        )

    def correct(self, observation: y.Data, now: int) -> None:
        """Retain the verified receipt while recording later contradictory evidence."""
        require(self.state["node"] == "report" and "receipt" in self.state, "FINDING")
        proof = authentic(self.ep.evidence, observation)
        require(proof["operation"] == self.op and proof["claim"] == self.claim, "SCOPE")
        result = self.g.observe(self.worker, observation, now)
        require(result.get("phase") == "VIOLATION", "CORRECTION")
        with store.transaction(self.g.db):
            changed = self.g.db.execute(
                """UPDATE runs SET state=state || '{"status":"CONFLICT","correction":"VIOLATION"}'::jsonb
                WHERE tenant=current_user AND id=%s AND state->>'operation'=%s
                AND NOT state ? 'correction'""",
                (self.key, self.op),
            )
            if changed.rowcount:
                store.audit(
                    self.g.db,
                    self.dep.audit,
                    self.worker["body"],
                    "correction:" + self.key,
                    "CONFLICT",
                    dict(operation=self.op, evidence=y.digest(observation)),
                    now,
                )
        self.state.update(status="CONFLICT", correction="VIOLATION")
