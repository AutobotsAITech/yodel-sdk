import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from test_names import SOURCE, policy, snapshot
from yodel.adaptive_rules import Restriction
from yodel.adaptive_control import Controller


class Admission(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.policy = self.enterContext(policy(SOURCE))
        self.snap = snapshot("90")
        self.snap["action"] = "purchase.PlaceOrder"
        self.args = (
            folder + "/db",
            ("acme", "ana", "P1"),
            self.policy,
            {"purchase.PlaceOrder": {"item"}},
            lambda s: int(s["candidates"][0]["total"]) * 100,
            lambda: 1,
        )
        self.c = Controller(*self.args)
        self.version = self.c.add("ana", Restriction("ana", 10, 10000))
        self.calls = []

    def send(self, op):
        return self.c.execute(
            op, self.version, lambda: self.snap, lambda key, *_: self.calls.append(key)
        )

    def test_update_and_base_policy(self):
        self.c.add("ana", Restriction("ana", 20, deny="purchase.PlaceOrder"))
        with self.assertRaisesRegex(PermissionError, "STALE"):
            self.send("one")
        self.version = Controller(*self.args).current()[2]
        with self.assertRaisesRegex(PermissionError, "NOT_ALLOWED"):
            self.send("one")
        self.assertFalse(self.calls)

    def test_race(self):
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(self.send, key) for key in ("a", "b")]
        self.assertEqual(
            sum(isinstance(f.exception(), PermissionError) for f in results), 1
        )
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(Controller(*self.args).current()[1], 9000)

    def test_uncertain_and_duplicate(self):
        self.version = self.c.add(
            "ana",
            Restriction("ana", 20, require=("purchase.PlaceOrder", "item", "kettle")),
        )
        self.c.cost = lambda s: 0

        def lost(*args):
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            self.c.execute("a", self.version, lambda: self.snap, lost)
        with self.assertRaises(sqlite3.IntegrityError):
            self.send("a")
        with self.assertRaises(sqlite3.IntegrityError):
            self.send("alias")
        self.assertFalse(self.calls)

    def test_base_approval_and_wrong_scope(self):
        self.c.cost = lambda s: 0
        self.snap = dict(snapshot("120"), action="purchase.PlaceOrder")
        with self.assertRaises(PermissionError):
            self.send("pending")
        self.snap["principal"] = "someone"
        with self.assertRaises(ValueError):
            self.send("wrong")
        self.assertFalse(self.calls)

    def test_base_change(self):
        self.assertTrue(self.c.available(self.snap))
        self.c.policy = self.enterContext(policy(SOURCE.replace("$300", "$250")))
        with self.assertRaisesRegex(PermissionError, "STALE"):
            self.send("a")
        self.assertFalse(self.calls)
