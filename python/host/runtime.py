"""Accepted state belongs to PostgreSQL. Coordinators can only deliver opaque intents."""

from contextlib import ExitStack
from .telemetry import Telemetry, segment, step, traced
from typing import Any, Callable
from copy import deepcopy
from functools import lru_cache
from .controller import package_digest
from psycopg.types.json import Jsonb
from yodel import Data, digest, directory, decode
from yodel.registry import fixture
from yodel.simulation import Controller, record
from yodel.world import registry
from . import store
from .adapter import Protected
from .catalog import Catalog
from .policy import envelope
from .policy import require, compose, authenticate, identifier
from .sandbox import Lab, credential

FIELDS = "snap start events snapshots hooks counts state objective now result op selected stage nodes cursor progress refs closed intake signals revision last_progress stopped".split()
ADAPTER = "offers log effects ledger commitments uncertain operation phase label return_id no_send tracked".split()
BUILDS = {"v1": 1, "v2": 2}


def project(obj: Any, fields: list[str]) -> Data:
    return {k: getattr(obj, k) for k in fields}


def freeze(c: Controller) -> Data:
    return dict(
        controller=project(c, FIELDS),
        adapter=project(c.adapter, ADAPTER),
        graph=project(c.graph, ["node", "fields", "path", "sequence"]),
    )


def manifest(c: Controller, build: str) -> Data:
    return dict(
        build=build,
        schema=BUILDS[build],
        program=c.bundle["semanticDigest"],
        lock=c.bundle["lockDigest"],
        graph=digest(c.graph.template),
        fixture=digest([c.script, c.world, c.scenario]),
    )


@lru_cache(maxsize=128)
def initial(
    case: str, variant: str, seed: int, tenant: str, package: str, fixtures: str
) -> Controller:
    # Reuse immutable compilation and the initial pure decision only. The
    # cache key includes the current package and registry, never live authority.
    entry = registry()[case]
    return Controller(entry["name"], entry["variants"][variant], seed, tenant)


class Runtime:
    def __init__(
        self, lab: Lab, build: str = "v1", *, telemetry: Telemetry | None = None
    ):
        self.lab = lab
        self.dep = lab.dep
        self.build = build
        self.telemetry = (
            telemetry if telemetry and telemetry.tenant == self.dep.tenant else None
        )

    def restore(self, row: Data) -> Controller:
        s = row["state"]
        entry = registry()[s["case"]]
        c = deepcopy(
            initial(
                s["case"],
                s["variant"],
                s["seed"],
                self.dep.tenant,
                package_digest(entry["name"]),
                digest(
                    [entry, decode(fixture(directory(entry["name"]), "world.json"))]
                ),
            )
        )
        adapter = Protected(c, self.lab, row["id"])
        adapter.capture = c.adapter.capture
        c.adapter = adapter
        c.inject(s.get("scenario", ""))
        if "controller" in s:
            for obj, part, keys in [
                (c, "controller", FIELDS),
                (adapter, "adapter", ADAPTER),
                (c.graph, "graph", ["node", "fields", "path", "sequence"]),
            ]:
                for key in keys:
                    setattr(obj, key, s[part][key])
            # JSON decoding does not preserve aliasing.
            c.snap["facts"]["Current"]["rows"] = c.snap["candidates"]
        return c

    def enqueue(self, db: store.DB, key: str, seq: int, fence: int, kind: str) -> str:
        ref = digest([self.dep.tenant, key, seq, fence, kind])
        db.execute(
            "INSERT INTO intents(ref,id,seq,fence,kind) VALUES(%s,%s,%s,%s,%s)",
            (ref, key, seq, fence, kind),
        )
        return ref

    def seed_line(self, cat: Catalog, key: str, c: Controller) -> None:
        # Each sealed world has a separate catalog namespace. A caller cannot
        # turn an unresolved mention into a record.
        offer = c.world["offers"][0]
        for kind, ids in [
            ("line", c.script.get("lines", [offer["line"]])),
            ("order", [offer["order"]]),
            ("payment", [offer["payment"]]),
            ("capture", [c.world["capture"]]),
        ]:
            for item in ids:
                entity = f"{key}:{kind}:{item}"
                record = dict(
                    id=entity,
                    name=f"{key}:{kind}",
                    authorized=True,
                    tenant=self.dep.tenant,
                )
                cat.append(
                    envelope(
                        self.dep.issuer,
                        dict(
                            tenant=self.dep.tenant,
                            source="synthetic",
                            entity=entity,
                            version=1,
                            event=entity,
                            kind="create",
                            record=record,
                        ),
                    )
                )

    def observe_reference(self, db: store.DB, key: str, kind: str, value: str) -> None:
        entity = f"{key}:{kind}:{value}"
        record = dict(id=entity, name=kind, authorized=True, tenant=self.dep.tenant)
        cat = Catalog(self.dep, db)
        pos = cat.append(
            envelope(
                self.dep.issuer,
                dict(
                    tenant=self.dep.tenant,
                    source="synthetic",
                    entity=entity,
                    version=1,
                    event=entity,
                    kind="create",
                    record=record,
                ),
            )
        )
        db.execute(
            """INSERT INTO interests(root,revision,entity,subject,dependencies,mode,
            baseline,assessed,highest,captured,confirmed) VALUES(%s,1,%s,false,
            ARRAY['status','authorized','amount'],'monitor',1,1,1,%s,true) ON CONFLICT DO NOTHING""",
            (key, entity, pos),
        )

    def bind_line(
        self, db: store.DB, key: str, c: Controller, token: Data, stage: str
    ) -> None:
        cat = Catalog(self.dep, db)
        chosen = c.intake.get("chosen")
        decision = cat.lookup(
            token,
            key + "." + stage,
            key + ":line",
            c.now,
            choice=key + ":line:" + chosen if chosen else None,
        )
        require((decision["chosen"] is not None) == bool(chosen), "INTAKE")
        c.intake["resolution"] = decision
        if not chosen:
            return
        offer = c.world["offers"][0]
        claims: list[Data] = []
        for kind, value in [
            ("line", chosen),
            ("order", offer["order"]),
            ("payment", offer["payment"]),
            ("capture", c.world["capture"]),
        ]:
            claims.append(
                dict(
                    entity=f"{key}:{kind}:{value}",
                    version=1,
                    subject=kind == "line",
                    mode="continuous",
                    dependencies=[
                        "eligible",
                        "authorized",
                        "destination",
                        "amount",
                        "original",
                        "fee",
                    ],
                )
            )
        cat.register(key, 1, claims, decision["cursor"])
        cat.confirm(key, 1)
        if isinstance(c.adapter, Protected):
            c.adapter.tracked = [x["entity"] for x in claims]

    def start(
        self, key: str, case: str, variant: str, seed: int = 1729, *, scenario: str = ""
    ) -> str:
        identifier(key)
        require(type(seed) is int and 0 <= seed < 2**63, "SEED")
        state = dict(case=case, variant=variant, seed=seed, scenario=scenario)
        c = self.restore(dict(state=state, id=key))
        state.update(freeze(c))
        with store.connect(self.dep.url) as db, store.transaction(db):
            policy = store.policy(db)
            compose(policy).check("submit")
            require(not policy["stops"], "STOPPED")
            if c.name == "returns":
                self.seed_line(Catalog(self.dep, db), key, c)
                self.lab.endpoints.fixture.request(
                    "returnWorld",
                    claim=digest([self.dep.tenant, c.name, key]),
                    events=[c.updates[-1]] if c.script.get("paid") else c.updates,
                    existing=c.selected if c.script.get("existing") else None,
                    delayed=bool(c.script.get("delayed")),
                    paid=bool(c.script.get("paid")),
                )
            db.execute(
                """INSERT INTO runs(id,principal,agent,manifest,state)
                VALUES(%s,%s,%s,%s,%s)""",
                (
                    key,
                    c.snap["principal"],
                    "agent1",
                    Jsonb(manifest(c, self.build)),
                    Jsonb(state),
                ),
            )
            return self.enqueue(db, key, 0, 1, "step")

    @traced("authorize")
    def owner(self, db: store.DB, row: Data, token: Data, right: str) -> Data:
        actor = authenticate(
            self.dep.issuer,
            token,
            self.dep.tenant,
            right,
            row["state"]["controller"]["now"],
        )
        require(
            (actor["principal"], actor["agent"]) == (row["principal"], row["agent"]),
            "SUBJECT",
        )
        policy = store.policy(db)
        compose(policy).check(right)
        require(right == "inspect" or not policy["stops"], "STOPPED")
        return actor

    def advance(self, ref: str, token: Data | None = None) -> str:
        with (
            ExitStack() as stack,
            store.connect(self.dep.url) as db,
            store.transaction(db),
        ):
            intent = store.one(
                db,
                "SELECT * FROM intents WHERE tenant=current_user AND ref=%s AND kind='step'",
                (ref,),
            )
            key = intent["id"]
            row = store.one(
                db,
                "SELECT * FROM runs WHERE tenant=current_user AND id=%s FOR UPDATE",
                (key,),
            )
            if row["status"] != "ACTIVE" or (intent["seq"], intent["fence"]) != (
                row["seq"],
                row["fence"],
            ):
                if self.telemetry:
                    self.telemetry._count("duplicates")
                return row["status"]
            link = stack.enter_context(
                segment(
                    self.telemetry, self.dep.tenant, key, self.build, row["predecessor"]
                )
            )
            s = row["state"]
            if token is None:
                token = credential(self.dep, actor="worker", expires=2000000)
            actor = self.owner(
                db,
                row,
                token,
                "submit",
            )
            c = self.restore(row)
            if self.build not in BUILDS or manifest(c, self.build) != row["manifest"]:
                db.execute(
                    "UPDATE runs SET status='SUSPENDED' WHERE tenant=current_user AND id=%s",
                    (key,),
                )
                return "SUSPENDED"
            stage = c.stage
            if stage in {"choose", "answer"}:
                self.owner(db, row, token, "approve")
            if stage == "recover":
                self.owner(db, row, token, "reconcile")
            if stage == "send":
                for right in ("reserve", "dispatch"):
                    self.owner(db, row, token, right)
                if (
                    isinstance(c.adapter, Protected)
                    and c.adapter.tracked
                    and not Catalog(self.dep, db).ready(key, 1, c.adapter.tracked)
                ):
                    db.execute(
                        "UPDATE runs SET status='SUSPENDED' WHERE tenant=current_user AND id=%s",
                        (key,),
                    )
                    return "SUSPENDED"
            before = len(c.events)
            nodes = len(c.nodes)
            with step("graph"), step("harness"):
                c.step()
            if c.name == "returns" and stage in {"start", "choose"}:
                self.bind_line(db, key, c, token, stage)
            if stage == "label":
                self.observe_reference(db, key, "return", c.refs["merchantReturn"])
                self.observe_reference(db, key, "label", c.refs["label"])
            if len(c.events) > before and "payment" in c.events[-1]:
                for tx in c.events[-1]["payment"]["transactions"]:
                    self.observe_reference(db, key, "transaction", tx)
            if c.stage == "done" and not c.counts["activeHolds"]:
                db.execute(
                    "UPDATE interests SET retired=true WHERE tenant=current_user AND root=%s",
                    (key,),
                )
            seq = row["seq"] + 1
            status = "DONE" if c.stage == "done" else "ACTIVE"
            s.update(freeze(c))
            changed = db.execute(
                """UPDATE runs SET state=%s,seq=%s,status=%s,predecessor=coalesce(%s,predecessor)
                WHERE tenant=current_user AND id=%s AND seq=%s AND fence=%s""",
                (
                    Jsonb(s),
                    seq,
                    status,
                    Jsonb(link) if link else None,
                    key,
                    row["seq"],
                    row["fence"],
                ),
            )
            require(changed.rowcount == 1, "FENCED")
            body = dict(
                actor=actor["actor"],
                manifest=row["manifest"],
                nodes=c.nodes[nodes:],
                events=c.events[before:],
                state=digest(s),
                counts=c.counts,
                operation=s["adapter"]["operation"],
            )
            db.execute(
                "INSERT INTO checkpoints(id,seq,fence,event,body) VALUES(%s,%s,%s,%s,%s)",
                (key, seq, row["fence"], stage, Jsonb(body)),
            )
            store.audit(
                db,
                self.dep.audit,
                actor,
                "run." + key,
                stage,
                dict(seq=seq, proof=digest(body)),
                c.now,
            )
            if len(c.events) > before:
                self.enqueue(db, key, seq, row["fence"], "notice")
            if status == "ACTIVE":
                self.enqueue(db, key, seq, row["fence"], "step")
            return status

    def signal(self, key: str, token: Data, event: str, kind: str, at: int) -> bool:
        identifier(event)
        with store.connect(self.dep.url) as db, store.transaction(db):
            row = store.one(
                db,
                "SELECT * FROM runs WHERE tenant=current_user AND id=%s FOR UPDATE",
                (key,),
            )
            actor = self.owner(db, row, token, "submit")
            prior = row["state"]["controller"]["signals"].get(event)
            if prior is not None:
                require(prior == [kind, at], "EVENT_REUSE")
                return False
            require(
                actor["role"] == "Principal" and row["status"] in {"ACTIVE", "PAUSED"},
                "SIGNAL",
            )
            c = self.restore(row)
            require(
                manifest(c, self.build) == row["manifest"] and at == c.now, "SIGNAL"
            )
            if not c.signal(event, kind, at):
                return False
            state = row["state"]
            state.update(freeze(c))
            seq = row["seq"] + 1
            status = "STOPPED" if c.stage == "done" else row["status"]
            db.execute(
                "UPDATE runs SET seq=%s,status=%s,state=%s WHERE tenant=current_user AND id=%s",
                (seq, status, Jsonb(state), key),
            )
            body = dict(
                actor=actor["actor"],
                event=event,
                at=at,
                revision=c.revision,
                operation=state["adapter"]["operation"],
            )
            db.execute(
                "INSERT INTO checkpoints(id,seq,fence,event,body) VALUES(%s,%s,%s,%s,%s)",
                (key, seq, row["fence"], kind, Jsonb(body)),
            )
            store.audit(
                db,
                self.dep.audit,
                actor,
                "run." + key,
                kind,
                dict(seq=seq, proof=digest(body)),
                at,
            )
            if status == "ACTIVE":
                self.enqueue(db, key, seq, row["fence"], "step")
            return True

    def publish(self, key: str) -> None:
        with (
            ExitStack() as stack,
            store.connect(self.dep.url) as db,
            store.transaction(db),
        ):
            # Suppress obsolete queued progress after an outage. Checkpoints
            # retain every intermediate observation, including corrections.
            row = db.execute(
                """SELECT i.seq,c.body FROM intents i JOIN checkpoints c USING(tenant,id,seq)
                WHERE i.tenant=current_user AND i.id=%s AND i.kind='notice' AND NOT i.published
                ORDER BY i.seq DESC LIMIT 1 FOR UPDATE OF i""",
                (key,),
            ).fetchone()
            if row:
                if self.telemetry:
                    prior = store.one(
                        db,
                        "SELECT predecessor FROM runs WHERE tenant=current_user AND id=%s",
                        (key,),
                    )
                    stack.enter_context(
                        segment(
                            self.telemetry,
                            self.dep.tenant,
                            key,
                            self.build,
                            prior["predecessor"],
                        )
                    )
                    stack.enter_context(step("notify"))
                db.execute(
                    "INSERT INTO notices(id,seq,body) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                    (key, row["seq"], Jsonb(row["body"]["events"][-1])),
                )
                db.execute(
                    "UPDATE intents SET published=true WHERE tenant=current_user AND id=%s AND seq<=%s AND kind='notice' AND NOT published",
                    (key, row["seq"]),
                )

    def inspect(self, key: str, token: Data) -> Data:
        with store.connect(self.dep.url) as db, store.transaction(db):
            row = store.one(
                db, "SELECT * FROM runs WHERE tenant=current_user AND id=%s", (key,)
            )
            actor = self.owner(db, row, token, "inspect")
            store.audit(
                db,
                self.dep.audit,
                actor,
                "access:" + key,
                "INSPECT",
                {},
                row["state"]["controller"]["now"],
            )
            s = row["state"]
            c = s["controller"]
            last = c["events"][-1] if c["events"] else {}
            return dict(
                status=row["status"],
                seq=row["seq"],
                fence=row["fence"],
                manifest=row["manifest"],
                objective=c["objective"],
                revision=c["revision"],
                stop=c["stopped"],
                lastProgress=c["last_progress"],
                references=c["refs"],
                counters=c["counts"],
                owner=row["principal"],
                evidence=c["snap"]["evidence"],
                nextStep=last.get("nextStep"),
                wake=c["stage"],
                deadline=c["snap"]["deadline"],
                remainingLookups=3 - c["counts"]["lookups"],
            )

    def control(self, key: str, token: Data, action: str, expected: int) -> None:
        require(action in {"pause", "resume", "terminate"}, "CONTROL")
        with store.connect(self.dep.url) as db, store.transaction(db):
            row = store.one(
                db,
                "SELECT * FROM runs WHERE tenant=current_user AND id=%s FOR UPDATE",
                (key,),
            )
            actor = self.owner(db, row, token, action)
            require(
                actor["role"] == "Principal"
                and row["seq"] == expected
                and row["status"] == ("PAUSED" if action == "resume" else "ACTIVE"),
                "STALE",
            )
            if action == "terminate":
                require(
                    not row["state"]["controller"]["counts"]["activeHolds"]
                    and not db.execute(
                        """SELECT 1 FROM plans p JOIN operations o
                    ON (p.tenant,p.operation)=(o.tenant,o.id)
                    WHERE p.tenant=current_user AND p.objective=%s
                    AND o.accounting IN ('HELD','PARTIAL')""",
                        (key,),
                    ).fetchone(),
                    "RECONCILE_REQUIRED",
                )
            status = {"pause": "PAUSED", "terminate": "TERMINATED", "resume": "ACTIVE"}[
                action
            ]
            db.execute(
                "UPDATE runs SET status=%s,fence=fence+1,seq=seq+1 WHERE tenant=current_user AND id=%s",
                (status, key),
            )
            db.execute(
                "INSERT INTO checkpoints(id,seq,fence,event,body) VALUES(%s,%s,%s,%s,%s)",
                (
                    key,
                    expected + 1,
                    row["fence"] + 1,
                    action,
                    Jsonb(dict(actor=actor["actor"])),
                ),
            )
            store.audit(
                db,
                self.dep.audit,
                actor,
                "run." + key,
                action,
                dict(seq=expected + 1, fence=row["fence"] + 1, status=status),
                row["state"]["controller"]["now"],
            )
            if action in {"resume", "terminate"}:
                self.enqueue(db, key, expected + 1, row["fence"] + 1, "step")

    def migrate(
        self,
        key: str,
        migration: str,
        target: str,
        expected: int,
        hook: Callable[[str], None] = lambda _: None,
    ) -> None:
        with store.connect(self.dep.url) as db, store.transaction(db):
            row = store.one(
                db,
                "SELECT * FROM runs WHERE tenant=current_user AND id=%s FOR UPDATE",
                (key,),
            )
            prior = db.execute(
                "SELECT target FROM mappings WHERE tenant=current_user AND id=%s AND migration=%s",
                (key, migration),
            ).fetchone()
            if prior:
                require(prior["target"]["build"] == target, "MIGRATION_REUSE")
                return
            require(
                target in BUILDS
                and row["status"] in {"ACTIVE", "SUSPENDED"}
                and row["fence"] == expected,
                "MIGRATION",
            )
            c = self.restore(row)
            old = row["manifest"]
            require(
                manifest(c, old["build"]) == old and old["build"] != target,
                "INCOMPATIBLE",
            )
            # Both supported encodings use the same canonical JSON. Prove the
            # round trip and compare the offline decision before flipping ownership.
            new = manifest(c, target)
            require(freeze(c) == {k: row["state"][k] for k in freeze(c)}, "MAPPING")
            require(
                c.reevaluate("verify" if "receipt" in c.snap else "authorize")[
                    "decision"
                ]
                == c.result["decision"],
                "DECISION",
            )
            db.execute(
                """INSERT INTO mappings(id,migration,prior,target,state_digest,fence)
                     VALUES(%s,%s,%s,%s,%s,%s)""",
                (
                    key,
                    migration,
                    Jsonb(old),
                    Jsonb(new),
                    digest(row["state"]),
                    expected + 1,
                ),
            )
            db.execute(
                "UPDATE runs SET status='ACTIVE',manifest=%s,fence=fence+1,seq=seq+1 WHERE tenant=current_user AND id=%s",
                (Jsonb(new), key),
            )
            db.execute(
                "INSERT INTO checkpoints(id,seq,fence,event,body) VALUES(%s,%s,%s,'migration',%s)",
                (
                    key,
                    row["seq"] + 1,
                    expected + 1,
                    Jsonb(dict(prior=old, target=new, migration=migration)),
                ),
            )
            store.audit(
                db,
                self.dep.audit,
                dict(
                    tenant=self.dep.tenant,
                    principal=row["principal"],
                    agent=row["agent"],
                    actor="migration",
                ),
                "run." + key,
                "migration",
                dict(seq=row["seq"] + 1, prior=old, target=new, fence=expected + 1),
                c.now,
            )
            self.enqueue(db, key, row["seq"] + 1, expected + 1, "step")
            hook("before")
        hook("after")

    def result(self, key: str) -> Data:
        with store.connect(self.dep.url) as db:
            row = store.one(
                db,
                "SELECT * FROM runs WHERE tenant=current_user AND id=%s AND status='DONE'",
                (key,),
            )
            s = row["state"]
            return record(
                self.restore(row),
                s["case"],
                s["variant"],
                s["seed"],
                registry()[s["case"]],
            )

    def pending(self, key: str) -> str | None:
        with store.connect(self.dep.url) as db:
            row = db.execute(
                """SELECT ref FROM runs JOIN intents USING(tenant,id,seq,fence)
                WHERE tenant=current_user AND id=%s AND kind='step' AND status='ACTIVE'""",
                (key,),
            ).fetchone()
            return row["ref"] if row else None
