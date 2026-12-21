"""Two-worker admission schedules and independently observable conditional effects."""

from copy import deepcopy
from decimal import Decimal
from dataclasses import replace
from pathlib import Path
import shutil
import tempfile
import threading
import time
from unittest import mock
from gateway_cases import CTX, LabCase, command
from host import controller, store
from host.controller import Host
from host.gateway import Gateway
from host.policy import defaults, compose, envelope, Refused, next_attempt, retry_at
from host.sandbox import credential, template
from yodel import decode, digest, directory, inputs, ROOT
from yodel.registry import fixture


def compete(dep, cmd, side, gate, first, done, results):
    h = Host(dep)
    try:
        gate.wait(15)
        if first is not None and first != side and not done.wait(10):
            raise TimeoutError()
        result = h.enforce(credential(dep, actor=f"worker{side}"), cmd, 2)
        results.put((side, result))
        if first == side:
            done.set()
    finally:
        h.close()


class Checkout(LabCase):
    def race(self, pair, first=None, wins=1):
        gate = CTX.Barrier(2)
        done = CTX.Event()
        queue = CTX.Queue()
        workers = [
            CTX.Process(target=compete, args=(self.dep, c, i, gate, first, done, queue))
            for i, c in enumerate(pair)
        ]
        for p in workers:
            p.start()
        for p in workers:
            p.join(25)
            if p.is_alive():
                p.kill()
                p.join()
            self.assertEqual(p.exitcode, 0)
        results = dict(queue.get(timeout=2) for _ in workers)
        queue.close()
        self.stages.append(dict(first=first, results=[results[0], results[1]]))
        winners = [i for i in range(2) if results[i].get("phase") == "RESERVED"]
        self.assertEqual(len(winners), wins)
        if first is not None:
            self.assertEqual(winners, [first])
        for i in winners:
            op = pair[i]["operation"]
            self.assertEqual(self.g.dispatch(self.gateway, op, 3)["phase"], "VERIFIED")
        for i in set(range(2)) - set(winners):
            if pair[0] != pair[1]:
                self.assertFalse(
                    store.one(
                        self.db,
                        "SELECT used FROM approvals WHERE operation=%s",
                        (pair[i]["operation"],),
                    )["used"]
                )
        return results

    def test_BUY01_BUY03_DIN05_P04_V03_A09_A48_racing_orders_win_each_claim_once(self):
        def pair(alias, kind="market", amount=0, independent=False):
            return [
                self.prepare(
                    alias + str(i),
                    kind,
                    amount,
                    business=None if independent else alias,
                    channel=("email", "portal")[i],
                    alternate=bool(i) and kind in {"shopping", "dinner"},
                )[1]
                for i in range(2)
            ]

        self.race(pair("P17", "shopping", 25001))
        self.assertEqual(len(self.lab.history()["payments"]), 1)
        self.assertEqual(self.lab.history()["payments"][0]["amount"], "250.01")
        self.race(pair("DIN05", "dinner", 2501))
        for i in range(2):
            self.race(pair("channel" + str(i)), first=i)
        self.race(pair("independent", independent=True), wins=2)
        _, same = self.prepare("slot", "market")
        self.race([same, same])
        store.configure_budget(self.db, "tenant", "contacts", "8")
        results = self.race(pair("last", independent=True))
        self.assertIn(
            "BUDGET_EXHAUSTED tenant.contacts",
            [v.get("refused") for v in results.values()],
        )
        self.assertEqual(len(self.lab.history()["effects"]), 8)
        self.assertEqual(self.meter("contacts"), dict(used=8, held=0))
        for table in ("attempts", "receipts"):
            self.assertEqual(
                store.one(self.db, f"SELECT count(*) n FROM {table}")["n"], 8
            )

    def test_A04_A06_A10_A12_A28_BUY05_changed_terms_release_the_stale_order(self):
        for name, kind, changes in [
            ("recipient", "market", dict(recipient="changed")),
            ("withdraw", "market", dict(eligible=False)),
            ("listing", "market", dict(version="2")),
            ("price", "shopping", dict(total="299.99")),
            ("slot", "dinner", dict(fee="75")),
        ]:
            cents = {"market": 0, "dinner": 2501, "shopping": 25001}[kind]
            claim, op = self.reserve(name, kind, cents)
            old = template(self.dep.tenant, kind, cents)
            self.lab.publish(
                name, kind, cents, candidate=dict(old["candidate"], **changes)
            )
            self.assertEqual(self.g.dispatch(self.gateway, op, 4)["phase"], "RELEASED")
        _, cmd = self.prepare("content", "market")
        self.lab.publish("content", "market", payload={"reference": "changed"})
        self.assertEqual(
            self.g.enforce(self.token, cmd, 3), dict(refused="STALE_REVIEW")
        )
        _, op = self.reserve("queued", "market")
        policy = defaults()
        policy["scopes"]["action"]["deny"] = ["dispatch"]
        self.lab.control(policy)
        self.assertEqual(self.g.dispatch(self.gateway, op, 4)["phase"], "RELEASED")
        self.assertEqual(store.one(self.db, "SELECT count(*) n FROM controls")["n"], 2)
        self.assertFalse(self.lab.history()["calls"])

    def test_A26_A39_A45_P01_P02_strictest_policy_layer_and_all_roles_apply(self):
        policy = defaults()
        layers = policy["scopes"]
        layers["platform"]["deny"] = ["dispatch"]
        layers["organization"]["roles"] = ["Manager"]
        layers["tenant"]["caps"] = {"contacts": "1"}
        layers["objective"]["caps"] = {"contacts": "2"}
        p = compose(policy)
        self.assertIn("dispatch", p.deny)
        self.assertIn("Manager", p.roles)
        with self.assertRaisesRegex(Refused, "RELAXES.tenant.contacts"):
            p.check("reserve")
        del layers["principal"]
        self.lab.control(policy)
        self.assertIn(
            "MISSING", self.g.submit(self.token, command("absent"), 0)["refused"]
        )
        policy = defaults()
        layers = policy["scopes"]
        layers["objective"]["caps"] = {"contacts": "2"}
        layers["action"]["caps"] = {"contacts": "0"}
        self.lab.control(policy)
        _, cmd = self.prepare("limited", "market")
        self.assertIn("action", self.g.enforce(self.token, cmd, 3)["refused"])
        policy = defaults()
        for s in ("tenant", "organization"):
            policy["scopes"][s]["roles"] = ["Manager"]
        self.lab.control(policy)
        self.lab.publish("multi", "market")
        saved = self.g.submit(self.token, command("multi"), 0)
        self.assertEqual(saved["roles"], ["Manager", "Principal"])
        op = saved["operation"]
        approval = dict(id="approve", operation=op, expected=1, review=saved["review"])
        self.assertEqual(
            self.g.approve(self.token, dict(approval, id="bad", review="obsolete"), 1)[
                "refused"
            ],
            "APPROVAL_MISMATCH",
        )
        self.g.approve(self.token, approval, 1)
        self.assertEqual(
            self.g.enforce(self.token, dict(id="early", operation=op, expected=2), 2)[
                "refused"
            ],
            "APPROVAL_REQUIRED",
        )
        self.g.approve(
            credential(self.dep, role="Manager"), dict(approval, expected=2), 1790
        )
        self.assertEqual(
            self.g.enforce(
                self.token, dict(id="right", operation=op, expected=3), 1799
            )["phase"],
            "RESERVED",
        )
        self.assertEqual(self.g.dispatch(self.gateway, op, 1801)["phase"], "RELEASED")
        self.assertFalse(self.lab.history()["calls"])

    def test_A05_A47_A56_A59_exhausted_budgets_refuse_new_reservations(self):
        store.configure_budget(self.db, "tenant", "contacts", "0")
        _, cmd = self.prepare("no", "market")
        self.assertIn("contacts", self.g.enforce(self.token, cmd, 2)["refused"])
        store.configure_budget(self.db, "tenant", "contacts", "20")
        store.configure_budget(self.db, "tenant", "reads", "10")
        # Four successful actions each consume two independently reserved reads.
        for i in range(4):
            claim, op = self.reserve("read" + str(i), "market")
            self.fault(claim, "drop")
            self.g.dispatch(self.gateway, op, 3)
            self.g.recover(self.gateway, op, 63)
            self.fault(claim, "clear")
            self.g.recover(self.gateway, op, 303)
        self.assertEqual(self.meter("reads"), dict(used=8, held=0))
        claim, op = self.reserve("at8", "market")
        self.assertEqual(self.meter("reads"), dict(used=8, held=2))
        self.fault(claim, "drop")
        self.g.dispatch(self.gateway, op, 3)
        self.fault(claim, "clear")
        self.g.recover(self.gateway, op, 63)
        _, cmd = self.prepare("at9", "market")
        self.assertIn("reads", self.g.enforce(self.token, cmd, 3)["refused"])
        store.configure_budget(self.db, "tenant", "reads", "20")
        _, op = self.reserve("lower", "market")
        store.configure_budget(self.db, "tenant", "reads", "8")
        self.assertEqual(self.meter("reads"), dict(used=9, held=2))
        self.assertEqual(self.g.dispatch(self.gateway, op, 3)["phase"], "RELEASED")
        self.assertEqual(self.meter("reads"), dict(used=9, held=0))
        store.configure_budget(self.db, "tenant", "reads", "20")
        store.configure_budget(self.db, "tenant", "inference", "0.40")
        item = template(self.dep.tenant, "market")

        def proposal(key, amount):
            return self.prepare(
                key,
                "market",
                costs=dict(item["costs"], inference=amount),
                limits=dict(item["limits"], inference="1.30"),
            )[1]

        self.assertIn(
            "tenant.inference",
            self.g.enforce(self.token, proposal("big", "0.55"), 3)["refused"],
        )
        cmd = proposal("small", "0.005")
        self.assertEqual(self.g.enforce(self.token, cmd, 3)["phase"], "RESERVED")
        for _ in range(2):
            with store.transaction(self.db):
                store.convert(
                    self.db,
                    cmd["operation"],
                    "token-bill",
                    {"inference": Decimal("0.004999")},
                    final=False,
                )
                store.convert(
                    self.db,
                    cmd["operation"],
                    "adjustment",
                    {"inference": Decimal("0.400001")},
                    final=False,
                )
        self.assertEqual(self.meter("inference"), dict(used=Decimal("0.405"), held=0))
        self.assertEqual(self.meter("spend"), dict(used=0, held=0))
        self.assertIn(
            "tenant.inference",
            self.g.enforce(self.token, proposal("over", "0.001"), 4)["refused"],
        )

    def test_A36_P03_P05_V06_stops_and_invalid_manifests_prevent_dispatch(self):
        for i, stop in enumerate(
            [
                "global",
                "tenant",
                "provider",
                "skill",
                "consent",
                "entitlement",
                "lease",
                "subscription",
                "paused",
                "merge",
            ]
        ):
            self.lab.control(defaults())
            _, op = self.reserve("stop" + str(i), "market")
            self.lab.control(dict(defaults(), stops=[stop]))
            if stop in {"consent", "entitlement", "subscription"}:
                with self.assertRaisesRegex(Refused, "DENY inspect"):
                    self.g.dispatch(self.gateway, op, 4)
                self.assertEqual(
                    store.one(
                        self.db, "SELECT phase FROM operations WHERE id=%s", (op,)
                    )["phase"],
                    "RELEASED",
                )
            else:
                self.assertEqual(
                    self.g.dispatch(self.gateway, op, 4)["phase"], "RELEASED"
                )
        self.lab.control(defaults())
        _, op = self.reserve("revoked", "market")
        self.db.execute("UPDATE approvals SET revoked=true WHERE operation=%s", (op,))
        self.assertEqual(self.g.dispatch(self.gateway, op, 4)["phase"], "RELEASED")
        for change in [
            dict(effect=["read"]),
            dict(permittedFields=[]),
            dict(requires=["Unapproved"]),
            dict(implementation="alternate"),
        ]:
            installed = deepcopy(self.dep.installed)
            installed["shopping"].update(change)
            h = Host(replace(self.dep, installed=installed))
            self.addCleanup(h.close)
            with self.assertRaisesRegex(Refused, "MANIFEST"):
                h.activate(self.token, "shopping", 0)
        with self.assertRaisesRegex(Refused, "UNREGISTERED"):
            self.g.activate(self.token, "alternate", 1)
        binding = self.dep.installed["shopping"]
        saved = binding.pop("proof")
        self.assertFalse(self.g.activate(self.token, "shopping", 0)["eligible"])
        binding["proof"] = saved
        _, op = self.reserve("expired", "shopping")
        self.stages.append(self.g.activate(self.token, "shopping", 0))
        for proof in saved.values():
            proof["expires"] = 3
        self.stages.append(self.g.activate(self.token, "shopping", 4))
        self.assertFalse(self.stages[-1]["eligibleForLiveChecks"])
        self.assertTrue(self.g.activate(self.token, "dinner", 4)["eligible"])
        self.assertEqual(self.g.dispatch(self.gateway, op, 4)["phase"], "RELEASED")
        self.assertFalse(self.lab.history()["calls"])

    def test_T1_BUY06_terms_changed_after_handoff_are_refused_atomically(self):
        for i, (kind, changes) in enumerate(
            [
                ("market", dict(available=False)),
                ("market", dict(recipient="other")),
                ("shopping", dict(approved=False)),
                ("shopping", dict(inStock=False)),
                ("shopping", dict(total="251")),
                ("shopping", dict(newItem=False)),
                ("journal", dict(version="2")),
                ("journal", dict(open=False)),
                ("dinner", dict(available=False)),
            ]
        ):
            claim, op = self.reserve("guard" + str(i), kind)

            def change(event):
                if event == "AfterHandoffCommit":
                    self.ep.fixture.request("change", claim=claim, changes=changes)

            self.g.hook = change
            for t in [4, 5]:
                self.assertEqual(
                    self.g.dispatch(self.gateway, op, t)["phase"], "NO_EFFECT"
                )
            self.stage(op)
            self.assertEqual(self.meter("writes")["used"], i + 1)
        self.lab.control(dict(defaults(), guard=False))
        self.lab.publish("unsupported", "market")
        self.assertEqual(
            self.g.submit(self.token, command("unsupported"), 0)["refused"],
            "GUARANTEE_MISSING",
        )
        self.assertFalse(self.lab.history()["effects"])
        self.assertEqual(len(self.lab.history()["calls"]), 9)

    def test_T2_BUY07_T6_late_or_partial_evidence_settles_without_resend(self):
        claim, op = self.reserve("lost", "shopping", 25001)
        self.fault(claim, "drop")
        self.assertEqual(
            self.g.dispatch(self.gateway, op, 3)["phase"], "OUTCOME_UNKNOWN"
        )
        self.fault(claim, "payment")
        self.assertEqual(self.g.dispatch(self.gateway, op, 63)["phase"], "DELIVERED")
        self.assertEqual(self.meter("spend")["held"], Decimal("250.01"))
        self.fault(claim, "clear")
        self.assertEqual(self.g.recover(self.gateway, op, 303)["phase"], "VERIFIED")
        self.assertEqual(self.meter("spend"), dict(used=Decimal("250.01"), held=0))
        self.assertEqual(len(self.lab.history()["payments"]), 1)
        claim, op = self.reserve("expiry", "market")
        self.fault(claim, "drop")
        for t in (3, 63, 303, 90000):
            self.assertEqual(
                self.g.dispatch(self.gateway, op, t)["phase"], "OUTCOME_UNKNOWN"
            )
            self.stage(op, t)
        self.assertEqual(self.g.inspect(self.token, op, 90001)["owner"], "supervisor")
        self.fault(claim, "clear")
        packet = self.ep.reader.request("lookup", claim=claim, operation=op)
        self.assertEqual(
            self.g.observe(self.gateway, packet, 90002)["phase"], "VERIFIED"
        )
        claim, op = self.reserve("late", "market")
        self.fault(claim, "ack")
        self.assertEqual(self.g.dispatch(self.gateway, op, 3)["phase"], "PENDING")
        self.fault(claim, "incomplete")
        self.assertEqual(self.g.recover(self.gateway, op, 63)["phase"], "DELIVERED")
        self.fault(claim, "clear")
        packet = self.ep.reader.request("lookup", claim=claim, operation=op)
        self.assertEqual(self.g.observe(self.gateway, packet, 303)["phase"], "VERIFIED")
        self.assertTrue(self.g.observe(self.gateway, packet, 304)["duplicate"])
        self.ep.fixture.request("outside", claim=claim)
        late = self.ep.reader.request("lookup", claim=claim, operation=op)
        self.assertEqual(self.g.observe(self.gateway, late, 305)["phase"], "VIOLATION")
        self.assertEqual(self.stage(op, 306), "VIOLATION")
        self.assertEqual(
            self.g.observe(self.gateway, dict(packet, signature="bad"), 307)["refused"],
            "QUARANTINE",
        )
        unknown = self.ep.reader.request("lookup", claim="unknown", operation="missing")
        self.assertEqual(
            self.g.observe(self.gateway, unknown, 308)["refused"], "ORPHAN"
        )
        self.assertEqual(len(self.lab.history()["calls"]), 3)
        claim, op = self.reserve("bounced", "market")
        self.fault(claim, "undeliverable")
        self.assertEqual(self.g.dispatch(self.gateway, op, 4)["phase"], "NOT_DELIVERED")

    def test_A40_second_channel_requires_its_own_fresh_approval(self):
        config = decode(fixture(ROOT / "playground", "channels.json"))
        first, second = config["channels"]
        opts = dict(business=config["business"], limits=config["limits"])
        _, op = self.reserve("first", "market", channel=first, **opts)
        self.kill("AfterAdmissionCommit", "dispatch", op)
        self.assertEqual(self.g.recover(self.gateway, op, 4)["phase"], "NO_EFFECT")
        prior = self.g.inspect(self.token, op, 4)["review"]
        self.lab.publish("second", "market", channel=second, **opts)
        result = self.g.submit(self.token, command("second"), 5)
        new = result["operation"]
        approve = dict(id="stale", operation=new, expected=1, review=prior)
        self.assertEqual(
            self.g.approve(self.token, approve, 6)["refused"], "APPROVAL_MISMATCH"
        )
        self.assertEqual(
            self.g.enforce(self.token, dict(id="denied", operation=new, expected=1), 7)[
                "refused"
            ],
            "APPROVAL_REQUIRED",
        )
        self.assertFalse(self.lab.history()["calls"])
        self.g.approve(
            self.token, dict(approve, id="fresh", review=result["review"]), 8
        )
        self.g.enforce(self.token, dict(id="allowed", operation=new, expected=2), 9)
        self.assertEqual(self.g.dispatch(self.gateway, new, 10)["phase"], "VERIFIED")
        self.assertEqual(len(self.lab.history()["calls"]), 1)

    def test_P06_uncertain_send_reconciles_unless_replacement_is_proven_safe(self):
        for name in ("keyed", "indexed"):
            claim, op = self.reserve(name, name)
            self.fault(claim, "drop")
            self.assertEqual(
                self.g.dispatch(self.gateway, op, 3)["phase"], "OUTCOME_UNKNOWN"
            )
            self.assertEqual(
                self.g.retry_status(self.gateway, op, 4, 62),
                "NEW_ADMISSION_REQUIRED" if name == "keyed" else "RECONCILE_ONLY",
            )
            self.assertEqual(
                self.g.retry_status(self.gateway, op, 4, 63), "RECONCILE_ONLY"
            )
            self.assertEqual(
                self.g.dispatch(self.gateway, op, 63)["phase"], "OUTCOME_UNKNOWN"
            )
            self.assertFalse(self.g.work(self.gateway, 64))
            self.fault(claim, "clear")
            self.assertEqual(self.g.work(self.gateway, 303)[0]["phase"], "VERIFIED")
        _, op = self.reserve("excluded", "indexed")
        self.kill("AfterAdmissionCommit", "dispatch", op)
        self.assertEqual(self.g.dispatch(self.gateway, op, 4)["phase"], "NO_EFFECT")
        self.assertEqual(
            self.g.retry_status(self.gateway, op, 5, 100), "NEW_ADMISSION_REQUIRED"
        )
        _, local = self.reserve("synthetic", "simulation")
        self.assertEqual(self.g.dispatch(self.gateway, local, 4)["phase"], "COMMITTED")
        self.assertEqual(len(self.lab.history()["calls"]), 2)

    def test_A51_A52_P06_execution_profiles_retry_only_with_required_proof(self):
        self.assertEqual(
            [retry_at(0, t, i) for i, t in enumerate([100, 600, 1600], 1)],
            [600, 1600, None],
        )
        self.assertIsNone(retry_at(0, 14600, 1))
        for profile in ("Idempotent", "SingleAttempt", "Reconcilable"):
            self.assertEqual(
                next_attempt(profile, authorized=True, same_key=True), "RECONCILE_ONLY"
            )
        self.assertEqual(
            next_attempt(
                "Idempotent", authorized=True, same_key=True, valid_through_arrival=True
            ),
            "NEW_ADMISSION_REQUIRED",
        )
        self.assertEqual(
            next_attempt(
                "Reconcilable",
                authorized=True,
                sender_excluded=True,
                final_absence=True,
            ),
            "NEW_ADMISSION_REQUIRED",
        )
        for i, name in enumerate(["BeforeLocalCommit", "AfterAdmissionOrLocalCommit"]):
            _, op = self.reserve(name, "local")
            self.kill(name, "dispatch", op)
            self.assertEqual(self.stage(op), "RESERVED" if i == 0 else "COMMITTED")
            for t in (4, 5):
                self.assertEqual(
                    self.g.dispatch(self.gateway, op, t)["phase"], "COMMITTED"
                )
        self.assertEqual(self.meter("writes"), dict(used=2, held=0))
        for fault, phase in [
            ("drop", "OUTCOME_UNKNOWN"),
            ("failure", "READ_FAILED"),
            ("clear", "READ_COMPLETED"),
        ]:
            claim, op = self.reserve(fault, "search")
            self.fault(claim, fault)
            self.assertEqual(self.g.dispatch(self.gateway, op, 3)["phase"], phase)
            if fault == "drop":
                self.assertEqual(self.meter("disclosures")["held"], 1)
                self.fault(claim, "clear")
                packet = self.ep.reader.request("lookup", claim=claim, operation=op)
                self.assertEqual(
                    self.g.observe(self.gateway, packet, 6)["phase"], "READ_COMPLETED"
                )
        self.assertEqual(self.meter("reads"), dict(used=3, held=0))
        self.assertFalse(self.lab.history()["calls"])

    def test_concurrent_reservation_waits_for_tenant_row_without_deadlock(self):
        # Hold the tenant row the way recheck/convert do, then ask for the
        # tenant:tenant row. A reservation must wait for the tenant row first
        # and never hold tenant:tenant out of order, or this deadlocks.
        policy = defaults()
        policy["scopes"]["tenant"]["caps"] = {"contacts": "100"}
        self.lab.control(policy)
        self.reserve("first", "market")
        _, cmd = self.prepare("second", "market")
        holder = store.connect(self.dep.url)
        self.addCleanup(holder.close)
        worker = Host(self.dep)
        self.addCleanup(worker.close)
        results = []
        with holder.transaction():
            holder.execute(
                "SELECT 1 FROM budgets WHERE owner='tenant' AND meter='contacts' FOR UPDATE"
            )
            thread = threading.Thread(
                target=lambda: results.append(worker.enforce(self.token, cmd, 2))
            )
            thread.start()
            for _ in range(100):
                if store.one(
                    holder,
                    """SELECT count(*) n FROM pg_stat_activity
                    WHERE pid<>pg_backend_pid() AND wait_event_type='Lock'""",
                )["n"]:
                    break
                time.sleep(0.05)
            else:
                self.fail("reservation never waited on the tenant row")
            holder.execute(
                "SELECT 1 FROM budgets WHERE owner='tenant:tenant' AND meter='contacts' FOR UPDATE"
            )
        thread.join(20)
        self.assertEqual(results[0].get("phase"), "RESERVED", results)

    def test_long_objective_key_is_hashed_into_the_budget_owner(self):
        key = "o" * 126
        _, op = self.reserve(key, "local")
        self.assertEqual(self.g.dispatch(self.gateway, op, 3)["phase"], "COMMITTED")
        owners = {
            r["owner"]
            for r in self.db.execute(
                "SELECT DISTINCT owner FROM meter_groups WHERE operation=%s", (op,)
            )
        }
        self.assertIn("root.sha256:" + digest(key), owners)

    def test_refused_lookup_keeps_outcome_unknown_until_recovery(self):
        class Rejecting:
            def request(self, method, **args):
                raise Refused("BINDING")

        claim, op = self.reserve("refused", "market")
        self.fault(claim, "drop")
        self.assertEqual(
            self.g.dispatch(self.gateway, op, 3)["phase"], "OUTCOME_UNKNOWN"
        )
        g = Gateway(self.dep, self.ep.gateway, Rejecting(), self.ep.evidence)
        self.addCleanup(g.close)
        held = g.recover(self.gateway, op, 63)
        self.assertEqual(
            (held["phase"], self.g.inspect(self.token, op, 63)["owner"]),
            ("OUTCOME_UNKNOWN", "reconciler"),
        )
        self.fault(claim, "clear")
        self.assertEqual(self.g.recover(self.gateway, op, 303)["phase"], "VERIFIED")

    def test_failed_operation_does_not_stop_the_rest_of_the_work_batch(self):
        ops = [self.reserve(name, "market")[1] for name in ("w1", "w2")]
        failed = []

        def hook(point):
            if point == "AfterAdmissionCommit" and not failed:
                failed.append(point)
                raise RuntimeError("INJECTED")

        self.g.hook = hook
        results = self.g.work(self.gateway, 3)
        self.assertEqual(
            sorted(r.get("phase") or r["refused"] for r in results),
            ["INJECTED", "VERIFIED"],
        )
        self.g.hook = lambda _: None
        self.assertEqual(
            sorted(self.g.inspect(self.token, op, 4)["phase"] for op in ops),
            ["ADMITTED", "VERIFIED"],
        )
        self.assertEqual(self.g.work(self.gateway, 4)[0]["phase"], "NO_EFFECT")

    def test_rejection_citing_an_earlier_effect_settles_as_no_effect(self):
        _, first = self.reserve("first", "market", business="shared")
        self.assertEqual(self.g.dispatch(self.gateway, first, 3)["phase"], "VERIFIED")
        # Stand in for the end of the first claim window. The sandbox
        # attestation expires before a real 86400-second window would.
        self.db.execute(
            "UPDATE claims SET protection=int8range(lower(protection),4) WHERE operation=%s",
            (first,),
        )
        # The provider rejects the second action because the first effect
        # exists, and lists that effect for the shared claim.
        _, cmd = self.prepare("second", "market", business="shared")
        self.assertEqual(self.g.enforce(self.token, cmd, 4)["phase"], "RESERVED")
        self.assertEqual(
            self.g.dispatch(self.gateway, cmd["operation"], 5)["phase"], "NO_EFFECT"
        )
        self.assertEqual(self.stage(first, 6), "VERIFIED")
        self.assertEqual(len(self.lab.history()["effects"]), 1)

    def test_undeliverable_orders_release_spend_and_liability(self):
        for kind in ("dinner", "shopping"):
            claim, op = self.reserve("bounced-" + kind, kind)
            self.fault(claim, "undeliverable")
            self.assertEqual(
                self.g.dispatch(self.gateway, op, 4)["phase"], "NOT_DELIVERED"
            )
        self.assertEqual(self.meter("spend"), dict(used=0, held=0))
        self.assertEqual(self.meter("liability"), dict(used=0, held=0))

    def test_package_digest_is_cached_until_source_or_exports_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve() / "dinner"
            shutil.copytree(directory("dinner"), base)
            self.addCleanup(controller._PACKAGES.clear)
            with (
                mock.patch("yodel.directory", lambda _: base),
                mock.patch("host.controller.directory", lambda _: base),
            ):
                controller._PACKAGES.clear()
                first = controller.package_digest("dinner")
                self.assertEqual(first, digest(inputs("dinner")))
                with mock.patch("host.controller.inputs", side_effect=AssertionError):
                    self.assertEqual(controller.package_digest("dinner"), first)
                source = base / "module.yodel"
                source.write_text(source.read_text() + "\n")
                changed = controller.package_digest("dinner")
                self.assertNotEqual(changed, first)
                self.assertEqual(changed, digest(inputs("dinner")))
                exports = base / "exports.json"
                exports.write_bytes(exports.read_bytes() + b" ")
                with self.assertRaisesRegex(ValueError, "LOCK_MISMATCH"):
                    controller.package_digest("dinner")

    def test_BUY07_receipt_for_another_amount_leaves_payment_pending(self):
        claim, op = self.reserve("mismatch", "shopping", 25001)
        self.fault(claim, "drop")
        self.g.dispatch(self.gateway, op, 3)
        self.fault(claim, "clear")
        packet = self.ep.reader.request("lookup", claim=claim, operation=op)
        # Signed evidence whose receipt commits to another order's amount.
        receipt = dict(packet["body"]["receipt"], commitment="230")
        body = dict(packet["body"], receipt=receipt)
        del body["event"]
        body["event"] = digest(body)
        observed = self.g.observe(self.gateway, envelope(self.ep.evidence, body), 63)
        self.assertEqual(observed.get("phase"), "PENDING")
        self.assertEqual(self.meter("spend")["held"], Decimal("250.01"))
        self.assertEqual(self.g.observe(self.gateway, packet, 303)["phase"], "VERIFIED")
        self.assertEqual(len(self.lab.history()["calls"]), 1)
