"""Only permitted proposals can take part in a projected recovery."""

import unittest

from test_names import SOURCE, policy, snapshot


class Guidance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.allowed = snapshot("90")
        cls.denied = snapshot("350")
        cls.pending = snapshot("120")

    def setUp(self):
        self.policy = self.enterContext(policy(SOURCE))

    def offers(self, state):
        return {
            "wait": self.allowed,
            "update": self.allowed,
            "refresh": self.allowed,
            "lookup": self.allowed,
            "pending": self.pending,
            "buy": self.allowed if state["phase"] == 2 else self.denied,
        }

    def predict(self, state, label):
        # A host may update the supplied copy in place. Sibling branches
        # and the original live state must stay separate.
        self.assertNotIn(label, ("pending", "buy"))
        if label == "lookup":
            return None
        if label != "wait":
            state["phase"] = min(2, state["phase"] + 1)
        return state

    def search(self, state, **kwargs):
        return self.policy.rank_actions(
            state, goals=["buy"], proposals=self.offers, project=self.predict, **kwargs
        )

    def test_converging_paths_and_a_loop(self):
        current = {"phase": 0}
        result = self.search(current)
        self.assertEqual(current, {"phase": 0})
        self.assertEqual(result["prerequisites"], ["refresh", "refresh"])
        self.assertEqual(result["recommended"], "refresh")
        self.assertEqual(result["states"], 3)
        self.assertEqual(result["checks"], 18)
        self.assertEqual(result["unknown"], 3)
        self.assertFalse(result["truncated"])
        self.assertEqual(
            [(r["action"], r["steps"]) for r in result["ranked"]],
            [("refresh", 3), ("update", 3), ("wait", 4), ("lookup", None)],
        )
        self.assertEqual(result["ranked"][1]["path"], ["update", "refresh", "buy"])
        self.assertEqual(result["ranked"][-1]["path"], [])

    def test_step_bound_includes_final_action_and_counts_self_loops(self):
        self.assertIsNone(self.search({"phase": 0}, max_steps=2)["recommended"])
        result = self.search({"phase": 0}, max_steps=3)
        self.assertEqual(result["ranked"][0]["steps"], 3)
        self.assertFalse(
            next(r["path"] for r in result["ranked"] if r["action"] == "wait")
        )
        ready = self.search({"phase": 2}, max_steps=1)
        self.assertEqual(ready["recommended"], "buy")
        self.assertEqual(ready["prerequisites"], [])

    def test_state_limit_and_unavailable_routes(self):
        capped = self.search({"phase": 0}, max_states=2)
        self.assertTrue(capped["truncated"])
        self.assertIsNone(capped["recommended"])
        self.assertEqual(capped["states"], 2)
        none = self.policy.rank_actions(
            {},
            goals=["buy", "pending"],
            proposals=lambda _: dict(buy=self.denied, pending=self.pending),
            project=self.predict,
        )
        self.assertFalse(none["ranked"])
        self.assertIsNone(none["recommended"])

    def test_the_shorter_route_can_start_with_a_later_label(self):
        result = self.policy.rank_actions(
            {"phase": 0},
            goals="buy",
            proposals=self.offers,
            project=lambda state, label: {"phase": 2}
            if label == "update"
            else self.predict(state, label),
        )
        self.assertEqual(result["recommended"], "update")
        self.assertEqual(result["ranked"][0]["path"], ["update", "buy"])

    def test_invalid_search_requests(self):
        for args in (dict(max_steps=0), dict(max_states=False)):
            with self.assertRaises(ValueError):
                self.search({"phase": 0}, **args)
        for goals, label, snap in [
            ([], "buy", self.allowed),
            (["buy"], "", self.allowed),
            (
                ["buy"],
                "buy",
                dict(self.allowed, candidates=self.allowed["candidates"] * 2),
            ),
        ]:
            with self.assertRaises(ValueError):
                self.policy.rank_actions(
                    {},
                    goals=goals,
                    proposals=lambda _: {label: snap},
                    project=self.predict,
                )
