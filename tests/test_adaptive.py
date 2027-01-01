import unittest

from test_names import SOURCE, policy, snapshot
from yodel.adaptive import AdaptivePlanner, Capability


class Planning(unittest.TestCase):
    def setUp(self):
        allowed, denied, pending = snapshot("90"), snapshot("350"), snapshot("120")
        self.planner = AdaptivePlanner(
            self.enterContext(policy(SOURCE)),
            {
                "lookup": Capability(
                    lambda s: allowed if not s else None,
                    lambda s: {"ready": True},
                ),
                "buy": Capability(lambda s: allowed if s else denied, lambda s: None),
                "pending": Capability(lambda s: pending, lambda s: None),
            },
        )

    def test_replan(self):
        reads = iter([{}, {"ready": True}, {"ready": True}, {"ready": True}])
        self.assertEqual(self.planner.paths({}, "buy"), (("lookup", "buy"),))
        self.assertEqual(
            self.planner.propose(lambda: next(reads), "buy", lambda paths: 0), ("buy",)
        )

    def test_limits_and_invalid_selection(self):
        self.assertFalse(self.planner.paths({}, "buy", steps=1))
        self.assertFalse(self.planner.paths({}, "pending"))
        for index in (-1, True, 1):
            with self.assertRaises(ValueError):
                self.planner.propose(dict, "buy", lambda paths: index)
