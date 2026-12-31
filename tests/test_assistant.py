"""Operate a real compiled plan with PostgreSQL, independent providers and model."""

import unittest
from dataclasses import replace

import psycopg
import yodel as y
from yodel.assistant import Assistant, Deployment
from yodel.connectors import Connector
from yodel.models import Model, Price, Answer, Usage
from yodel.selection import Selector
from test_postgres import Database
from test_hosted import ENDPOINT, REQUEST, Shop, purchase_intent

PROJECT = y.ROOT / "examples/fulfillment"


class Fake:
    def __init__(self):
        self.calls = []
        self.reply = 0

    def bound(self, model, request):
        return 100

    def send(self, model, request, watch):
        self.calls.append(request.view)
        watch(dict(progress=True))
        if self.reply is None:
            raise TimeoutError
        return Answer(self.reply, Usage(100, 2), model.id)


class Assistants(Database, unittest.TestCase):
    def setUp(self):
        self.make()
        with psycopg.connect(self.lab.admin) as db:
            db.execute(
                "TRUNCATE yodel.assistant_plans,yodel.assistant_calls,yodel.assistant_events"
            )
        self.providers = {}
        self.app = Shop()
        self.app.propose = lambda request, facts: [
            p for rows in facts.values() for p in rows
        ]
        self.model = Fake()
        self.allowed = True
        self.buyer = True
        self.stream = []
        self.qualified = True
        self.policy = self.enterContext(y.load(PROJECT, strict_arithmetic=True))
        self.deployment = Deployment(
            "Fulfill",
            tuple(
                Connector(
                    replace(ENDPOINT, action="fulfillment." + act),
                    lambda: "fake",
                    self.factory,
                )
                for act in ("Reserve", "PlaceOrder", "Release")
            ),
            {
                "Current": "fulfillment.PlaceOrder",
                "Stock": "fulfillment.Reserve",
                "Reversal": "fulfillment.Release",
            },
            Selector(
                Model("example", Price("1", "2"), self.model), "Choose", 2000, 10000
            ),
            "test",
        )
        self.deploy()

    def factory(self, endpoint, token):
        shop = self.providers.setdefault(endpoint.action, Shop())
        fixture = self

        class Wire:
            def request(self, path, *, body=None, headers=None):
                result = shop.provider("/v1/" + path, headers, body)
                if result is None:
                    raise TimeoutError
                if path == "facts":
                    result["rows"][0]["id"] = (
                        "same"
                        if getattr(fixture, "same_operation", False)
                        else body["fact"]
                    )
                if "issuer" in result:
                    result["issuer"] = result["issuer"].replace(
                        "runner.", "fulfillment."
                    )
                return (
                    dict(
                        tenant=endpoint.tenant,
                        account=endpoint.account,
                        revision=endpoint.revision,
                    )
                    | result
                )

        client = Wire()
        client.endpoint = endpoint
        return client

    def deploy(self):
        self.pin = self.deployment.pin(self.policy)
        with psycopg.connect(self.lab.admin) as db:
            db.execute(
                """INSERT INTO yodel.runner_deployments(tenant,module,pin,expires,write_limit,spend_limit_cents)
             VALUES ('lab_0','fulfillment.core',%s,now()+interval '1 hour',10,50000)
             ON CONFLICT(tenant,module) DO UPDATE SET pin=excluded.pin""",
                (self.pin,),
            )

    def host(self, **options):
        host = Assistant(
            PROJECT,
            self.deployment,
            url=self.lab.dep.url,
            pin=self.pin,
            authenticate=lambda s: s,
            allowed=lambda who, right, subject: self.allowed
            and who in {"ana", "principal"}
            and (right != "approve:Buyer" or self.buyer),
            accept_control=lambda pin, row: row["property"] != "qualification"
            or self.qualified,
            application=self.app,
            watch=self.stream.append,
            **options,
        )
        self.addCleanup(host.close)
        return host

    def begin(self, host):
        id = host.start("ana", REQUEST, "one")
        review = host.inspect_plan("ana", id)
        self.assertEqual(review["status"], "REVIEW", review)
        host.decide("ana", id, review["fingerprint"], yes=True)
        return id

    def test_resume(self):
        host = self.host()
        id = self.begin(host)
        self.assertEqual(len(self.model.calls), 2)
        self.assertEqual(host.start("ana", REQUEST, "one"), id)
        self.assertEqual(len(self.stream), 2)
        self.assertEqual(
            self.model.calls[0],
            {"options": [dict(item="kettle", total="90")], "request": {}},
        )
        host.work()
        host = self.host()
        for _ in range(5):
            host.work()
        view = host.inspect_plan("ana", id)
        self.assertEqual(view["status"], "DONE", view)
        self.assertEqual(
            [
                len(self.providers["fulfillment." + a].writes)
                for a in ("Reserve", "PlaceOrder", "Release")
            ],
            [1, 1, 0],
        )

    def test_plan_cannot_complete_or_advance_on_an_independent_proof_veto(self):
        intent = purchase_intent(
            ["fulfillment." + a for a in ("Reserve", "PlaceOrder", "Release")]
        )
        before = self.pin
        self.deployment = replace(self.deployment, intent=intent)
        self.deploy()
        self.assertNotEqual(self.pin, before)
        self.assertTrue(
            any(r["property"] == "intentContract" for r in self.deployment.controls())
        )
        host = self.host()
        id = self.begin(host)
        for _ in range(5):
            host.work()
        self.assertNotEqual(host.inspect_plan("ana", id)["status"], "DONE")
        state = host.store.load(id)["state"]
        self.assertEqual(len(state["runs"]), 1)
        child = host.inspect("ana", next(iter(state["runs"].values())))
        self.assertEqual(child.status, "HANDED_OVER")
        self.assertIn("INTENT_RULE_FAILED", [r["code"] for r in child.reasons])
        self.assertEqual(len(self.providers["fulfillment.Reserve"].writes), 1)
        self.assertEqual(len(self.providers["fulfillment.PlaceOrder"].writes), 0)

    def test_unknown_does_not_repeat(self):
        self.model.reply = None
        for _ in range(2):
            host = self.host()
            with self.assertRaisesRegex(ValueError, "MODEL_UNKNOWN"):
                host.start("ana", REQUEST, "same")
        self.assertEqual(len(self.model.calls), 1)
        self.assertEqual(host.store.metrics()["uncertain_calls"], 1)
        self.assertFalse(host.work())

    def test_no_implicit_fallback(self):
        host = self.host()
        for i, bad in enumerate([True, -1, 1, {"action": "Release"}]):
            self.model.reply = bad
            with self.assertRaisesRegex(ValueError, "MODEL_INVALID"):
                host.start("ana", REQUEST, str(i))
        self.assertFalse(host.work())
        self.assertEqual(host.store.metrics()["invalid_calls"], 4)

    def test_scope_and_review(self):
        host = self.host()
        with self.assertRaises(PermissionError):
            host.start(
                "ana",
                REQUEST | dict(subject=REQUEST["subject"] | dict(tenant="lab_1")),
                "one",
            )
        with self.assertRaises(PermissionError):
            host.start("stranger", REQUEST, "one")
        self.qualified = False
        with self.assertRaisesRegex(ValueError, "UNQUALIFIED"):
            host.start("ana", REQUEST, "one")
        self.assertFalse(self.model.calls)
        self.qualified = True
        id = host.start("ana", REQUEST, "one")
        with self.assertRaisesRegex(ValueError, "STALE_REVIEW"):
            host.decide("ana", id, "other", yes=True)
        with self.assertRaisesRegex(ValueError, "KEY_REUSED"):
            host.start("ana", REQUEST | dict(item="changed"), "one")
        host.decide("ana", id, host.inspect_plan("ana", id)["fingerprint"], yes=False)
        self.assertFalse(host.work())
        self.assertEqual(host.inspect_plan("ana", id)["status"], "DECLINED")
        with psycopg.connect(self.other.dep.url) as db:
            for table in ("assistant_plans", "assistant_calls", "assistant_events"):
                self.assertFalse(db.execute(f"SELECT * FROM yodel.{table}").fetchall())

    def test_budget_is_joint(self):
        host = self.host()
        self.providers["fulfillment.Reserve"].total = "200"
        self.providers["fulfillment.PlaceOrder"].total = "200"
        id = host.start("ana", REQUEST, "one")
        self.assertEqual(host.inspect_plan("ana", id)["status"], "BLOCKED")
        self.assertFalse(host.work())

    def test_model_charge_denied_before_send(self):
        self.deployment = replace(
            self.deployment, selector=replace(self.deployment.selector, micros=1)
        )
        self.deploy()
        with self.assertRaisesRegex(ValueError, "MODEL_REFUSED"):
            self.host().start("ana", REQUEST, "one")
        self.assertFalse(self.model.calls)

    def test_uncertain_effect_stalls_successors_and_undo(self):
        host = self.host()
        reserve = self.providers["fulfillment.Reserve"]
        reserve.proof["final"] = False
        reserve.lost = True
        id = self.begin(host)
        host.work()
        self.host().work()
        self.assertEqual(host.inspect_plan("ana", id)["steps"]["order"], "WAITING")
        self.assertEqual(host.store.metrics()["unresolved"], 1)
        self.assertEqual(
            [
                len(self.providers["fulfillment." + a].writes)
                for a in ("Reserve", "PlaceOrder", "Release")
            ],
            [1, 0, 0],
        )

    def test_compensation_requires_separate_consent(self):
        host = self.host()
        id = self.begin(host)
        host.work()
        host.stop("ana", id)
        for _ in range(3):
            host.work()
        release = self.providers["fulfillment.Release"]
        self.assertFalse(release.writes)
        host.answer("ana", self.app.questions[-1].id, yes=True)
        for _ in range(3):
            host.work()
        self.assertEqual(host.inspect_plan("ana", id)["status"], "UNDONE")
        self.assertEqual(len(release.writes), 1)
        self.assertFalse(self.providers["fulfillment.PlaceOrder"].writes)

    def test_revoked_before_first_action(self):
        host = self.host()
        id = self.begin(host)
        host.stop("ana", id)
        host.work()
        self.assertFalse(any(p.writes for p in self.providers.values()))

    def test_two_workers_share_one_operation_per_step(self):
        from concurrent.futures import ThreadPoolExecutor
        from host.telemetry import Telemetry
        from yodel.worker import tick

        spans = []
        telemetry = Telemetry("lab_0", b"t" * 32, spans.append)
        self.addCleanup(telemetry.close)
        workers = [self.host(telemetry=telemetry) for i in range(2)]
        workers[0].ready()
        id = self.begin(workers[0])
        with ThreadPoolExecutor(max_workers=2) as pool:
            for _ in range(5):
                jobs = [pool.submit(tick, w, alert_seconds=60) for w in workers]
                for job in jobs:
                    job.result()
        self.assertEqual(workers[0].inspect_plan("ana", id)["status"], "DONE")
        self.assertEqual(sum(len(p.writes) for p in self.providers.values()), 2)
        telemetry.close()
        self.assertTrue(spans)
        self.assertNotIn(b"kettle", b"".join(spans))
        with psycopg.connect(self.lab.dep.url) as db:
            self.assertEqual(
                db.execute(
                    "SELECT status FROM yodel.assistant_events WHERE id=%s ORDER BY version DESC LIMIT 1",
                    (id,),
                ).fetchone(),
                ("DONE",),
            )
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                db.execute("UPDATE yodel.assistant_events SET status='forged'")

    def test_changed_offer_cannot_replace_approved_offer(self):
        host = self.host()
        self.begin(host)
        self.providers["fulfillment.Reserve"].total = "91"
        host.work()
        self.assertFalse(any(p.writes for p in self.providers.values()))

    def test_recovery_only_after_evidence_expiry(self):
        host = self.host()
        self.providers["fulfillment.Reserve"].proof["receipt"] = {"operation": "wrong"}
        id = self.begin(host)
        host.work()
        run = host.inspect_plan("ana", id)["runs"]["do.reserve"]
        self.assertTrue(host.store.get(run).unresolved)
        self.qualified = False
        recovery = self.host(recovery_only=True)
        with self.assertRaisesRegex(ValueError, "RECOVERY_ONLY"):
            recovery.start("ana", REQUEST, "new")
        self.providers["fulfillment.Reserve"].proof.clear()
        with psycopg.connect(self.lab.dep.url) as db:
            db.execute(
                """UPDATE yodel.runner_records SET due='2000-01-01T00:00:00.000Z'
                WHERE id=%s""",
                (run,),
            )
        recovery.work()
        self.assertEqual(recovery.inspect("ana", run).status, "DONE")
        self.assertFalse(self.providers["fulfillment.PlaceOrder"].writes)
        self.assertEqual(len(self.providers["fulfillment.Reserve"].writes), 1)

    def test_review_requirements_and_pin_drift(self):
        report = self.deployment.review(PROJECT)
        self.assertEqual(report["pin"], self.pin)
        properties = {r["property"] for r in report["controls"]}
        self.assertTrue(
            {
                "integration",
                "load",
                "security",
                "modelQuality",
                "qualification",
                "recovery",
            }
            <= properties
        )
        self.deployment = replace(self.deployment, build="unreviewed")
        with self.assertRaisesRegex(ValueError, "UNPINNED"):
            self.host()

    def test_provider_cannot_return_another_account(self):
        host = self.host()
        self.providers["fulfillment.Reserve"].facts["account"] = "other"
        with self.assertRaisesRegex(ValueError, "PROVIDER_SCOPE"):
            host.start("ana", REQUEST, "one")
        self.assertFalse(self.model.calls)

    def test_same_operation_across_actions_refused_in_preflight(self):
        host = self.host()
        self.same_operation = True
        id = host.start("ana", REQUEST, "one")
        view = host.inspect_plan("ana", id)
        self.assertEqual(view["status"], "BLOCKED")
        self.assertIn(
            ["fulfillment.PlaceOrder", "OPERATION_CONFLICT"],
            view["preflight"]["reasons"],
        )
        self.assertFalse(host.work())

    def test_claude_stream_and_cost_settlement(self):
        from test_claude import Adapter, stream

        server, claude = Adapter.serve(self, stream(0), stream(0))
        model = Model("small", Price("1", "5"), claude)
        self.deployment = replace(
            self.deployment, selector=Selector(model, "Choose", 8000, 50000)
        )
        self.deploy()
        host = self.host()
        id = self.begin(host)
        self.assertEqual(len(server.asked), 2)
        for _, body in server.asked:
            self.assertEqual([t["name"] for t in body["tools"]], ["reply"])
            self.assertNotIn("lab_0", str(body))
        self.assertEqual(len(self.stream), 4)
        self.assertEqual(host.store.metrics()["reserved_or_spent_micros"], 700)
        self.assertEqual(host.start("ana", REQUEST, "one"), id)
        self.assertEqual(len(server.asked), 2)

    def test_no_delegation_without_grant(self):
        host = self.host()
        with self.assertRaisesRegex(ValueError, "NO_AUTHORITY"):
            host.start("ana", REQUEST, "delegate", principal="principal")
        self.assertFalse(self.model.calls)

    def test_expired_gate_prevents_queued_admission(self):
        host = self.host()
        self.begin(host)
        self.qualified = False
        with self.assertLogs("yodel.assistant"):
            host.work()
        self.assertFalse(any(p.writes for p in self.providers.values()))

    def test_missing_row_security_blocks_service(self):
        host = self.host()
        with psycopg.connect(self.lab.admin, autocommit=True) as db:
            db.execute("ALTER TABLE yodel.assistant_plans DISABLE ROW LEVEL SECURITY")
            try:
                with self.assertRaisesRegex(PermissionError, "ASSISTANT_TENANT"):
                    host.ready()
            finally:
                db.execute(
                    "ALTER TABLE yodel.assistant_plans ENABLE ROW LEVEL SECURITY"
                )

    def test_monitor_loses_terms_and_child_access_when_role_removed(self):
        host = self.host()
        id = self.begin(host)
        host.work()
        review = host.inspect_plan("ana", id)
        self.assertIn("total", review["terms"]["reserve"]["proposal"])
        self.buyer = False
        progress = host.inspect_plan("ana", id)
        self.assertEqual(set(progress), {"status", "steps", "runs"})
        with self.assertRaisesRegex(PermissionError, "REVIEWER"):
            host.inspect("ana", progress["runs"]["do.reserve"])

    def test_unproven_settlement_does_not_trigger_release(self):
        host = self.host()
        id = self.begin(host)
        host.work()
        host.work()
        self.providers["fulfillment.PlaceOrder"].proof["receipt"] = {
            "operation": "wrong"
        }
        host.work()
        child = host.inspect_plan("ana", id)["runs"]["do.order"]
        # Simulate an operator closing the order without proof after handover.
        with psycopg.connect(self.lab.dep.url) as db:
            db.execute(
                """UPDATE yodel.runner_records SET due=NULL, unresolved=false,
                state=jsonb_set(state,'{result}','"SETTLED"') WHERE id=%s""",
                (child,),
            )
        with self.assertLogs("yodel.assistant", level="ERROR"):
            host.work()
            host.work()
        review = host.inspect_plan("ana", id)
        self.assertEqual(review["status"], "OPEN")
        self.assertNotIn("undo.reserve", review["runs"])
        self.assertFalse(self.app.questions)
