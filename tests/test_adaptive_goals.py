from yodel import digest
from dataclasses import replace
import unittest
from test_names import SOURCE, policy, snapshot
from yodel.adaptive import AdaptivePlanner, Capability
from yodel.adaptive_goals import Goal, Goals


class Composition(unittest.TestCase):
    def setUp(self):
        snap = snapshot("90")
        planner = AdaptivePlanner(
            self.enterContext(policy(SOURCE)),
            {"buy": Capability(lambda s: snap, lambda s: None)},
        )
        op = planner.policy.evaluate(snap)["operation"]
        self.goal = Goal(
            planner,
            "buy",
            dict,
            lambda: None,
            lambda s: s["receipt"]["operation"] == op,
        )
        candidate = snap["candidates"][0]
        self.proof = dict(
            snap,
            issuer="purchase.core.Shop",
            observed=snap["instant"],
            receipt=dict(
                operation=op,
                intent=candidate["intent"],
                item="kettle",
                accepted=True,
                charged="90",
            ),
        )
        self.proof["history"]["verified"] = True
        self.proof["evidence"].append(digest(self.proof["receipt"]))

    def test_graph(self):
        proofs = []
        graph = Goals(
            {
                "first": replace(self.goal, proof=lambda: next(iter(proofs), None)),
                "second": replace(self.goal, requires=("first",)),
            }
        )
        self.assertEqual(graph.ready(), ("first",))
        with self.assertRaises(ValueError):
            graph.propose("second", lambda paths: 0)
        proofs.append(self.proof)
        self.assertEqual(graph.ready(), ("second",))
        self.assertFalse(graph.complete())
        self.assertTrue(Goals({"first": graph.goals["first"]}).complete())
        self.proof["receipt"]["accepted"] = False
        with self.assertRaisesRegex(ValueError, "UNVERIFIED"):
            graph.complete()

    def test_invalid(self):
        for name in ("missing", "a"):
            with self.assertRaises(ValueError):
                Goals({"a": replace(self.goal, requires=(name,))})
