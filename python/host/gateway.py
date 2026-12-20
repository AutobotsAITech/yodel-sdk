"""One live sender continuation and a separate authenticated reconciliation path."""

from collections.abc import Callable
from decimal import Decimal
import secrets
from psycopg.types.json import Jsonb
from yodel import Data, digest, verify
from yodel.world import instant
from yodel.proof import conclude
from . import store
from .telemetry import traced
from .controller import Host, Deployment, plan, transition, valid, noop
from .phases import OPEN, FINAL
from .policy import Refused, authentic, compose, identifier, require, next_attempt
from .provider import Client

ONE = Decimal(1)


def disposition(body: Data, item: Data) -> str:
    projection = conclude(body["ids"], body["complete"])
    if projection["finding"] == "VIOLATION":
        return "VIOLATION"
    if not body["excluded"]:
        return "OUTCOME_UNKNOWN"
    if item["kind"] == "search":
        if not body["complete"]:
            return "OUTCOME_UNKNOWN"
        require(type(body["receipt"].get("results")) is list, "READ_PROOF")
        return "READ_COMPLETED" if body["accepted"] else "READ_FAILED"
    if body["accepted"] is False:
        if body["ids"]:
            return "VIOLATION"
        return "NO_EFFECT" if body["complete"] else "OUTCOME_UNKNOWN"
    if body["accepted"] is not True:
        return "OUTCOME_UNKNOWN"
    receipt = body["receipt"]
    if body["failed"] and body["complete"] and body["ids"]:
        return "NOT_DELIVERED"
    if not body["complete"]:
        return "DELIVERED" if body["ids"] else "PENDING"
    if len(body["ids"]) != 1:
        return "PENDING"
    if body["condition"] != digest(item["candidate"]) or body["at"] >= item["deadline"]:
        return "VIOLATION"
    if item["kind"] == "returns":
        # This settles only the merchant request. Payment has a separate issuer.
        return (
            "VERIFIED"
            if all(
                receipt.get(k) == item["candidate"][k]
                for k in ("line", "payment", "order", "fee")
            )
            and receipt.get("merchantReturn")
            else "PENDING"
        )
    if item["engine"] is not None:
        snap = dict(
            item["engine"]["snapshot"],
            receipt=receipt,
            evidence=[digest(receipt)],
            observed=instant(body["at"]),
            instant=instant(body["at"]),
            cutoff=instant(body["at"]),
            issuer=item["kind"]
            + ".core."
            + ("Restaurant" if item["kind"] == "dinner" else "Merchant"),
        )
        result = verify(item["kind"], snap)
        if result["decision"]["verdict"] != "ALLOW" or len(body["ids"]) != 1:
            return "PENDING"
    return "VERIFIED"


class Gateway(Host):
    def __init__(
        self,
        dep: Deployment,
        transport: Client,
        reader: Client,
        evidence: bytes,
        hook: Callable[[str], None] = noop,
    ):
        super().__init__(dep)
        self.transport = transport
        self.reader = reader
        self.evidence = evidence
        self.hook = hook

    def pending(self, token: Data, now: int) -> list[str]:
        identity = self.identity(token, "recover", now)
        with store.transaction(self.db):
            compose(store.policy(self.db)).check("recover")
            return [
                r["operation"]
                for r in self.db.execute(
                    """SELECT b.operation FROM outbox b
                JOIN operations o ON (o.tenant,o.id)=(b.tenant,b.operation)
                JOIN plans p ON (p.tenant,p.operation)=(b.tenant,b.operation) JOIN objectives a ON (p.tenant,p.objective)=(a.tenant,a.id)
                WHERE b.tenant=current_user AND kind='dispatch' AND NOT done AND a.principal=%s AND a.agent=%s
                AND (o.next_review IS NULL OR o.next_review<=%s) ORDER BY o.next_review NULLS FIRST,b.operation LIMIT 100""",
                    (identity["principal"], identity["agent"], now),
                )
            ]

    def work(self, token: Data, now: int) -> list[Data]:
        """Poll one bounded batch. An outbox entry conveys no dispatch authority."""
        results = []
        for op in self.pending(token, now):
            try:
                results.append(self.dispatch(token, op, now))
            except (RuntimeError, ValueError) as error:
                # Report the refusal and keep going. The entry stays pending,
                # so a later poll retries it.
                results.append(dict(operation=op, refused=str(error)))
        return results

    def retry_status(self, token: Data, op: str, now: int, latest_arrival: int) -> str:
        """Classify a possible replacement. Never reconstruct a sender or return a grant."""
        actor = self.identity(token, "dispatch", now)
        require(
            actor["role"] == "Gateway"
            and type(latest_arrival) is int
            and latest_arrival >= now,
            "GATEWAY_ONLY",
        )
        with store.transaction(self.db):
            control = store.policy(self.db)
            compose(control).check("dispatch")
            row = plan(self.db, identifier(op))
            self.owner(actor, row)
            item = row["document"]["material"]
            profile = self.dep.contracts[item["kind"]]["profile"]
            valid(self.dep, self.db, row, control, now, used=True)
            attempt = store.one(
                self.db,
                "SELECT * FROM attempts WHERE tenant=current_user AND operation=%s",
                (op,),
            )
            negative = row["phase"] == "NO_EFFECT" and row["sender"] == "EXCLUDED"
            return next_attempt(
                profile,
                authorized=negative or row["phase"] == "OUTCOME_UNKNOWN",
                same_key=bool(attempt["provider_key"])
                and digest(item["payload"]) == attempt["payload_digest"],
                valid_through_arrival=attempt["handoff"] is not None
                and latest_arrival
                < min(
                    attempt["handoff"] + 60, item["deadline"], control["attestedUntil"]
                ),
                sender_excluded=row["sender"] == "EXCLUDED",
                final_absence=negative,
            )

    def invalidate(self, token: Data, op: str, now: int) -> Data:
        actor = self.identity(token, "reserve", now)
        with store.transaction(self.db):
            compose(store.policy(self.db)).check("reserve")
            row = plan(self.db, identifier(op))
            self.owner(actor, row)
            if row["phase"] not in {"REVIEWED", "RESERVED", "ADMITTED"}:
                store.audit(
                    self.db, self.dep.audit, actor, op, "STATE_CONFLICT", {}, now
                )
                return dict(refused="STATE_CONFLICT")
            return self._exclude(row, actor, now, "INVALIDATED")

    def _exclude(self, row: Data, actor: Data, now: int, event: str) -> Data:
        op = row["id"]
        require(
            row["phase"] in ("REVIEWED", "RESERVED", "ADMITTED")
            and row["sender"] in ("NONE", "ARMED"),
            "STATE_CONFLICT",
        )
        admitted = row["phase"] == "ADMITTED"
        if row["phase"] != "REVIEWED":
            store.convert(self.db, op, "release", {}, final=True)
            store.close_claim(self.db, op, None)
        self.db.execute(
            "UPDATE operations SET fence=fence+1 WHERE tenant=current_user AND id=%s",
            (op,),
        )
        self.db.execute(
            "UPDATE outbox SET done=true WHERE tenant=current_user AND operation=%s AND kind='dispatch'",
            (op,),
        )
        return transition(
            self.db,
            op,
            event,
            "NO_EFFECT" if admitted else "RELEASED",
            "EXCLUDED",
            "SETTLED",
            "CLOSED",
            actor,
            self.dep.audit,
            now,
        )

    def _admit(self, actor: Data, op: str, now: int) -> str | None:
        with store.transaction(self.db):
            control = store.policy(self.db)
            row = plan(self.db, op)
            self.owner(actor, row)
            if row["phase"] != "RESERVED":
                return None
            try:
                compose(control).check("dispatch")
                valid(self.dep, self.db, row, control, now, used=True)
                store.recheck(self.db, op)
                grant = store.one(
                    self.db,
                    """UPDATE grants SET used=true WHERE tenant=current_user AND operation=%s
                   AND NOT used AND expires>%s AND fence=%s RETURNING reference""",
                    (op, now, row["fence"]),
                )
            except Refused as error:
                self._exclude(row, actor, now, str(error))
                return None
            sender = secrets.token_hex(32)
            self.db.execute(
                """INSERT INTO attempts(operation,attempt,root,fence,provider_key,payload_digest,admitted,sender_digest)
                VALUES(%s,1,%s,%s,%s,%s,%s,%s)""",
                (
                    op,
                    row["objective"],
                    row["fence"],
                    digest([op, grant["reference"]]),
                    digest(row["document"]["material"]["payload"]),
                    now,
                    digest(sender),
                ),
            )
            self.hook("BeforeAdmissionConversion")
            store.convert(self.db, op, "admit", {"steps": ONE}, final=False)
            item = row["document"]["material"]
            profile = self.dep.contracts[item["kind"]]["profile"]
            if profile in {"Transactional", "Simulation"}:
                self.db.execute(
                    "INSERT INTO local_records(operation,value) VALUES(%s,%s)",
                    (op, Jsonb(item["payload"])),
                )
                store.convert(self.db, op, "commit", {"writes": ONE}, final=True)
                store.close_claim(self.db, op, now + 86400)
                self.db.execute(
                    "INSERT INTO receipts(operation,outcome) VALUES(%s,%s)",
                    (
                        op,
                        Jsonb(
                            dict(phase="COMMITTED", binding=row["document"]["binding"])
                        ),
                    ),
                )
                self.db.execute(
                    "UPDATE outbox SET done=true WHERE tenant=current_user AND operation=%s AND kind='dispatch'",
                    (op,),
                )
                transition(
                    self.db,
                    op,
                    "COMMITTED",
                    "COMMITTED",
                    "NONE",
                    "SETTLED",
                    "CLOSED",
                    actor,
                    self.dep.audit,
                    now,
                )
                self.hook("BeforeLocalCommit")
                return None
            transition(
                self.db,
                op,
                "ADMITTED",
                "ADMITTED",
                "ARMED",
                "PARTIAL",
                "OPEN",
                actor,
                self.dep.audit,
                now,
            )
        self.hook("AfterAdmissionCommit")
        return sender

    def _handoff(self, actor: Data, op: str, now: int, sender: str) -> Data | None:
        with store.transaction(self.db):
            control = store.policy(self.db)
            row = plan(self.db, op)
            if row["phase"] != "ADMITTED" or row["sender"] != "ARMED":
                return None
            try:
                compose(control).check("dispatch")
                valid(self.dep, self.db, row, control, now, used=True)
                store.recheck(self.db, op)
            except Refused as error:
                self._exclude(row, actor, now, str(error))
                return None
            item = row["document"]["material"]
            require(
                set(item["payload"])
                == set(self.dep.contracts[item["kind"]]["permittedFields"]),
                "PAYLOAD",
            )
            marked = self.db.execute(
                """UPDATE attempts SET handoff=%s WHERE tenant=current_user AND operation=%s
              AND fence=%s AND sender_digest=%s AND handoff IS NULL""",
                (now, op, row["fence"], digest(sender)),
            )
            require(marked.rowcount == 1, "SENDER")
            transition(
                self.db,
                op,
                "HANDOFF",
                "TRANSMITTING",
                "POSSIBLE",
                "PARTIAL",
                "OPEN",
                actor,
                self.dep.audit,
                now,
            )
            provider_key = store.one(
                self.db,
                "SELECT provider_key FROM attempts WHERE tenant=current_user AND operation=%s",
                (op,),
            )["provider_key"]
            self.hook("BeforeHandoffCommit")
        self.hook("AfterHandoffCommit")
        return dict(item, providerKey=provider_key)

    @traced("tool")
    def dispatch(self, token: Data, op: str, now: int) -> Data:
        actor = self.identity(token, "dispatch", now)
        require(actor["role"] == "Gateway", "GATEWAY_ONLY")
        # A second delivery must not fence a live owner in the admission/handoff gap.
        key = self.dep.tenant + ":dispatch:" + identifier(op)
        if not store.one(
            self.db,
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) acquired",
            (key,),
        )["acquired"]:
            return self.inspect(token, op, now)
        try:
            return self._dispatch(actor, token, op, now)
        finally:
            if not self.db.closed:
                self.db.execute(
                    "SELECT pg_advisory_unlock(hashtextextended(%s,0))", (key,)
                )

    def _dispatch(self, actor: Data, token: Data, op: str, now: int) -> Data:
        sender = self._admit(actor, op, now)
        if sender is None:
            self.hook("AfterAdmissionOrLocalCommit")
            return self.recover(token, op, now)
        item = self._handoff(actor, op, now, sender)
        if item is None:
            return self.inspect(token, op, now)
        try:
            if item["kind"] == "search":
                response = self.reader.request(
                    "read", operation=op, claim=item["claims"][0], now=now
                )
            else:
                response = self.transport.request(
                    "submit",
                    operation=op,
                    claim=item["claims"][0],
                    expected=digest(item["candidate"]),
                    target=item["target"],
                    providerKey=item["providerKey"],
                    kind=item["kind"],
                    deadline=item["deadline"],
                    now=now,
                    payload=item["payload"],
                    proofOperation=item["engine"]["operation"]
                    if item["engine"]
                    else op,
                )
        except (OSError, ValueError):
            return self.loss(token, op, now)
        self.hook("AfterProviderAcceptance")
        return self.observe(token, response, now)

    def _hold(self, actor: Data, op: str, phase: str, now: int) -> Data:
        anchor = store.one(
            self.db,
            "SELECT handoff FROM attempts WHERE tenant=current_user AND operation=%s",
            (op,),
        )["handoff"]
        due = next((anchor + d for d in (60, 300, 900) if anchor + d > now), now + 900)
        self.db.execute(
            """UPDATE operations SET owner=CASE WHEN %s THEN 'supervisor' ELSE 'reconciler' END,next_review=%s,escalation=coalesce(escalation,%s)
           WHERE tenant=current_user AND id=%s""",
            (now >= anchor + 900, due, anchor + 900, op),
        )
        return transition(
            self.db,
            op,
            phase,
            phase,
            "POSSIBLE",
            "PARTIAL",
            "RECONCILING",
            actor,
            self.dep.audit,
            now,
        )

    def loss(self, token: Data, op: str, now: int) -> Data:
        actor = self.identity(token, "recover", now)
        with store.transaction(self.db):
            compose(store.policy(self.db)).check("recover")
            row = plan(self.db, identifier(op))
            self.owner(actor, row)
            require(row["phase"] in OPEN, "STATE_CONFLICT")
            result = self._hold(
                actor,
                op,
                row["phase"]
                if row["phase"] in {"PENDING", "DELIVERED"}
                else "OUTCOME_UNKNOWN",
                now,
            )
            self.hook("BeforeLossObservationCommit")
            return result

    @traced("reconcile")
    def recover(self, token: Data, op: str, now: int) -> Data:
        actor = self.identity(token, "recover", now)
        with store.transaction(self.db):
            compose(store.policy(self.db)).check("recover")
            row = plan(self.db, identifier(op))
            self.owner(actor, row)
            if row["phase"] == "ADMITTED":
                if not store.one(
                    self.db,
                    "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) acquired",
                    (self.dep.tenant + ":dispatch:" + op,),
                )["acquired"]:
                    return dict(operation=op, phase="ADMITTED")
                return self._exclude(row, actor, now, "FENCED_BEFORE_HANDOFF")
            if row["phase"] == "COMMITTED":
                receipt = store.one(
                    self.db,
                    "SELECT outcome FROM receipts WHERE tenant=current_user AND operation=%s",
                    (op,),
                )
                return dict(operation=op, **receipt["outcome"])
            if (
                row["phase"] in OPEN
                and row["next_review"] is not None
                and now < row["next_review"]
            ):
                return dict(
                    operation=op, phase=row["phase"], nextReview=row["next_review"]
                )
            if row["phase"] in OPEN and row["document"]["material"]["kind"] == "search":
                return self._hold(actor, op, "OUTCOME_UNKNOWN", now)
            if row["phase"] in OPEN:
                remaining = store.one(
                    self.db,
                    """SELECT remaining FROM meter_groups WHERE tenant=current_user
                    AND operation=%s AND owner='tenant' AND meter='reads' FOR UPDATE""",
                    (op,),
                )["remaining"]
                if remaining < 1:
                    return self._hold(
                        actor,
                        op,
                        row["phase"]
                        if row["phase"] in {"PENDING", "DELIVERED"}
                        else "OUTCOME_UNKNOWN",
                        now,
                    )
                store.convert(
                    self.db,
                    op,
                    f"lookup-{remaining}",
                    {"reads": ONE, "steps": ONE},
                    final=False,
                )
                store.audit(
                    self.db,
                    self.dep.audit,
                    actor,
                    op,
                    "LOOKUP",
                    dict(readsLeft=int(remaining) - 1),
                    now,
                )
                claim = row["document"]["material"]["claims"][0]
            else:
                claim = None
        if claim is None:
            return self.inspect(token, op, now)
        try:
            packet = self.reader.request("lookup", operation=op, claim=claim)
        except (OSError, ValueError):
            return self.loss(token, op, now)
        return self.observe(token, packet, now)

    @traced("verify")
    def observe(self, token: Data, packet: Data, now: int) -> Data:
        actor = self.identity(token, "recover", now)
        with store.transaction(self.db):
            compose(store.policy(self.db)).check("recover")
            try:
                body = authentic(self.evidence, packet)
                require(
                    set(body)
                    == set(
                        "tenant issuer audience operation claim complete excluded accepted receipt ids at condition event failed payloadDigest".split()
                    )
                    and body["tenant"] == self.dep.tenant
                    and body["issuer"] == "sandbox-provider"
                    and body["audience"] == "inbox"
                    and type(body["failed"]) is bool
                    and type(body["claim"]) is str
                    and type(body["complete"]) is bool
                    and (not body["complete"] or type(body["accepted"]) is bool)
                    and (
                        body["accepted"] is None
                        or (
                            type(body["at"]) is int
                            and 0 <= body["at"] <= now
                            and type(body["condition"]) is str
                        )
                    )
                    and type(body["excluded"]) is bool
                    and type(body["accepted"]) in (bool, type(None))
                    and type(body["receipt"]) is dict
                    and type(body["ids"]) is list
                    and all(type(i) is str for i in body["ids"])
                    and (
                        body["at"] is None
                        or type(body["at"]) is int
                        and body["at"] <= now
                    )
                    and body["event"]
                    == digest({k: v for k, v in body.items() if k != "event"}),
                    "EVIDENCE",
                )
                op = identifier(body["operation"])
                exists = self.db.execute(
                    "SELECT id FROM operations WHERE tenant=current_user AND id=%s",
                    (op,),
                ).fetchone()
                if exists:
                    row = plan(self.db, op)
                    self.owner(actor, row)
                    item = row["document"]["material"]
                    require(body["claim"] == item["claims"][0], "CLAIM")
                    if body["accepted"] is not None and item["kind"] != "search":
                        require(
                            body["payloadDigest"] == digest(item["payload"]), "PAYLOAD"
                        )
                    # The provider lists every effect on the claim. Effects
                    # already recorded for another operation are not this one's.
                    foreign = {
                        r["effect"]
                        for r in self.db.execute(
                            """SELECT DISTINCT effect FROM evidence WHERE tenant=current_user
                            AND operation<>%s AND effect=ANY(%s)""",
                            (op, body["ids"]),
                        )
                    }
                    own = [i for i in body["ids"] if i not in foreign]
                    phase = disposition(dict(body, ids=own), item)
            except (ValueError, TypeError, KeyError, OverflowError):
                try:
                    rejected = digest(packet)
                except (ValueError, TypeError, OverflowError):
                    rejected = digest("invalid-wire")
                self.db.execute(
                    """INSERT INTO inbox(issuer,event,fingerprint,operation,disposition)
                    VALUES('unknown',%s,%s,'unknown','quarantine') ON CONFLICT DO NOTHING""",
                    (rejected, rejected),
                )
                store.audit(
                    self.db, self.dep.audit, actor, "denials", "QUARANTINE", {}, now
                )
                return {"refused": "QUARANTINE"}
            result = self.db.execute(
                """INSERT INTO inbox(issuer,event,fingerprint,operation,disposition)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (
                    body["issuer"],
                    body["event"],
                    digest(packet),
                    op,
                    "accepted" if exists else "orphan",
                ),
            )
            if not exists:
                store.audit(
                    self.db,
                    self.dep.audit,
                    actor,
                    "orphans",
                    "ORPHAN",
                    dict(operation=op),
                    now,
                )
                return {"refused": "ORPHAN"}
            if not result.rowcount:
                if row["phase"] in OPEN and (row["next_review"] or 0) <= now:
                    return self._hold(actor, op, row["phase"], now)
                return dict(operation=op, phase=row["phase"], duplicate=True)
            if row["phase"] not in OPEN | {
                "VERIFIED",
                "VIOLATION",
                "NO_EFFECT",
                "NOT_DELIVERED",
            }:
                store.audit(
                    self.db,
                    self.dep.audit,
                    actor,
                    op,
                    "STATE_CONFLICT",
                    dict(evidence=body["event"]),
                    now,
                )
                return dict(refused="STATE_CONFLICT")
            self.db.execute(
                """INSERT INTO evidence(issuer,event,operation,effect,proof) VALUES(%s,%s,%s,%s,%s)""",
                (
                    body["issuer"],
                    body["event"],
                    op,
                    next(iter(own), None),
                    Jsonb(packet),
                ),
            )
            previous = self.db.execute(
                "SELECT DISTINCT effect FROM evidence WHERE tenant=current_user AND operation=%s AND effect IS NOT NULL",
                (op,),
            ).fetchall()
            if len(previous) > 1 or (
                previous
                and phase == "NO_EFFECT"
                and row["phase"] in {"VERIFIED", "DELIVERED"}
            ):
                phase = "VIOLATION"
            if row["phase"] in FINAL:
                if phase == "VIOLATION" or (
                    row["phase"] == "NO_EFFECT" and body["accepted"]
                ):
                    return self._incident(actor, op, now)
                store.audit(
                    self.db,
                    self.dep.audit,
                    actor,
                    op,
                    "LATE_EVIDENCE",
                    dict(evidence=body["event"]),
                    now,
                )
                return dict(operation=op, phase=row["phase"])
            if phase in {"READ_COMPLETED", "READ_FAILED"}:
                store.convert(
                    self.db,
                    op,
                    "transfer",
                    {"reads": ONE, "disclosures": ONE},
                    final=False,
                )
            elif body["accepted"] is not None and item["kind"] != "search":
                store.convert(
                    self.db,
                    op,
                    "transmitted",
                    {k: ONE for k in ("contacts", "writes", "disclosures")},
                    final=False,
                )
            if phase == "VIOLATION":
                return self._incident(actor, op, now)
            if phase in OPEN:
                # A weaker observation cannot retract delivery or acknowledgement.
                if row["phase"] == "DELIVERED" or (
                    row["phase"] == "PENDING" and phase == "OUTCOME_UNKNOWN"
                ):
                    phase = row["phase"]
                return self._hold(actor, op, phase, now)
            usage = {
                k: Decimal(v)
                for k, v in item["costs"].items()
                if k not in {"reads", "steps", "contacts", "writes", "disclosures"}
                and (phase == "VERIFIED" or k not in {"spend", "liability"})
            }
            self.hook("BeforeSettlement")
            store.convert(self.db, op, "settle", usage, final=True)
            self.hook("AfterSettlementConversion")
            self.db.execute(
                "INSERT INTO outbox(operation,kind) VALUES(%s,'resolution')", (op,)
            )
            store.close_claim(
                self.db,
                op,
                None
                if phase == "NO_EFFECT"
                else max(
                    now + 1,
                    body["at"]
                    + {
                        "dinner": 14400,
                        "shopping": 7200,
                        "returns": 1209600,
                        "journal": 172800,
                    }.get(item["kind"], 86400),
                ),
            )
            self.db.execute(
                "INSERT INTO receipts(operation,outcome) VALUES(%s,%s)",
                (op, Jsonb(dict(phase=phase, evidence=body["event"]))),
            )
            self.db.execute(
                "UPDATE outbox SET done=true WHERE tenant=current_user AND operation=%s AND kind='dispatch'",
                (op,),
            )
            self.db.execute(
                "UPDATE operations SET owner=NULL,next_review=NULL,escalation=NULL WHERE tenant=current_user AND id=%s",
                (op,),
            )
            return transition(
                self.db,
                op,
                "SETTLED",
                phase,
                "EXCLUDED",
                "SETTLED",
                "CLOSED",
                actor,
                self.dep.audit,
                now,
            )

    def _incident(self, actor: Data, op: str, now: int) -> Data:
        self.db.execute(
            "UPDATE claims SET protection=int8range(lower(protection),NULL) WHERE tenant=current_user AND operation=%s",
            (op,),
        )
        self.db.execute(
            "UPDATE operations SET owner='incident',next_review=%s,escalation=%s WHERE tenant=current_user AND id=%s",
            (now, now, op),
        )
        self.db.execute(
            "INSERT INTO outbox(operation,kind) VALUES(%s,'correction') ON CONFLICT DO NOTHING",
            (op,),
        )
        self.db.execute(
            "UPDATE outbox SET done=true WHERE tenant=current_user AND operation=%s AND kind='dispatch'",
            (op,),
        )
        return transition(
            self.db,
            op,
            "CORRECTION",
            "VIOLATION",
            "EXCLUDED",
            "FROZEN",
            "RECONCILING",
            actor,
            self.dep.audit,
            now,
        )
