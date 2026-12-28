"""Exercise the Runner's store contract against actual PostgreSQL processes."""

from dataclasses import replace
import multiprocessing
import os

import psycopg

from host.sandbox import sandbox
from yodel.postgres import PostgresStore
from yodel.runs import Conflict, Record
import test_runner


def compete(url, key, barrier, pipe):
    db = PostgresStore(url, "lab_0")
    row = db.add(Record(key, "m", key, {}))
    assert db.lease(key, key, 60)
    barrier.wait(timeout=30)
    try:
        db.commit(
            replace(row, operation=key, claims=("shared",), unresolved=True),
            key,
            test_runner.Stores.NOW,
            True,
        )
        pipe.send(True)
    except Conflict:
        pipe.send(False)


def crash(url, point, pipe):
    class Killed(test_runner.Shop):
        def look(self, fact, key):
            rows = super().look(fact, key)
            rows[0]["owner"]["tenant"] = "lab_0"
            return rows

        def send(self, order):
            if point == "before":
                os._exit(71)
            pipe.send(order.operation)
            os._exit(72)

    from yodel import load, Runner

    with load(test_runner.REFUNDS) as policy:
        shop = Killed()
        runner = Runner(
            policy, shop, PostgresStore(url, "lab_0"), clock=lambda: shop.now
        )
        runner.start(request(), "key", by="ana")
        runner.work()


def request():
    return dict(
        line=test_runner.ref("Line", "L1") | dict(tenant="lab_0"),
        customer=test_runner.ref("Customer", "ana") | dict(tenant="lab_0"),
    )


class Database:
    postgres = True

    @classmethod
    def setUpClass(cls):
        cls.lab, cls.other = cls.enterClassContext(sandbox())

    def make(self):
        with psycopg.connect(self.lab.admin) as db:
            db.execute(
                "TRUNCATE yodel.runner_admissions,yodel.runner_records,yodel.runner_deployments"
            )
        return PostgresStore(self.lab.dep.url, self.lab.dep.tenant)


class Stores(Database, test_runner.Stores):
    def test_isolation(self):
        self.add("a")
        other = PostgresStore(self.other.dep.url, self.other.dep.tenant)
        self.assertIsNone(other.get("a"))
        self.assertFalse(other.lease("a", "w", 60))
        with self.assertRaises(PermissionError):
            PostgresStore(self.lab.dep.url, self.other.dep.tenant).get("a")
        with self.assertRaises(PermissionError):
            PostgresStore(self.lab.admin, "postgres").get("a")

    def test_racing_processes(self):
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(4)
        workers = []
        for i in range(4):
            read, write = ctx.Pipe(False)
            child = ctx.Process(
                target=compete, args=(self.lab.dep.url, str(i), barrier, write)
            )
            child.start()
            workers.append((child, read))
            write.close()
        results = []
        for child, pipe in workers:
            child.join(40)
            self.assertEqual(child.exitcode, 0)
            results.append(pipe.recv())
            pipe.close()
        self.assertEqual(sum(results), 1)

    def test_real_process_exit_on_both_sides_of_send(self):
        from yodel import load, Runner

        ctx = multiprocessing.get_context("spawn")
        policy = self.enterContext(load(test_runner.REFUNDS))
        for point, code in [("before", 71), ("after", 72)]:
            with self.subTest(point=point):
                db = self.make()
                read, write = ctx.Pipe(False)
                child = ctx.Process(target=crash, args=(self.lab.dep.url, point, write))
                child.start()
                write.close()
                child.join(30)
                self.assertEqual(child.exitcode, code)
                shop = test_runner.Shop()
                runner = Runner(policy, shop, db, clock=lambda: shop.now)
                run = runner.find("key", "lab_0")
                self.assertIsNotNone(run)
                if point == "after":
                    self.assertEqual(read.recv(), run.operation)
                read.close()
                with psycopg.connect(self.lab.admin) as conn:
                    conn.execute("UPDATE yodel.runner_records SET leased_until=now()")
                runner.work()
                self.assertEqual(shop.sent, [])
                self.assertEqual(shop.traced, 1)
                self.assertTrue(db.get(run.id).unresolved)
