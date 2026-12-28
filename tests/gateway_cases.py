"""PostgreSQL gates. Child processes always open independent database connections."""

from dataclasses import replace
import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from host import store
from host.controller import Host
from host.gateway import Gateway
from host.policy import Refused
from host.sandbox import credential, database, pg_bin, sandbox
from yodel import ROOT, faults
from yodel.replay import write

ROOT_OUT = ROOT / "artifacts" / "diagnostic"
CTX = multiprocessing.get_context("spawn")


def crash(dep, gateway, reader, evidence, point, action, arg):
    def hook(event):
        if event == point:
            os._exit(91)

    g = Gateway(dep, gateway, reader, evidence, hook)
    token = (
        credential(dep, role="Gateway", actor="adapter")
        if action == "dispatch"
        else credential(dep)
    )
    getattr(g, action)(token, arg, 3)


def command(key):
    return dict(id=key, expected=0, objective=key, subject=key)


class LabCase(unittest.TestCase):
    postgres = True

    def setUp(self):
        self.lab, self.other = self.enterContext(sandbox())
        self.ep = self.lab.endpoints
        self.dep = self.lab.dep
        self.g = Gateway(self.dep, self.ep.gateway, self.ep.reader, self.ep.evidence)
        self.addCleanup(self.g.close)
        self.token = credential(self.dep)
        self.gateway = credential(self.dep, role="Gateway", actor="adapter")
        self.db = self.g.db
        self.stages = []

    def tearDown(self):
        counters = self.db.execute("""SELECT b.owner,b.meter,b.used::text,b.held::text,
        b.used=coalesce(sum(e.used_delta),0) AND b.held=coalesce(sum(e.held_delta),0) AS balanced
        FROM budgets b LEFT JOIN entries e USING(tenant,owner,meter)
        GROUP BY b.tenant,b.owner,b.meter ORDER BY b.owner,b.meter""").fetchall()
        history = self.db.execute(
            "SELECT aggregate,seq,entry,previous,seal FROM audit ORDER BY aggregate,seq"
        ).fetchall()
        for owner in {row["aggregate"] for row in history}:
            store.rebuild(
                self.dep.audit, [row for row in history if row["aggregate"] == owner]
            )
        write(
            ROOT_OUT / (self._testMethodName + ".json"),
            dict(
                history=self.lab.history(),
                stages=self.stages,
                counters=counters,
                audit=history,
            ),
        )
        self.assertTrue(all(r["balanced"] for r in counters))
        self.assertFalse(
            self.db.execute("""SELECT operation FROM meter_groups g LEFT JOIN operations o ON (g.tenant,g.operation)=(o.tenant,o.id)
            WHERE remaining>0 AND (o.id IS NULL OR o.closure='CLOSED')""").fetchall()
        )

    def stage(self, op, now=4):
        view = self.g.inspect(self.token, op, now)
        self.stages.append(dict(view=view, history=self.lab.history()))
        return view["phase"]

    def prepare(self, key, kind="dinner", amount=0, **opts):
        item = self.lab.publish(key, kind, amount, **opts)
        saved = self.g.submit(self.token, command(key), 0)
        op = saved["operation"]
        for i, role in enumerate(saved["roles"]):
            approved = self.g.approve(
                credential(self.dep, role=role, actor="reviewer"),
                dict(
                    id=key + "-a" + role,
                    operation=op,
                    expected=i + 1,
                    review=saved["review"],
                ),
                1,
            )
            self.assertEqual(approved["phase"], "REVIEWED")
        return item, dict(id=key + "-r", operation=op, expected=1 + len(saved["roles"]))

    def reserve(self, *args, **kw):
        item, cmd = self.prepare(*args, **kw)
        result = self.g.enforce(self.token, cmd, 2)
        self.assertEqual(result.get("phase"), "RESERVED", result)
        return item["claims"][0], cmd["operation"]

    def fault(self, claim, name):
        self.ep.fixture.request("fault", name=name, claim=claim)

    def kill(self, point, action, arg):
        p = CTX.Process(
            target=crash,
            args=(
                self.dep,
                self.ep.gateway,
                self.ep.reader,
                self.ep.evidence,
                point,
                action,
                arg,
            ),
        )
        p.start()
        p.join(20)
        if p.is_alive():
            p.kill()
            p.join()
        self.assertEqual(p.exitcode, 91, point)
        if action == "dispatch":
            # OS process exit can precede PostgreSQL noticing socket EOF.
            # Wait for the old sender's session lock to be released.
            self.db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (self.dep.tenant + ":dispatch:" + arg,),
            )

    def meter(self, meter, owner="tenant"):
        return store.one(
            self.db,
            "SELECT used,held FROM budgets WHERE owner=%s AND meter=%s",
            (owner, meter),
        )


class Dinner(LabCase):
    def test_A22_I01_I02_repeat_command_is_idempotent_and_forgery_is_refused(self):
        for lab in (self.lab, self.other):
            lab.publish("same")
        cmd = command("same")
        result = self.g.submit(self.token, cmd, 0)
        for i in range(10):
            self.assertEqual(self.g.submit(self.token, cmd, i + 1), result)
        with self.assertRaisesRegex(Refused, "ID_REUSE"):
            self.g.submit(self.token, dict(cmd, subject="another"), 2)
        for changes in [
            dict(expected=False),
            dict(grant="sender"),
            dict(principal="other"),
            dict(agent="x"),
        ]:
            with self.assertRaisesRegex(Refused, "COMMAND"):
                self.g.submit(self.token, dict(cmd, **changes), 2)
        self.assertEqual(
            self.g.submit(self.token, dict(cmd, id="fresh"), 2),
            dict(refused="VERSION_CONFLICT"),
        )
        h = Host(self.other.dep)
        self.addCleanup(h.close)
        foreign = h.submit(credential(self.other.dep), cmd, 0)
        self.assertNotEqual(result["operation"], foreign["operation"])
        self.assertEqual(
            self.g.inspect(self.token, foreign["operation"], 3),
            {"refused": "NOT_FOUND"},
        )
        self.assertEqual(
            store.one(
                self.db,
                "SELECT count(*) n FROM audit WHERE entry->>'event'='INSPECT_DENIED'",
            )["n"],
            1,
        )
        self.assertFalse(
            self.db.execute(
                "SELECT * FROM plans WHERE tenant=%s", (self.other.dep.tenant,)
            ).fetchall()
        )
        for change in [
            dict(agentRights=[]),
            dict(principalRights=[]),
            dict(agent="guest"),
            dict(audience="provider"),
            dict(tenant=self.other.dep.tenant),
            dict(issuer="untrusted"),
        ]:
            with self.assertRaises(Refused):
                self.g.submit(credential(self.dep, **change), cmd, 4)
        for role in ("Worker", "Model", "Principal"):
            with self.assertRaises(Refused):
                self.g.dispatch(credential(self.dep, role=role), result["operation"], 5)
        for client in [
            self.ep.reader,
            replace(self.ep.reader, audience="gateway"),
            replace(self.other.endpoints.gateway, tenant=self.dep.tenant),
        ]:
            with self.assertRaises(Refused):
                client.request("submit", operation=result["operation"], claim="forged")
        self.assertFalse(self.lab.history()["calls"])
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.db.execute("UPDATE audit SET seal=''")
        rows = self.db.execute(
            "SELECT * FROM audit WHERE aggregate=%s", (result["operation"],)
        ).fetchall()
        self.assertEqual(
            [rows[0]["entry"][k] for k in ("principal", "agent", "actor")],
            ["guest", "agent1", "app"],
        )
        rows[0]["entry"]["actor"] = "forged"
        with self.assertRaisesRegex(Refused, "AUDIT_INTEGRITY"):
            store.rebuild(self.dep.audit, rows)

    def test_DIN01_DIN03_DIN06_A07_A08_A43_A55_restart_reconciles_without_resend(self):
        for key, kind, cents in [
            ("DIN01", "dinner", 0),
            ("DIN03", "dinner", 2501),
            ("DIN06", "dinner", 0),
            ("A55", "shopping", 25001),
        ]:
            claim, op = self.reserve(key, kind, cents)
            self.kill("AfterProviderAcceptance", "dispatch", op)
            self.assertEqual(self.stage(op), "TRANSMITTING")
            self.fault(claim, "miss")
            self.assertEqual(
                self.g.dispatch(self.gateway, op, 63)["phase"], "OUTCOME_UNKNOWN"
            )
            self.assertEqual(self.meter("writes")["held"], 1)
            self.assertEqual(self.stage(op, 63), "OUTCOME_UNKNOWN")
            _, alt = self.prepare(key + "alt", kind, cents, business=key, seed=False)
            self.assertEqual(
                self.g.enforce(self.token, alt, 64), dict(refused="CLAIM_CONFLICT")
            )
            self.fault(claim, "clear")
            now = 4000 if kind == "shopping" else 303
            self.assertEqual(self.g.recover(self.gateway, op, now)["phase"], "VERIFIED")
            self.assertEqual(
                self.g.dispatch(self.gateway, op, now + 1)["phase"], "VERIFIED"
            )
            self.assertEqual(self.stage(op, now + 1), "VERIFIED")
            self.assertEqual(self.meter("writes")["held"], 0)
        self.assertEqual(len(self.lab.history()["effects"]), 4)
        self.assertEqual(len(self.lab.history()["calls"]), 4)
        self.assertEqual(self.meter("writes")["used"], 4)

    def test_V05_crash_at_each_boundary_recovers_to_the_expected_phase(self):
        phases = faults.vectors()["phaseCases"]
        self.assertEqual(len(phases), 8)
        for case in phases:
            faults.phase(case)
        for point in (
            "BeforeControllerCommit",
            "AfterControllerCommit",
            "BeforeApprovalUse",
            "AfterApprovalUse",
        ):
            _, cmd = self.prepare(point, "dinner", 2501)
            op = cmd["operation"]
            self.kill(point, "enforce", cmd)
            committed = point == "AfterControllerCommit"
            self.assertEqual(self.stage(op), "RESERVED" if committed else "REVIEWED")
            self.assertEqual(op in self.g.pending(self.gateway, 4), committed)
            self.assertEqual(self.g.enforce(self.token, cmd, 4)["phase"], "RESERVED")
            self.assertEqual(self.g.dispatch(self.gateway, op, 5)["phase"], "VERIFIED")
        for point, before, after, calls in [
            ("BeforeAdmissionConversion", "RESERVED", "VERIFIED", 1),
            ("AfterAdmissionCommit", "ADMITTED", "NO_EFFECT", 0),
            ("BeforeHandoffCommit", "ADMITTED", "NO_EFFECT", 0),
            ("AfterHandoffCommit", "TRANSMITTING", "OUTCOME_UNKNOWN", 0),
            ("AfterProviderAcceptance", "TRANSMITTING", "VERIFIED", 1),
            ("BeforeLossObservationCommit", "TRANSMITTING", "VERIFIED", 1),
            ("BeforeSettlement", "TRANSMITTING", "VERIFIED", 1),
            ("AfterSettlementConversion", "TRANSMITTING", "VERIFIED", 1),
        ]:
            claim, op = self.reserve(point)
            if "Loss" in point:
                self.fault(claim, "drop")
            self.kill(point, "dispatch", op)
            self.assertEqual(self.stage(op), before)
            self.fault(claim, "clear")
            self.assertIn(op, self.g.pending(self.gateway, 4))
            for now in [5, 65]:
                self.assertEqual(self.g.dispatch(self.gateway, op, now)["phase"], after)
            self.assertEqual(self.stage(op, 66), after)
            self.assertEqual(
                len([c for c in self.lab.history()["calls"] if c["operation"] == op]),
                calls,
            )
            if after == "NO_EFFECT":
                self.assertEqual(
                    self.meter("steps", "root:" + point), dict(used=1, held=0)
                )
                self.assertEqual(
                    self.meter("writes", "root:" + point), dict(used=0, held=0)
                )

    def test_J02_audit_outage_halts_dispatch_and_recovers_without_resend(self):
        with psycopg.connect(self.lab.admin, autocommit=True) as admin:

            def outage(event):
                if event == "AfterProviderAcceptance":
                    admin.execute("REVOKE INSERT ON yodel.audit FROM yodel_runtime")

            for before in (True, False):
                _, op = self.reserve(str(before))
                if before:
                    outage("AfterProviderAcceptance")
                self.g.hook = outage
                try:
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        self.g.dispatch(self.gateway, op, 4)
                    # Privileged inspection must itself be audited. Use the
                    # test observer to check the frozen state during the outage.
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        self.stage(op)
                    expected = "RESERVED" if before else "TRANSMITTING"
                    self.assertEqual(
                        store.one(
                            self.db, "SELECT phase FROM operations WHERE id=%s", (op,)
                        )["phase"],
                        expected,
                    )
                    self.assertEqual(
                        len(self.lab.history()["calls"]), 0 if before else 1
                    )
                finally:
                    admin.execute("GRANT INSERT ON yodel.audit TO yodel_runtime")
                self.assertEqual(self.stage(op), expected)
                if before:
                    self.g.invalidate(self.token, op, 5)
                else:
                    self.assertEqual(
                        self.g.recover(self.gateway, op, 6)["phase"], "VERIFIED"
                    )
                    self.assertEqual(self.stage(op, 7), "VERIFIED")
        self.assertEqual(len(self.lab.history()["calls"]), 1)

    def test_A43_second_worker_cannot_send_while_first_sender_is_live(self):
        _, op = self.reserve("owner")
        other = Gateway(self.dep, self.ep.gateway, self.ep.reader, self.ep.evidence)
        self.addCleanup(other.close)

        def concurrent(point):
            if point == "AfterAdmissionCommit":
                self.assertEqual(
                    other.dispatch(self.gateway, op, 4)["phase"], "ADMITTED"
                )

        self.g.hook = concurrent
        self.assertEqual(self.g.dispatch(self.gateway, op, 3)["phase"], "VERIFIED")
        self.assertEqual(len(self.lab.history()["effects"]), 1)
        self.assertEqual(len(self.lab.history()["calls"]), 1)
        self.assertEqual(
            self.g.invalidate(self.token, op, 4), dict(refused="STATE_CONFLICT")
        )

    def test_restored_backup_is_readable_but_misses_later_sends(self):
        _, op = self.reserve("backup")
        _, stale = self.reserve("stale-backup")
        self.g.dispatch(self.gateway, op, 3)
        cfg = conninfo_to_dict(self.lab.admin)
        env = dict(
            os.environ,
            PGPASSWORD=cfg["password"],
            PGHOST=cfg["host"],
            PGPORT="5432",
            PGUSER="postgres",
        )
        with psycopg.connect(self.lab.admin, autocommit=True) as db:
            db.execute("CREATE DATABASE restored")
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "gateway.dump")
            for exe, args in [
                ("pg_dump", ["-Fc", "-f", path, "postgres"]),
                ("pg_restore", ["--exit-on-error", "-d", "restored", path]),
            ]:
                proc = subprocess.run(
                    [pg_bin(exe), *args], env=env, check=True, capture_output=True
                )
                self.stages.append(
                    dict(
                        tool=exe,
                        status=proc.returncode,
                        bytes=Path(path).stat().st_size,
                    )
                )
        self.assertEqual(self.g.dispatch(self.gateway, stale, 3)["phase"], "VERIFIED")
        # This database copy predates the second send. Never give its reader
        # a mutation client or infer absence from the rollback image.
        restored = Host(
            replace(self.dep, url=make_conninfo(self.dep.url, dbname="restored"))
        )
        self.addCleanup(restored.close)
        self.assertEqual(
            restored.inspect(self.token, op, 4), self.g.inspect(self.token, op, 4)
        )
        self.assertEqual(
            restored.submit(self.token, command("backup"), 4)["operation"], op
        )

        snapshot = restored.inspect(self.token, stale, 4)
        truth = self.lab.history()
        deliveries = [e for e in truth["effects"] if e["operation"] == stale]
        self.assertEqual(snapshot["phase"], "RESERVED")
        self.assertEqual(len(deliveries), 1)
        self.assertEqual(self.g.inspect(self.token, stale, 4)["phase"], "VERIFIED")
        self.assertFalse(
            restored.db.execute(
                "SELECT 1 FROM attempts WHERE operation=%s", (stale,)
            ).fetchall()
        )
        self.stages.append(
            dict(restored=snapshot, provider=deliveries, action="isolate")
        )

    def test_sandbox_database_ignores_pgport_environment(self):
        with (
            mock.patch.dict(os.environ, PGPORT="5433"),
            tempfile.TemporaryDirectory(prefix="yd-", dir="/tmp") as temp,
            database(Path(temp).resolve()) as admin,
            psycopg.connect(admin) as conn,
        ):
            self.assertEqual(conn.execute("SELECT 1").fetchone(), (1,))
