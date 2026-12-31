"""Wire-level contract using a loopback server and two PostgreSQL tenant logins."""

from dataclasses import replace
from datetime import timedelta
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest
import shutil
from pathlib import Path
import tempfile
from unittest.mock import patch

import psycopg
import yodel as y
from yodel.hosted import Endpoint, Hosted
from yodel.intent import IntentContract, fingerprint
from yodel.policy import stamp
from yodel.runner import utcnow
from test_postgres import Database

PROJECT = y.ROOT / "examples/runner"
ENDPOINT = Endpoint("lab_0", "shop", "example.invalid", "runner.PlaceOrder", "1", True)
SUBJECT = dict(id="P1", type="Purchase", tenant="lab_0", catalog="example")
REQUEST = dict(subject=SUBJECT, item="kettle")


def purchase_intent(actions, completion_cap="80"):
    doc = dict(
        version=1,
        actions={
            action: dict(
                admit=[
                    dict(
                        id="item",
                        left="proposal.item",
                        op="eq",
                        right={"field": "request.item"},
                    ),
                    dict(
                        id="cap", left="proposal.total", op="le", right={"value": "100"}
                    ),
                ],
                complete=[
                    dict(
                        id="item",
                        left="receipt.item",
                        op="eq",
                        right={"field": "request.item"},
                    ),
                    dict(
                        id="cap",
                        left="receipt.charged",
                        op="le",
                        right={"value": completion_cap},
                    ),
                    dict(
                        id="operation",
                        left="receipt.operation",
                        op="eq",
                        right={"field": "operation"},
                    ),
                ],
            )
            for action in actions
        },
    )
    return IntentContract(doc, fingerprint(doc))


class Shop(y.Application):
    def __init__(self):
        self.questions = []
        self.writes = []
        self.reads = []
        self.facts = {}
        self.proof = {}
        self.lost = False
        self.total = "90"
        self.status = 200
        self.lookup_status = 200
        self.truncated = False

    def propose(self, request, facts):
        return facts["Current"]

    def describe(self, proposal):
        return y.canonical(proposal).decode()

    def ask(self, question):
        self.questions.append(question)

    def provider(self, path, headers, data):
        if path == "/v1/facts":
            self.reads.append(data)
            offer = dict(
                intent=data["subject"],
                id="A",
                item="kettle",
                quantity="1",
                total=self.total,
                delivery="3600000",
            )
            return (
                dict(
                    **data,
                    rows=[offer],
                    version=3,
                    observed=stamp(utcnow()),
                    validUntil=stamp(utcnow() + timedelta(minutes=5)),
                    complete=True,
                    issuer="runner.core.Catalog",
                )
                | self.facts
            )
        if path == "/v1/operations":
            self.writes.append((headers, data))
            if self.lost:
                return None
            return dict(status="accepted", operation=headers["Idempotency-Key"])
        headers, offer = self.writes[-1]
        key = headers["Idempotency-Key"]
        assert path == "/v1/operations/" + key
        return (
            dict(
                operation=key,
                status="completed",
                complete=True,
                final=True,
                action=headers["X-Action"],
                issuer="runner.core.Shop",
                payloadDigest=y.digest(offer),
                effects=["one"],
                receipt=dict(
                    operation=key,
                    intent=offer["intent"],
                    item=offer["item"],
                    charged=offer["total"],
                    accepted=True,
                ),
            )
            | self.proof
        )


class HostedTests(Database, unittest.TestCase):
    def setUp(self):
        self.make()
        self.shop = shop = Shop()
        self.access = True
        self.buyer = True

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                data = (
                    y.decode(
                        self.rfile.read(int(self.headers.get("Content-Length", "0")))
                    )
                    if self.command == "POST"
                    else None
                )
                if self.headers["Authorization"] != "Bearer fake-token":
                    self.send_error(401)
                    return
                result = shop.provider(self.path, self.headers, data)
                if result is None:
                    return
                body = (
                    dict(
                        tenant=self.headers["X-Tenant"],
                        account=self.headers["X-Account"],
                        revision=self.headers["X-Revision"],
                    )
                    | result
                )
                data = y.canonical(body)
                self.send_response(
                    shop.lookup_status if self.command == "GET" else shop.status
                )
                self.send_header("Retry-After", "3")
                self.send_header("Content-Length", str(len(data) + int(shop.truncated)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST

            def log_message(self, *args):
                pass

        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Handler))
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def connect(host, timeout):
            self.assertEqual(host, ENDPOINT.host)
            return HTTPConnection(*server.server_address, timeout=timeout)

        self.enterContext(patch("yodel.hosted.HTTPSConnection", connect))
        self.policy = self.enterContext(y.load(PROJECT, strict_arithmetic=True))
        self.deploy()

    def deploy(self, endpoint=ENDPOINT, limit=5, cents=50000, intent=None):
        with psycopg.connect(self.lab.admin) as db:
            db.execute(
                """INSERT INTO yodel.runner_deployments(tenant,module,pin,expires,write_limit,spend_limit_cents)
                VALUES('lab_0','runner.core',%s,now()+interval '1 hour',%s,%s)
                ON CONFLICT (tenant,module) DO UPDATE SET pin=excluded.pin,write_limit=excluded.write_limit,
                spend_limit_cents=excluded.spend_limit_cents""",
                (endpoint.pin(self.policy, intent=intent), limit, cents),
            )

    def host(self, endpoint=ENDPOINT, path=PROJECT, **changes):
        def allowed(person, right, subject):
            if right == "approve:Buyer":
                return person == "ana" and self.buyer
            return person in {"ana", "helper"} and self.access

        args = dict(
            url=self.lab.dep.url,
            pin=endpoint.pin(self.policy),
            token=lambda: "fake-token",
            authenticate=lambda session: session,
            allowed=allowed,
            accept_control=lambda pin, row: True,
            application=self.shop,
        )
        host = Hosted(path, endpoint, **(args | changes))
        self.addCleanup(host.close)
        return host

    def test_preview_is_independently_authorized(self):
        reader = replace(ENDPOINT, writes=False)
        self.deploy(reader)
        host = self.host(reader)
        self.assertEqual(host.preview("ana", REQUEST)[0]["total"], "90")
        with self.assertRaisesRegex(ValueError, "READ_ONLY"):
            host.start("ana", REQUEST, "one")
        with self.assertRaises(PermissionError):
            self.host().start("ana", REQUEST, "two")
        self.assertFalse(self.shop.writes)

    def test_exact_payload_and_one_receipt(self):
        host = self.host()
        key = host.start("ana", REQUEST, "one")
        host.work()
        run = host.inspect("ana", key)
        self.assertEqual(run.status, "DONE", run)
        headers, body = self.shop.writes[0]
        self.assertEqual(headers["Idempotency-Key"], run.operation)
        self.assertEqual(headers["If-Match"], '"3"')
        self.assertEqual(body, run.proposal)
        self.assertEqual(self.shop.reads, [dict(fact="Current", subject=SUBJECT)] * 2)
        self.assertEqual(host.start("ana", REQUEST, "one"), key)
        self.assertFalse(self.host().work())
        self.assertEqual(len(self.shop.writes), 1)

    def test_independent_intent_is_pinned_and_vetoes_final_receipt(self):
        intent = purchase_intent([ENDPOINT.action])
        pin = ENDPOINT.pin(self.policy, intent=intent)
        self.deploy(intent=intent)
        with self.assertRaisesRegex(ValueError, "UNPINNED"):
            self.host(pin=pin)
        worker = self.host(pin=pin, intent=intent)
        key = worker.start("ana", REQUEST, "guarded")
        worker.work()
        run = worker.inspect("ana", key)
        self.assertEqual(run.status, "HANDED_OVER", run)
        self.assertIn("INTENT_RULE_FAILED", [r["code"] for r in run.reasons])
        self.assertEqual(len(self.shop.writes), 1)
        with self.assertRaisesRegex(ValueError, "NOT_PROVEN"):
            worker.reconcile("ana", key)
        self.assertTrue(worker.store.get(key).unresolved)
        self.assertEqual(worker.store.metrics()["held_cents"], 9000)

    def test_contract_rollout_shares_the_prior_spend_limit(self):
        first = self.host()
        first.start("ana", REQUEST, "first")
        first.work()
        self.assertEqual(len(self.shop.writes), 1)
        intent = purchase_intent([ENDPOINT.action], completion_cap="100")
        self.deploy(intent=intent, cents=17999)
        worker = self.host(pin=ENDPOINT.pin(self.policy, intent=intent), intent=intent)
        key = worker.start("ana", dict(REQUEST, subject=dict(SUBJECT, id="P2")), "two")
        with self.assertLogs("yodel.runner"):
            worker.work()
        self.assertIsNone(worker.store.get(key).operation)
        self.assertEqual(worker.store.metrics()["admitted_cents"], 9000)
        self.assertEqual(len(self.shop.writes), 1)

    def test_accepted_lookup_is_not_final_proof(self):
        self.shop.lookup_status = 202
        host = self.host()
        key = host.start("ana", REQUEST, "one")
        with self.assertLogs("yodel.runner"):
            host.work()
        self.assertTrue(host.store.get(key).unresolved)
        self.assertEqual(len(self.shop.writes), 1)
        y.canonical(host.store.metrics())

    def test_truncated_response_cannot_supply_facts(self):
        self.shop.truncated = True
        with self.assertRaisesRegex(ValueError, "RESPONSE_LENGTH"):
            self.host().preview("ana", REQUEST)

    def test_conflicting_charge_requires_handoff_and_fresh_verification(self):
        original = self.shop.provider

        def mismatch(path, headers, data):
            result = original(path, headers, data)
            if "receipt" in result:
                result["receipt"]["charged"] = "99"
            return result

        worker = self.host()
        key = worker.start("ana", REQUEST, "one")
        with patch.object(self.shop, "provider", mismatch):
            worker.work()
            self.assertEqual(worker.inspect("ana", key).status, "HANDED_OVER")
            with self.assertRaisesRegex(ValueError, "NOT_PROVEN"):
                worker.reconcile("ana", key)
        self.assertTrue(worker.store.get(key).unresolved)
        self.assertEqual(self.host().reconcile("ana", key), "DONE")
        self.assertEqual(len(self.shop.writes), 1)

    def test_expired_control_evidence_blocks_a_queued_command(self):
        active = True
        worker = self.host(accept_control=lambda *_: active)
        key = worker.start("ana", REQUEST, "one")
        active = False
        with self.assertLogs("yodel.runner"):
            worker.work()
        self.assertFalse(self.shop.reads + self.shop.writes)
        self.assertIsNone(worker.store.get(key).operation)

    def test_missing_lookup_capability_is_rejected_even_with_a_matching_pin(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "shop"
        shutil.copytree(PROJECT, root)
        path = root / "exports.json"
        exports = y.decode(path.read_bytes())
        exports["connectors"]["Shop"]["requires"].remove("runner.core.OperationLookup")
        path.write_bytes(y.canonical(exports))
        from yodel.project import pins

        (root / "yodel.lock").write_bytes(
            y.canonical(pins(lambda name: (root / name).read_bytes()))
        )
        with y.load(root, strict_arithmetic=True) as policy:
            with self.assertRaisesRegex(ValueError, "HOSTED_MANIFEST"):
                self.host(path=root, pin=ENDPOINT.pin(policy))

    def test_review_checks_roles_and_rechecks_eligibility(self):
        self.shop.total = "120"
        host = self.host()
        key = host.start("ana", REQUEST, "one")
        host.work()
        (q,) = self.shop.questions
        with self.assertRaisesRegex(ValueError, "APPROVAL_ROLE"):
            host.answer("helper", q.id, yes=True)
        host.answer("ana", q.id, yes=True)
        self.buyer = False
        host.work()
        self.assertFalse(self.shop.writes)
        self.assertNotEqual(host.inspect("ana", key).status, "DONE")

    def test_lost_reply_and_late_proof_survive_deactivation(self):
        self.shop.lost = True
        self.shop.lookup_status = 404
        host = self.host()
        key = host.start("ana", REQUEST, "one")
        with self.assertLogs("yodel.runner"):
            host.work()
        self.assertTrue(host.store.get(key).unresolved)
        self.deploy(replace(ENDPOINT, writes=False))
        worker = self.host()
        self.shop.lookup_status = 200
        with psycopg.connect(self.lab.admin) as db:
            db.execute("UPDATE yodel.runner_records SET due='2000-01-01T00:00:00.000Z'")
        worker.work()
        self.assertEqual(worker.inspect("ana", key).status, "DONE")
        self.assertEqual(len(self.shop.writes), 1)

    def test_incomplete_or_wrong_receipt_never_proves_success(self):
        for proof in [
            dict(effects=["a", "b"]),
            dict(final=False),
            dict(complete=False),
            dict(next="page"),
            dict(excluded="false"),
            dict(issuer="other"),
            dict(payloadDigest="wrong"),
            dict(account="other"),
            dict(receipt={}),
        ]:
            with self.subTest(proof=proof):
                self.make()
                self.deploy()
                self.shop.proof = proof
                host = self.host()
                key = host.start("ana", REQUEST, "one")
                host.work()
                self.assertTrue(host.store.get(key).unresolved)
                self.assertEqual(host.store.metrics()["unresolved"], 1)

    def test_block_wrong_tenant_missing_grant_and_unreviewed_activation(self):
        with self.assertRaisesRegex(ValueError, "UNPINNED"):
            self.host(pin="other")
        with self.assertRaisesRegex(ValueError, "CONTROL_UNVERIFIED"):
            self.host(accept_control=lambda *_: False)
        host = self.host()
        with self.assertRaises(PermissionError):
            host.start(
                "ana", dict(REQUEST, subject=dict(SUBJECT, tenant="lab_1")), "one"
            )
        key = host.start("ana", REQUEST, "one")
        self.access = False
        host.work()
        with self.assertRaises(PermissionError):
            host.inspect("ana", key)
        self.assertFalse(self.shop.reads + self.shop.writes)

    def test_invalid_fact_and_exhausted_limit(self):
        host = self.host()
        for changes in [
            dict(complete=False),
            dict(next="page"),
            dict(issuer="unknown"),
            dict(validUntil=stamp(utcnow() - timedelta(minutes=1))),
        ]:
            self.shop.facts = changes
            with self.assertRaises(ValueError):
                host.preview("ana", REQUEST)
        self.shop.facts = dict(observed=stamp(utcnow() - timedelta(hours=2)))
        self.assertFalse(host.preview("ana", REQUEST))
        self.shop.facts = {}
        self.deploy(limit=0)
        key = host.start("ana", REQUEST, "one")
        with self.assertLogs("yodel.runner"):
            host.work()
        self.assertFalse(self.shop.writes)
        self.assertIsNone(host.store.get(key).operation)

    def test_concurrent_workers_share_a_spend_limit(self):
        from concurrent.futures import ThreadPoolExecutor

        self.deploy(cents=17999)
        first, second = self.host(), self.host()
        first.start("ana", REQUEST, "one")
        second.start("ana", dict(REQUEST, subject=dict(SUBJECT, id="P2")), "two")
        with self.assertLogs("yodel.runner"), ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda worker: worker.work(), [first, second]))
        self.assertEqual(len(self.shop.writes), 1)
        self.assertEqual(first.store.metrics()["admitted_cents"], 9000)

    def test_new_terms_after_restart_need_new_consent(self):
        self.shop.total = "120"
        worker = self.host()
        key = worker.start("ana", REQUEST, "one")
        worker.work()
        (q,) = self.shop.questions
        worker.answer("ana", q.id, yes=True)
        self.shop.total = "125"
        fresh = self.host()
        fresh.work()
        self.assertFalse(self.shop.writes)
        self.assertEqual(len(self.shop.questions), 2)
        revised = self.shop.questions[-1]
        self.assertIn("125", revised.text)
        fresh.answer("ana", revised.id, yes=True)
        fresh.work()
        self.assertEqual(fresh.inspect("ana", key).status, "DONE")
        self.assertEqual(self.shop.writes[0][1]["total"], "125")

    def test_ambiguous_refusal_keeps_the_hold(self):
        self.shop.lost = True
        self.shop.proof = dict(status="refused", effects=[], receipt=None)
        worker = self.host()
        key = worker.start("ana", REQUEST, "one")
        with self.assertLogs("yodel.runner"):
            worker.work()
        self.assertTrue(worker.store.get(key).unresolved)
        self.assertEqual(worker.store.metrics()["held_cents"], 9000)
        self.shop.proof["excluded"] = True
        with psycopg.connect(self.lab.admin) as db:
            db.execute("UPDATE yodel.runner_records SET due='2000-01-01T00:00:00.000Z'")
        worker.work()
        self.assertFalse(worker.store.get(key).unresolved)
        self.assertEqual(worker.inspect("ana", key).status, "STOPPED")
        self.assertEqual(len(self.shop.writes), 1)

    def test_throttling_and_safe_errors(self):
        self.shop.status = 429
        host = self.host()
        with self.assertRaisesRegex(ConnectionError, "HTTP_429"):
            host.preview("ana", REQUEST)
        with self.assertRaisesRegex(ConnectionError, "COOLDOWN"):
            host.preview("ana", REQUEST)
        self.assertEqual(len(self.shop.reads), 1)

        def broken():
            raise RuntimeError("fake-secret")

        worker = self.host(token=broken)
        key = worker.start("ana", REQUEST, "one")
        with self.assertLogs("yodel.runner") as logs:
            worker.work()
        self.assertNotIn("fake-secret", str(logs.output))
        self.assertNotIn("fake-secret", str(worker.store.get(key)))
