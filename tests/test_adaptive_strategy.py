from dataclasses import replace
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from test_names import SOURCE, policy, snapshot
from yodel.adaptive import AdaptivePlanner, Capability
from yodel.adaptive_control import Controller
from yodel.adaptive_goals import Goal, Goals
from yodel.adaptive_strategy import Route, Strategy, wave


class Optimization(unittest.TestCase):
    def test_learning_only_reorders_candidates(self):
        model = Strategy()
        paths = (("a",), ("b", "c"))
        self.assertEqual(model.select("goal", paths, len), 0)
        model.observe("goal", paths[0], False)
        self.assertEqual(model.select("goal", paths, len), 1)
        self.assertEqual(model.select("other", paths, len), 0)
        self.assertEqual(model.select("goal", paths[:1], len), 0)

    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        goals = {}
        self.routes = {}
        for name in ("ana", "bob"):
            p = self.enterContext(policy(SOURCE))
            snap = dict(snapshot("90"), principal=name, action="purchase.PlaceOrder")
            planner = AdaptivePlanner(
                p, {"buy": Capability(lambda s, v=snap: v, lambda s: None)}
            )
            goals[name] = Goal(planner, "buy", dict, lambda: None, lambda s: False)
            controller = Controller(
                folder + "/db",
                ("acme", name, "P1"),
                p,
                {"purchase.PlaceOrder": set()},
                lambda s: 9000,
            )
            self.routes[name, "buy"] = Route(
                controller,
                frozenset([name]),
                lambda v=snap: v,
                lambda *args: {},
                name,
                controller.current()[2],
                "purchase.PlaceOrder",
            )
        self.graph = Goals(goals)

    def test_parallel(self):
        barrier = Barrier(2, timeout=5)

        def send(key, snap, decision):
            barrier.wait()
            if snap["principal"] == "ana":
                raise TimeoutError
            return {"ok": True}

        routes = {k: replace(v, gateway=send) for k, v in self.routes.items()}
        results = wave(self.graph, routes, Strategy(), lambda n, p: 0)
        self.assertIsInstance(results["ana"], TimeoutError)
        self.assertEqual(results["bob"], {"ok": True})

    def test_collision(self):
        routes = {
            k: replace(v, resources=frozenset(["account"]))
            for k, v in self.routes.items()
        }
        self.assertEqual(len(wave(self.graph, routes, Strategy(), lambda n, p: 0)), 1)

    def test_instruction_filters_before_scoring(self):
        from yodel.adaptive_language import interpret

        route = self.routes["ana", "buy"]
        rule = interpret(
            "Do not buy",
            actor="ana",
            expires=4102444800,
            actions={"buy": "purchase.PlaceOrder"},
        )
        route.controller.add("ana", rule)
        seen = []

        def cost(name, path):
            seen.append(name)
            return 0

        self.assertEqual(wave(self.graph, self.routes, Strategy(), cost), {"bob": {}})
        self.assertEqual(seen, ["bob"])
