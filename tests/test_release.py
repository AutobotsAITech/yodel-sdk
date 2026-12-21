"""Negative controls for the candidate gate and operational boundaries."""

from gateway_cases import LabCase
from host import store
from host.sandbox import credential
from host.runtime import Runtime
from host.policy import Refused


class Identity(LabCase):
    def test_I03_I04_forged_wakes_are_refused_and_signed_wakes_run_once(self):
        runtime = Runtime(self.lab)
        runtime.start("identity", "DIN01", "base")
        runtime.control("identity", self.token, "pause", 0)
        for name, kind in [("timer", "heartbeat"), ("callback", "progress")]:
            for change in [
                dict(principal="forged"),
                dict(agent="other"),
                dict(agentRights=[]),
                dict(principalRights=[]),
                dict(expires=0),
            ]:
                with self.assertRaises(Refused):
                    runtime.signal(
                        "identity",
                        credential(self.dep, actor=name, **change),
                        name,
                        kind,
                        0,
                    )
            for expected in [True, False]:
                self.assertEqual(
                    runtime.signal(
                        "identity", credential(self.dep, actor=name), name, kind, 0
                    ),
                    expected,
                )
        runtime.control("identity", credential(self.dep, actor="operator"), "resume", 3)
        ref = runtime.pending("identity")
        with self.assertRaises(Refused):
            runtime.advance(ref, {})
        runtime.advance(ref, credential(self.dep, actor="rotated"))
        history = self.db.execute(
            "SELECT * FROM audit WHERE aggregate='run.identity' ORDER BY seq"
        ).fetchall()
        store.rebuild(self.dep.audit, history)
        self.assertEqual(
            [x["entry"]["actor"] for x in history],
            ["app", "timer", "callback", "operator", "rotated"],
        )
        self.assertEqual(
            {(x["entry"]["principal"], x["entry"]["agent"]) for x in history},
            {("guest", "agent1")},
        )
        self.assertFalse(self.lab.history()["calls"])


class Observability(LabCase):
    def test_O01_trace_destinations_get_equal_spans_and_same_decisions(self):
        from host.telemetry import segment, step, Telemetry, CORRELATION, collector
        from yodel import inquiry
        from http.server import HTTPServer, BaseHTTPRequestHandler
        from threading import Thread
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )
        from yodel import digest
        from host.gateway import Gateway
        from contextlib import closing
        from gateway_cases import command

        # Local OTLP receiver only. External delivery needs separate receipts.
        class Receive(BaseHTTPRequestHandler):
            def do_POST(self):
                packet = self.rfile.read(int(self.headers["Content-Length"]))
                if (
                    self.path != "/v1/traces"
                    or self.headers["Content-Type"] != "application/x-protobuf"
                ):
                    self.send_error(400)
                    return
                for destination in sinks:
                    destination.append(packet)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Receive)
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        outputs = []
        for names in [("langsmith", "secondary"), ("secondary",), ("langsmith",), ()]:
            sinks = [[] for _ in names]
            previous = None
            decisions = []
            objective = f"probe{len(outputs)}"
            self.lab.publish(objective, "market")
            for stage in ("resolved", "verified"):
                route = Telemetry(
                    self.dep.tenant,
                    b"x" * 32,
                    collector(server.server_port),
                    sampled=bool(names),
                )
                try:
                    with segment(
                        route, self.dep.tenant, objective, "v1", previous
                    ) as previous:
                        with (
                            step("graph"),
                            step("harness"),
                            step("agent"),
                            closing(
                                Gateway(
                                    self.dep,
                                    self.ep.gateway,
                                    self.ep.reader,
                                    self.ep.evidence,
                                )
                            ) as gateway,
                        ):
                            run = inquiry.run(stage)
                            decisions.append(run["decision"])
                            if stage == "resolved":
                                pending = gateway.submit(
                                    self.token, command(objective), 0
                                )
                                op = pending["operation"]
                                self.assertEqual(pending["roles"], ["Principal"])
                            else:
                                view = gateway.inspect(self.token, op, 1)
                                approval = dict(
                                    id=objective + ".decision",
                                    operation=op,
                                    expected=view["sequence"],
                                    review=view["review"],
                                )
                                approved = gateway.approve(self.token, approval, 1)
                                self.assertEqual(
                                    approved, gateway.approve(self.token, approval, 1)
                                )
                                reserve = dict(
                                    id=objective + ".reserve",
                                    operation=op,
                                    expected=approved["sequence"],
                                )
                                self.assertEqual(
                                    gateway.enforce(self.token, reserve, 2)["phase"],
                                    "RESERVED",
                                )
                                self.assertEqual(
                                    gateway.dispatch(self.gateway, op, 3)["phase"],
                                    "VERIFIED",
                                )
                                self.assertEqual(
                                    len(self.lab.history()["calls"]), len(outputs) + 1
                                )
                finally:
                    route.close()
                self.assertEqual(route.metrics()["drops"], 0)
            outputs.append(decisions)
            self.assertEqual(
                [d["verdict"] for d in decisions], ["NEEDS_APPROVAL", "ALLOW"]
            )
            for packets in sinks:
                self.assertEqual(packets, sinks[0])
                spans = [
                    ExportTraceServiceRequest.FromString(x)
                    .resource_spans[0]
                    .scope_spans[0]
                    .spans[0]
                    for x in packets
                ]
                self.assertTrue(
                    {"graph", "harness", "agent", "plan", "tool", "reserve", "verify"}
                    <= {s.name for s in spans}
                )
                parents = {s.span_id: s for s in spans}
                roots = [s for s in spans if not s.parent_span_id]
                self.assertEqual([s.name for s in roots], ["wake", "wake"])
                self.assertNotEqual(roots[0].trace_id, roots[1].trace_id)
                self.assertEqual(roots[1].links[0].span_id, roots[0].span_id)
                for s in spans:
                    if s.parent_span_id:
                        self.assertEqual(parents[s.parent_span_id].trace_id, s.trace_id)
                self.assertEqual(
                    len(
                        {
                            a.value.string_value
                            for s in spans
                            for a in s.attributes
                            if a.key == CORRELATION
                        }
                    ),
                    1,
                )
            self.stages.append(
                dict(routes=names, decision=digest(decisions), localOnly=True)
            )
        self.assertTrue(all(d == outputs[0] for d in outputs))

    def test_O02_resumed_traces_stay_linked_and_leak_no_sensitive_values(self):
        from host.telemetry import Telemetry, segment, step
        from host.monitor import snapshot, prometheus
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )
        from opentelemetry import baggage, context
        from yodel import canonical
        import secrets

        markers = [
            name + secrets.token_hex(8)
            for name in ("credential", "message", "raw", "tenant", "subject")
        ]
        packets = []
        key = secrets.token_bytes(32)
        fake = dict(
            traceparent="00-" + "ab" * 16 + "-" + "cd" * 8 + "-01", seal="0" * 64
        )
        ctx = context.attach(baggage.set_baggage("subject", markers[4]))
        self.addCleanup(context.detach, ctx)
        runtime = Runtime(self.lab)
        ref = runtime.start(markers[2], "DIN01", "base")
        while ref:
            route = Telemetry(self.dep.tenant, key, packets.append)
            try:
                runtime = Runtime(self.lab, telemetry=route)
                runtime.advance(ref, credential(self.dep, actor=markers[0]))
                runtime.advance(ref)
                ref = runtime.pending(markers[2])
            finally:
                route.close()
            self.assertEqual(route.metrics()["duplicates"], 1)
        self.assertEqual(len(self.lab.history()["calls"]), 1)
        with self.assertRaises(RuntimeError):
            with segment(
                route := Telemetry(self.dep.tenant, key, packets.append),
                self.dep.tenant,
                markers[2],
                markers[3],
                fake,
            ):
                with step("tool"):
                    raise RuntimeError(markers[1])
        with segment(route, self.other.dep.tenant, markers[2], "v1"):
            with step("model"):
                pass
        route.close()
        spans = [
            ExportTraceServiceRequest.FromString(p)
            .resource_spans[0]
            .scope_spans[0]
            .spans[0]
            for p in packets
        ]
        wakes = [s for s in spans if s.name == "wake"]
        self.assertGreater(len(wakes), 2)
        for old, new in zip(wakes, wakes[1:-1]):
            self.assertEqual(new.links[0].span_id, old.span_id)
        self.assertFalse(wakes[-1].links)
        self.assertFalse(any(s.name == "model" or s.events for s in spans))
        self.assertTrue(
            {"tool", "reserve", "verify", "authorize"} <= {s.name for s in spans}
        )
        data = (
            b"".join(packets)
            + canonical(list(route.logs))
            + prometheus(snapshot(self.db, 5, route)).encode()
        )
        for marker in markers + [
            fake["traceparent"],
            "guest",
            "agent1",
            self.dep.tenant,
        ]:
            self.assertNotIn(marker.encode(), data)
        self.stages.append(
            dict(spans=len(spans), wakes=len(wakes), errors=route.metrics()["errors"])
        )

    def test_O03_telemetry_loss_never_blocks_runs_or_changes_replay(self):
        from threading import Event
        import psycopg
        from host.telemetry import Telemetry
        from host.monitor import snapshot, alerts, ALERTS
        from yodel.replay import replay, seal
        from yodel import inquiry

        gate = Event()

        def down(payload):
            gate.wait(10)
            raise TimeoutError

        disabled = Telemetry(self.dep.tenant, b"d" * 32, down, sampled=False)
        r = Runtime(self.lab, telemetry=disabled)
        ref = r.start("sample", "DIN01", "base")
        r.advance(ref)
        disabled.close()
        self.assertFalse(disabled.logs)
        route = Telemetry(self.dep.tenant, b"d" * 32, down, capacity=1)
        try:
            r = Runtime(self.lab, telemetry=route)
            while ref := r.pending("sample"):
                r.advance(ref)
            self.assertEqual(r.result("sample")["events"][-1]["objective"], "ACHIEVED")
            history = self.db.execute(
                "SELECT * FROM audit WHERE aggregate='run.sample' ORDER BY seq"
            ).fetchall()
            self.assertEqual(
                store.rebuild(self.dep.audit, history)["seq"], len(history)
            )
            report = snapshot(self.db, 4, route)
            self.assertEqual(report["queue"], 1)
            self.assertGreater(report["drops"], 0)
            self.assertIn("drops", [a["name"] for a in alerts(report)])
            self.assertEqual(report["verified"], 1)
            self.assertLessEqual(len(route.logs), 1)
            with psycopg.connect(self.lab.admin, autocommit=True) as admin:
                admin.execute("REVOKE INSERT ON yodel.audit FROM yodel_runtime")
                try:
                    ref = r.start("outage", "DIN01", "base")
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        r.advance(ref)
                    self.assertEqual(r.pending("outage"), ref)
                finally:
                    admin.execute("GRANT INSERT ON yodel.audit TO yodel_runtime")
        finally:
            gate.set()
            route.close()
        self.assertEqual(route.metrics()["retries"], 2)
        before = route.metrics()
        run = inquiry.run("verified")
        self.assertEqual(replay(seal(run)), run)
        self.assertEqual(route.metrics(), before)
        self.assertEqual(len(self.lab.history()["calls"]), 1)
        receipts = []
        for k, (threshold, owner) in ALERTS.items():
            self.assertFalse(alerts({k: threshold - 1}))
            (alert,) = alerts({k: threshold})
            self.assertEqual(alert["route"], "test/" + owner)
            receipts.append(alert)
        self.stages.append(dict(dashboard=report, receipts=receipts))
