"""Release drills against actual admission, ledger and worker boundaries."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import tempfile
import time
import unittest

import psycopg
from host import store
from host.gateway import Gateway
from host.monitor import alerts, snapshot
from host.runtime import Runtime
from host.sandbox import credential
from gateway_cases import LabCase, command
from yodel import digest, vectors


class Distribution(unittest.TestCase):
    def test_performance_task_selection(self):
        import json
        from unittest.mock import patch
        import load_release
        import yodel

        targets = yodel.decode(yodel.read(yodel.ROOT / "ops", "targets.json"))
        trials = [targets["mixed"]["seconds"]] * targets["trials"]
        soak = [targets["soakSeconds"]]
        for task, seconds in [
            ("load-smoke", [4]),
            ("load-test", trials),
            ("soak-test", soak),
            ("release", trials + soak),
        ]:
            with (
                self.subTest(task=task),
                tempfile.TemporaryDirectory() as tmp,
                patch.object(load_release, "outage") as outage,
                patch.object(load_release, "recovery") as recovery,
                patch.object(load_release, "mixed") as mixed,
                patch("builtins.print"),
            ):
                root = Path(tmp)
                load_release.run(root, targets, task)
                self.assertEqual([c.args[-1] for c in mixed.call_args_list], seconds)
                self.assertEqual(outage.call_count, int(task != "soak-test"))
                self.assertEqual(recovery.call_count, outage.call_count)
                report = json.loads((root / "measurements.json").read_text())
                self.assertEqual(report["diagnostic"], task != "release")

    def test_refund(self):
        self.assertEqual(vectors.run("X05")["decision"]["verdict"], "NEEDS_APPROVAL")

    def test_owner_is_independent_and_current(self):
        from delivery import validate_owner

        binding = dict(archive=digest("one"))
        refs = {
            k: digest(k)
            for k in (
                "inspector",
                "alertRouting",
                "releaseEvidence",
                "rollback",
                "candidateApproval",
            )
        }
        data = dict(
            candidate=digest(binding),
            owner=digest("owner"),
            reviewed=0,
            expires=2,
            references=refs,
            liveEffects=False,
            productionAccounting=False,
        )
        validate_owner(data, binding, 1)
        for edit in (
            dict(expires=1),
            dict(reviewed=True),
            dict(liveEffects=True),
            dict(productionAccounting=True),
            dict(candidate=digest("stale")),
            dict(references=dict(refs, rollback=refs["alertRouting"])),
            dict(references={}),
            dict(extra=True),
        ):
            with self.assertRaises(ValueError):
                validate_owner(dict(data, **edit), binding, 1)

    def test_release_integrity(self):
        import runpy
        import yodel
        from check_report import verify_files

        validate = runpy.run_path(str(yodel.ROOT / "tools/install.py"))["validate"]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            (root / "artifacts/vendor").mkdir(parents=True)
            (root / "ops").mkdir()
            (root / "ops/linux-x86_64.lock").write_text("{}")
            file = root / "test.whl"
            file.write_bytes(yodel.canonical("test"))
            files = {"test.whl": digest("test")}
            manifest = dict(
                files=files, mode="SIMULATION_ONLY", liveEffects=False, wheel="test.whl"
            )
            (root / "artifacts/release.json").write_bytes(yodel.canonical(manifest))
            self.assertEqual(validate(root), file)
            verify_files(root, files)
            (root / "artifacts/vendor/extra.whl").touch()
            with self.assertRaisesRegex(ValueError, "RELEASE_CACHE"):
                validate(root)
            (root / "artifacts/vendor/extra.whl").unlink()
            file.write_text("changed")
            with self.assertRaisesRegex(ValueError, "RELEASE_INTEGRITY"):
                validate(root)
            with self.assertRaisesRegex(ValueError, "EVIDENCE_DRIFT"):
                verify_files(root, files)

    def test_matched_trials(self):
        from performance import compare

        trial = dict(p95Us=100, p99Us=150, peakKiB=200, queueDepth=1)
        before = dict(
            trials=[trial],
            cost={
                k: dict(totalCents=100, verified=2) for k in ("inquiry", "accounting")
            },
        )
        targets = dict(
            trials=1, maxRegressionPercent=15, quality=dict(costIncreasePercent=10)
        )
        after = deepcopy(before)
        after["trials"][0].update(p95Us=115, peakKiB=230)
        after["cost"]["inquiry"]["totalCents"] = 110
        self.assertFalse(compare(before, after, targets)["investigate"])
        after["trials"][0].update(p95Us=116, peakKiB=231)
        after["cost"]["inquiry"]["totalCents"] = 111
        self.assertEqual(
            compare(before, after, targets)["investigate"],
            [[0, "p95Us"], [0, "peakKiB"], ["inquiry", "cost"]],
        )
        after["cost"]["inquiry"]["verified"] = 0
        with self.assertRaisesRegex(ValueError, "NO_COMPLETIONS"):
            compare(before, after, targets)


class Drills(LabCase):
    def test_virtual_time_outage_and_hold(self):
        """Advance the trusted gateway clock, leaving real I/O and locks intact."""
        import yodel

        targets = yodel.decode(yodel.read(yodel.ROOT / "ops", "targets.json"))
        outage = targets["outage"]["seconds"]
        horizon = targets["soakSeconds"]
        anchor = 3
        restored, settled = self.reserve("outage")
        missing, held = self.reserve("hold")
        for claim, op in [(restored, settled), (missing, held)]:
            self.fault(claim, "drop")
            self.assertEqual(
                self.g.dispatch(self.gateway, op, anchor)["phase"], "OUTCOME_UNKNOWN"
            )
            self.fault(claim, "miss")

        # Reopen the gateway so deadlines must come from the ledger.
        with closing(
            Gateway(self.dep, self.ep.gateway, self.ep.reader, self.ep.evidence)
        ) as g:
            elapsed = 60
            while elapsed <= horizon:
                now = anchor + elapsed
                self.assertEqual(g.work(self.gateway, now - 1), [])
                expected = [held] if elapsed > outage else [settled, held]
                self.assertCountEqual(g.pending(self.gateway, now), expected)
                if elapsed == outage:
                    self.fault(restored, "clear")
                g.work(self.gateway, now)
                view = g.inspect(self.token, held, now)
                self.assertEqual(view["phase"], "OUTCOME_UNKNOWN")
                self.assertEqual(
                    view["owner"], "reconciler" if elapsed < 900 else "supervisor"
                )
                self.assertEqual(view["escalation"], anchor + 900)
                self.assertEqual(
                    g.inspect(self.token, settled, now)["phase"],
                    "VERIFIED" if elapsed >= outage else "OUTCOME_UNKNOWN",
                )
                self.stages.append(
                    dict(
                        elapsed=elapsed,
                        owner=view["owner"],
                        nextReview=view["nextReview"],
                    )
                )
                elapsed = {60: 300, 300: 900}.get(elapsed, elapsed + 900)
                self.assertEqual(view["nextReview"], anchor + elapsed)

        self.assertEqual(self.stages[-1]["elapsed"], horizon)
        history = self.lab.history()
        for source in ["calls", "effects"]:
            self.assertCountEqual(
                [r["operation"] for r in history[source]], [settled, held]
            )

    def switch(self, scope, target, stopped=True, version=0):
        with store.connect(self.lab.admin) as db:
            db.execute("SET ROLE yodel_safety")
            return store.one(
                db,
                "SELECT admission_control(%s,%s,%s,%s,%s,%s) AS version",
                (
                    "" if scope == "global" else self.dep.tenant,
                    scope,
                    target,
                    stopped,
                    version,
                    digest(["drill", scope, version]),
                ),
            )["version"]

    def test_scoped_stops(self):
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.db.execute(
                "SELECT admission_control('','global','',true,0,%s)",
                (digest("unauthorized"),),
            )
        other = self.other
        ep = other.endpoints
        gateway = self.enterContext(
            closing(Gateway(other.dep, ep.gateway, ep.reader, ep.evidence))
        )
        worker = credential(other.dep, role="Gateway")
        scopes = {
            "objective": "objective",
            "skill": "selected",
            "provider": "dinner",
            "tenant": "",
            "global": "",
        }
        for scope, target in scopes.items():
            key = scope
            _, op = self.reserve(key, skill="selected")
            if scope != "objective":
                _, old = self.reserve(key + "-old", skill="selected")
            other.publish(key, skill="selected")
            twin = gateway.submit(worker, command(key), 0)["operation"]
            self.assertEqual(
                gateway.enforce(
                    worker, dict(id=key + "-r", operation=twin, expected=1), 2
                )["phase"],
                "RESERVED",
            )
            start = time.monotonic_ns()
            version = self.switch(scope, target)
            # Two independent connections observe the stop. The control tenant
            # uses the same external IDs and must only see a global stop.
            with ThreadPoolExecutor(2) as pool:
                a = pool.submit(self.g.dispatch, self.gateway, op, 3)
                b = pool.submit(gateway.dispatch, worker, twin, 3)
                self.assertEqual(a.result()["phase"], "RELEASED")
                self.assertEqual(
                    b.result()["phase"], "RELEASED" if scope == "global" else "VERIFIED"
                )
            elapsed = time.monotonic_ns() - start
            self.assertLessEqual(elapsed, 5_000_000_000)
            self.assertFalse(
                [r for r in self.lab.history()["calls"] if r["operation"] == op]
            )
            self.assertEqual(
                store.one(
                    self.db, "SELECT count(*) n FROM attempts WHERE operation=%s", (op,)
                )["n"],
                0,
            )
            if scope in {"objective", "skill", "provider"}:
                _, clear = self.reserve(key + "-unrelated", "market")
                self.assertEqual(
                    self.g.dispatch(self.gateway, clear, 4)["phase"], "VERIFIED"
                )
            with self.assertRaises(psycopg.errors.RaiseException):
                self.switch(scope, target, False, 0)
            self.switch(scope, target, False, version)
            if scope != "objective":
                self.assertEqual(
                    self.g.dispatch(self.gateway, old, 5)["phase"], "RELEASED"
                )
            self.stages.append(
                dict(scope=scope, operation=op, version=version, confirmedNs=elapsed)
            )
        self.assertEqual(len(other.history()["calls"]), 4)

    def test_stop_during_handoff(self):
        _, op = self.reserve("admitted")

        pending = []
        with ThreadPoolExecutor(1) as pool:

            def interrupt(event):
                if event == "BeforeAdmissionConversion":
                    pending.append(pool.submit(self.switch, "global", ""))
                    until = time.monotonic() + 3
                    while time.monotonic() < until:
                        if self.db.execute(
                            "SELECT 1 FROM pg_locks WHERE locktype='advisory' AND objid=713005 AND NOT granted"
                        ).fetchone():
                            break
                        time.sleep(0.01)
                    else:
                        self.fail("operator did not serialize with admission")
                if event == "AfterAdmissionCommit":
                    pending[0].result(timeout=5)

            self.g.hook = interrupt
            self.assertEqual(self.g.dispatch(self.gateway, op, 3)["phase"], "NO_EFFECT")
        self.assertFalse(self.lab.history()["calls"])
        self.assertEqual(self.stage(op), "NO_EFFECT")

    def test_capability_withdrawal(self):
        _, op = self.reserve("old")
        binding = self.dep.installed["dinner"]
        proof = deepcopy(binding["proof"])
        binding["proof"].clear()
        report = self.g.activate(self.token, "dinner", 3)
        self.assertTrue(report["simulationOnly"])
        self.assertFalse(report["eligible"])
        binding["proof"].update(proof)
        self.assertTrue(self.g.activate(self.token, "dinner", 4)["eligible"])
        self.assertEqual(self.g.dispatch(self.gateway, op, 5)["phase"], "RELEASED")
        self.assertEqual(self.lab.history()["calls"], [])
        _, other = self.reserve("revalidated")
        self.assertEqual(self.g.dispatch(self.gateway, other, 6)["phase"], "VERIFIED")
        self.stages.append(dict(mode="SIMULATION_ONLY", withdrawn=report, operation=op))

    def test_rollback(self):
        old = Runtime(self.lab)
        for case, variant, wake in [
            ("BUY05", "price", "answer"),
            ("RET06", "split", "update"),
        ]:
            old.start(case, case, variant)
            for _ in range(64):
                if old.inspect(case, self.token)["wake"] == wake:
                    break
                old.advance(old.pending(case))
            self.assertEqual(old.inspect(case, self.token)["wake"], wake)
        wait = old.inspect("BUY05", self.token)
        old.migrate("RET06", "upgrade", "v2", 1)
        claim, op = self.reserve("exposure")
        self.fault(claim, "drop")
        self.kill("BeforeLossObservationCommit", "dispatch", op)
        calls = self.lab.history()["calls"]
        self.assertEqual(sum(c["operation"] == op for c in calls), 1)
        version = self.switch("global", "")
        self.assertEqual(
            self.g.dispatch(self.gateway, op, 63)["phase"], "OUTCOME_UNKNOWN"
        )
        receipts = alerts(snapshot(self.db, 904))
        self.assertIn("overdue", [a["name"] for a in receipts])
        self.g.recover(self.gateway, op, 904)
        held = self.g.inspect(self.token, op, 904)
        self.assertEqual(held["owner"], "supervisor")
        self.assertEqual(self.lab.history()["calls"], calls)
        rolled = Runtime(self.lab)
        self.assertEqual(
            rolled.inspect("BUY05", self.token)["deadline"], wait["deadline"]
        )
        self.assertEqual(rolled.advance(rolled.pending("RET06")), "SUSPENDED")
        migrated = rolled.inspect("RET06", self.token)
        self.assertEqual(migrated["manifest"]["build"], "v2")
        self.assertEqual(migrated["status"], "SUSPENDED")
        self.stages.append(
            dict(
                waiting=wait,
                migrated=migrated,
                hold=held,
                alerts=receipts,
                stop=version,
            )
        )


class TemporalStartup(unittest.IsolatedAsyncioTestCase):
    async def test_port_collision_before_worker_only(self):
        from unittest.mock import AsyncMock, patch, MagicMock
        from host.temporal import server

        failed, ready = MagicMock(), MagicMock()
        failed.poll.return_value = 1
        ready.poll.return_value = None
        connect = AsyncMock()
        with (
            patch(
                "host.temporal.subprocess.Popen", side_effect=[failed, ready]
            ) as launch,
            patch("host.temporal.Client.connect", connect),
        ):
            with self.assertRaisesRegex(RuntimeError, "worker failure"):
                async with server():
                    raise RuntimeError("worker failure")
        self.assertEqual(launch.call_count, 2)
        connect.assert_awaited_once()
        ready.terminate.assert_called_once()
