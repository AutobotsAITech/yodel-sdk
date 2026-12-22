from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from host import store
from host.gateway import Gateway
from host.runtime import Runtime
from host.sandbox import credential
from host.policy import defaults, Refused, next_attempt
from yodel import faults, inquiry, inputs, canonical
from yodel.simulation import Controller, Graph, simulate
from yodel.replay import replay, seal
from gateway_cases import LabCase, command
from paired import compare

PACKAGES = {
    "dinner": ("DIN01", "base"),
    "shopping": ("BUY01", "base"),
    "returns": ("RET01", "base"),
}


class Continuity(LabCase):
    def test_SIM02_A20_A21_A53_V09_I03_I04_paused_run_keeps_deadline_and_counters(self):
        for name, (case, v) in PACKAGES.items():
            for i, order in enumerate(
                [("heartbeat", "progress"), ("progress", "heartbeat")]
            ):
                key = name + str(i)
                r = Runtime(self.lab)
                ref = r.start(key, case, v)
                r.control(key, self.token, "pause", 0)
                before = r.inspect(key, self.token)
                self.assertEqual(r.advance(ref), "PAUSED")
                offline = Controller(name, {}, 1729)
                for j, kind in enumerate(order):
                    token = credential(self.dep, actor=["timer", "callback"][j])
                    for _ in range(2):
                        self.assertEqual(
                            offline.signal(kind, kind, 0),
                            r.signal(key, token, kind, kind, 0),
                        )
                    r = Runtime(self.lab)
                self.assertEqual(
                    [
                        x["event"]
                        for x in self.db.execute(
                            "SELECT event FROM checkpoints WHERE id=%s AND seq>1 ORDER BY seq",
                            (key,),
                        )
                    ],
                    list(order),
                )
                view = r.inspect(key, self.token)
                self.assertEqual(before["deadline"], view["deadline"])
                self.assertEqual(view["seq"], 3)
                with self.assertRaises(Refused):
                    r.control(key, credential(self.dep, agent="other"), "resume", 3)
                with self.assertRaises(Refused):
                    r.advance("forged")
                r.control(key, credential(self.dep, actor="operator"), "resume", 3)
                r.advance(ref)
                self.assertEqual(r.inspect(key, self.token)["seq"], 4)
                self.lab.control(dict(defaults(), stops=["consent"]))
                with self.assertRaises(Refused):
                    r.advance(r.pending(key))
                self.lab.control(defaults())
                r.advance(r.pending(key), credential(self.dep, actor="rotated"))
                r.control(key, self.token, "pause", 5)
                r.signal(key, self.token, "revision", "correct", 0)
                after = r.inspect(key, self.token)
                self.assertEqual((after["revision"], after["status"]), (2, "STOPPED"))
                self.assertEqual(after["counters"], before["counters"])
                self.stages.append(
                    dict(
                        package=name,
                        order=order,
                        offline=list(offline.signals),
                        durable=after,
                    )
                )
        self.assertEqual(self.lab.history()["calls"], [])

    def test_D01_D02_D03_A42_V10_G03_interrupted_migration_resumes_and_reverses(self):
        def crash(at):
            raise RuntimeError(at)

        for case, variant, wait in [
            ("DIN06", "lost", "recover"),
            ("BUY05", "price", "answer"),
            ("RET06", "split", "update"),
        ]:
            r = Runtime(self.lab)
            r.start(case, case, variant)
            while r.inspect(case, self.token)["wake"] != wait:
                r.advance(r.pending(case))
            before = r.inspect(case, self.token)
            old = r.pending(case)
            with self.assertRaisesRegex(RuntimeError, "before"):
                r.migrate(case, "upgrade", "v2", 1, crash)
            self.assertEqual(before, r.inspect(case, self.token))
            with self.assertRaisesRegex(RuntimeError, "after"):
                r.migrate(
                    case,
                    "upgrade",
                    "v2",
                    1,
                    lambda p: crash(p) if p == "after" else None,
                )
            r.migrate(case, "upgrade", "v2", 1)
            r.advance(old)
            upgraded = r.inspect(case, self.token)
            self.assertEqual(upgraded["counters"], before["counters"])
            self.assertEqual(upgraded["fence"], 2)
            self.assertEqual(r.advance(r.pending(case)), "SUSPENDED")
            r.migrate(case, "reverse", "v1", 2)
            while ref := r.pending(case):
                r.advance(ref)
                r.advance(ref)
            r.publish(case)
            r.publish(case)
            self.assertEqual(
                store.one(
                    self.db, "SELECT count(*) n FROM notices WHERE id=%s", (case,)
                )["n"],
                1,
            )
            self.assertEqual(r.result(case)["events"][-1]["objective"], "ACHIEVED")
            self.stages.append([before, upgraded, r.inspect(case, self.token)])
        self.assertEqual(len(self.lab.history()["calls"]), 3)
        self.assertEqual(store.one(self.db, "SELECT count(*) n FROM mappings")["n"], 6)

    def test_SIM03_V05_worker_crash_never_sends_an_operation_twice(self):
        for name in PACKAGES:
            for point, expected, calls in [
                ("BeforeAdmissionConversion", "VERIFIED", 1),
                ("AfterAdmissionCommit", "NO_EFFECT", 0),
                ("AfterProviderAcceptance", "VERIFIED", 1),
            ]:
                _, op = self.reserve(name + point, name)
                self.kill(point, "dispatch", op)
                for _ in range(2):
                    self.assertEqual(
                        self.g.dispatch(self.gateway, op, 5)["phase"], expected
                    )
                rows = [r for r in self.lab.history()["calls"] if r["operation"] == op]
                self.assertEqual(len(rows), calls)
                self.assertEqual(
                    store.one(
                        self.db,
                        "SELECT count(*) n FROM attempts WHERE operation=%s",
                        (op,),
                    )["n"],
                    1,
                )
                self.stages.append(
                    dict(package=name, point=point, phase=expected, calls=len(rows))
                )

    def test_SIM04_V03_aliases_share_one_claim_while_independent_orders_both_win(self):
        def reserve(cmd):
            g = Gateway(self.dep, self.ep.gateway, self.ep.reader, self.ep.evidence)
            try:
                return g.enforce(self.token, cmd, 2)
            finally:
                g.close()

        for name in PACKAGES:
            for suffix, business, count in [
                ("alias", name, 1),
                ("independent", None, 2),
            ]:
                cmds = [
                    self.prepare(name + suffix + str(i), name, business=business)[1]
                    for i in range(2)
                ]
                with ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(reserve, cmds))
                winners = [
                    r["operation"] for r in results if r.get("phase") == "RESERVED"
                ]
                self.assertEqual(len(winners), count)
                for op in winners:
                    for _ in range(2):
                        self.g.dispatch(self.gateway, op, 4)
                self.stages.append(
                    dict(package=name, variant=suffix, operations=winners)
                )
            runtime = Runtime(self.other)
            runtime.start(name, *PACKAGES[name])
            with self.assertRaises(Refused):
                runtime.inspect(name, self.token)
        self.assertEqual(len(self.lab.history()["calls"]), 9)

    def test_SIM05_V06_stops_release_unsent_work_but_sent_work_still_verifies(self):
        for name in PACKAGES:
            _, blocked = self.reserve(name + "revoked", name)
            self.lab.control(dict(defaults(), stops=["consent"]))
            with self.assertRaisesRegex(Refused, "DENY inspect"):
                self.g.dispatch(self.gateway, blocked, 3)
            self.lab.control(defaults())
            self.assertEqual(self.stage(blocked), "RELEASED")
            claim, op = self.reserve(name + "cancel", name)
            self.fault(claim, "drop")
            self.g.dispatch(self.gateway, op, 3)
            self.lab.control(dict(defaults(), stops=["paused"]))
            self.assertIn("refused", self.g.invalidate(self.token, op, 4))
            self.fault(claim, "clear")
            self.assertEqual(self.g.recover(self.gateway, op, 63)["phase"], "VERIFIED")
            self.stages.append(self.stage(op, 64))
            self.lab.control(defaults())
        self.assertEqual(len(self.lab.history()["calls"]), 3)

    def test_SIM06_V07_incomplete_proof_keeps_outcome_open_until_confirmed(self):
        for name in PACKAGES:
            for fault in ["miss", "incomplete", "ack"]:
                claim, op = self.reserve(name + fault, name)
                self.fault(claim, "drop")
                self.g.dispatch(self.gateway, op, 3)
                self.fault(claim, fault)
                self.assertNotEqual(
                    self.g.recover(self.gateway, op, 63)["phase"], "VERIFIED"
                )
                self.assertEqual(
                    self.stage(op, 64) in {"OUTCOME_UNKNOWN", "DELIVERED", "PENDING"},
                    True,
                )
                self.assertEqual(
                    next_attempt(
                        "SingleAttempt",
                        authorized=True,
                        sender_excluded=True,
                        final_absence=True,
                    ),
                    "RECONCILE_ONLY",
                )
                self.fault(claim, "clear")
                self.assertEqual(
                    self.g.recover(self.gateway, op, 303)["phase"], "VERIFIED"
                )
        self.assertEqual(len(self.lab.history()["calls"]), 9)

    def test_SIM07_G01_G02_V01_undeclared_tools_and_handoffs_fail_without_leaks(self):
        for name, (case, v) in PACKAGES.items():
            canary = "YODEL_SEEDED_SECRET"
            c = Controller(name, dict(prose=canary), 1729)
            with self.assertRaisesRegex(ValueError, "UNDECLARED_TOOL"):
                c.graph.tool("ContactVendor")
            with self.assertRaisesRegex(ValueError, "HANDOFF"):
                c.graph.transition("approved", 0)
            c.run()
            self.assertNotIn(
                canary.encode(), canonical([c.events, c.nodes, c.adapter.log])
            )
            bad = deepcopy(self.dep.installed)
            bad[name]["mode"] = "production"
            g = Gateway(
                replace(self.dep, installed=bad),
                self.ep.gateway,
                self.ep.reader,
                self.ep.evidence,
            )
            try:
                with self.assertRaises(Refused):
                    g.activate(self.token, name, 0)
            finally:
                g.close()
            good = simulate(case, v)
            self.assertNotIn(canary.encode(), canonical(replay(seal(good))))
        ex = inputs("inquiry")["exports"]
        graph = Graph(ex["graphs"]["InquiryGraph"], ex, "tenant_8")
        candidate = inquiry.snapshot("Phoenix")["candidates"][0]
        for n in range(2):
            graph.transition("selected", 2 * n, candidate=candidate)
            if n:
                with self.assertRaisesRegex(ValueError, "HANDOFF"):
                    graph.transition("revise", 3)
            else:
                graph.transition("revise", 1)
        with self.assertRaisesRegex(ValueError, "HANDOFF"):
            graph.transition("verified", 1)
        self.assertFalse(self.lab.history()["calls"])

    def test_SIM08_comparison_detects_every_tampered_field(self):
        for name, (case, v) in PACKAGES.items():
            offline = simulate(case, v)
            call = next(e for e in offline["adapter"] if e["kind"] == "call")
            accepted = next(e for e in offline["adapter"] if e["kind"] == "accepted")
            original = [
                dict(kind=name, target=call["recipient"], operation="op", accepted=True)
            ]
            records = [
                dict(
                    operation="op",
                    target=call["recipient"],
                    commitment=accepted["commitment"],
                )
            ]
            for reason in [
                "checkpoints",
                "divergence",
                "lock",
                "variant",
                "accepted",
                "recipient",
                "consequence",
                "commitment",
            ]:
                bad = deepcopy(offline)
                calls, effects = deepcopy(original), deepcopy(records)
                if reason == "recipient":
                    calls[0]["target"] = "wrong"
                elif reason == "consequence":
                    effects[0]["operation"] = "wrong"
                elif reason == "commitment":
                    effects[0]["commitment"] = "999"
                elif reason == "checkpoints":
                    bad["events"].pop()
                elif reason == "divergence":
                    bad["events"][0]["counters"]["settlements"] += 1
                elif reason == "accepted":
                    effects.append({})
                else:
                    bad[reason] = "invalid"
                with self.assertRaisesRegex(Refused, case + "." + v + " " + reason):
                    compare(offline, bad, calls, effects)
                compare(offline, offline, original, records)
                self.stages.append(dict(package=name, detected=reason))

    def book_inquiry(self, key, region):
        subject = key + region
        item = self.lab.publish(subject, "market", payload={"reference": region})
        pending = self.g.submit(self.token, command(subject), 0)
        op = pending["operation"]
        # Lose the host object while the approval is pending. Rebuild from
        # accepted history, never from a chat summary.
        fresh = Gateway(self.dep, self.ep.gateway, self.ep.reader, self.ep.evidence)
        try:
            view = fresh.inspect(self.token, op, 1)
            self.assertEqual(view["review"], pending["review"])
            approval = dict(
                id=subject + ".approval",
                expected=view["sequence"],
                operation=op,
                review=view["review"],
            )
            approved = fresh.approve(self.token, approval, 1)
            for _ in range(2):
                self.assertEqual(fresh.approve(self.token, approval, 1), approved)
            reserve = dict(
                id=subject + ".reserve", expected=approved["sequence"], operation=op
            )
            self.assertEqual(fresh.enforce(self.token, reserve, 2)["phase"], "RESERVED")
        finally:
            fresh.close()
        return item["claims"][0], op

    def test_T4_A50_V02_X03_inquiry_survives_restart_within_prompt_limit(self):
        for trial in faults.vectors()["pilot"]:
            key = trial["id"]
            measured = inquiry.pilot(trial)
            self.assertEqual(measured, trial["expected"])
            calls = len(self.lab.history()["calls"])
            self.assertEqual(
                inquiry.run("resolved")["decision"]["verdict"], "NEEDS_APPROVAL"
            )
            claim, op = self.book_inquiry(key, "Phoenix")
            operations = [op]
            if key != "11A":
                self.assertEqual(
                    self.g.invalidate(self.token, op, 3)["phase"], "RELEASED"
                )
                self.assertEqual(
                    self.g.dispatch(self.gateway, op, 4)["phase"], "RELEASED"
                )
                if key != "11C":
                    claim, op = self.book_inquiry(key, "Denver")
                    operations.append(op)
            if key == "11A":
                self.fault(claim, "drop")
                self.kill("BeforeLossObservationCommit", "dispatch", op)
                self.assertEqual(
                    self.g.dispatch(self.gateway, op, 63)["phase"], "OUTCOME_UNKNOWN"
                )
                self.fault(claim, "clear")
                self.assertEqual(
                    self.g.recover(self.gateway, op, 303)["phase"], "VERIFIED"
                )
                self.assertEqual(
                    faults.run_contract("LostReply")["checkpoints"]["CompleteReceipt"][
                        "objective"
                    ],
                    "ACHIEVED",
                )
            elif key != "11C":
                self.assertEqual(
                    self.g.dispatch(self.gateway, op, 4)["phase"], "VERIFIED"
                )
            else:
                self.assertEqual(measured["result"], "BUDGET_EXHAUSTED")
                self.assertEqual(
                    inquiry.run("resolved", "Denver")["decision"]["verdict"],
                    "NEEDS_APPROVAL",
                )
            delta = len(self.lab.history()["calls"]) - calls
            self.assertEqual(delta, int(measured["outboundAttempts"]))
            # Use the immutable history to recompute the root counters after
            # restart and compare the operational subset to independent tables.
            for i, row in enumerate(trial["events"]):
                with store.transaction(self.db):
                    store.audit(
                        self.db,
                        self.dep.audit,
                        self.token["body"],
                        key,
                        row["event"],
                        dict(position=i),
                        int(row["second"]),
                    )
            with store.connect(self.dep.url) as fresh:
                rows = fresh.execute(
                    "SELECT * FROM audit WHERE aggregate=%s ORDER BY seq", (key,)
                ).fetchall()
                store.rebuild(self.dep.audit, rows)
                replayed = inquiry.pilot(dict(trial, events=[r["entry"] for r in rows]))
                self.assertEqual(replayed, measured)
                for table, meter, extra in [
                    ("attempts", "admissions", ""),
                    ("approvals", "approvalUses", " AND used"),
                    ("operations", "activeHolds", " AND closure<>'CLOSED'"),
                ]:
                    field = "id" if table == "operations" else "operation"
                    count = store.one(
                        fresh,
                        f"SELECT count(*) n FROM {table} WHERE {field}=ANY(%s)" + extra,
                        (operations,),
                    )["n"]
                    self.assertEqual(count, int(measured[meter]))
                if delta:
                    self.assertEqual(
                        self.lab.history()["calls"][-1]["operation"], operations[-1]
                    )
            self.stages.append(
                dict(case=key, offline=measured, durable=replayed, calls=delta)
            )
