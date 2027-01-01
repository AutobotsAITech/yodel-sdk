import unittest
from yodel.adaptive_rules import Context, Restriction


class Rules(unittest.TestCase):
    def setUp(self):
        self.ctx = Context(("acme", "ana", "travel"))
        self.args = dict(actor="ana", now=1, schema={"book": {"carrier"}, "pay": set()})

    def test_intersection(self):
        c = self.ctx.add(Restriction("ana", 10, 100, "pay"), **self.args)
        d = c.add(
            Restriction("ana", 20, 200, require=("book", "carrier", "A")), **self.args
        )
        self.assertFalse(d.permits("book", {}, 100, 2))
        self.assertFalse(d.permits("pay", {}, 0, 2))
        self.assertTrue(d.permits("book", {"carrier": "A"}, 100, 2))
        self.assertFalse(d.permits("book", {"carrier": "A"}, 101, 2))
        self.assertTrue(d.permits("book", {"carrier": "A"}, 101, 10))
        self.assertNotEqual(d.version(9), d.version(10))

    def test_bad_rules(self):
        for rule in [
            Restriction("web", 5, 10),
            Restriction("ana", 1, 10),
            Restriction("ana", 5, True),
            Restriction("ana", 5, deny="other"),
            Restriction("ana", 5, require=("book", "unknown", "X")),
        ]:
            with self.assertRaises(ValueError):
                self.ctx.add(rule, **self.args)
