import asyncio
import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from bench.arms.python_arm import PythonArm
from bench.claude import Claude
from bench.evaluator import score
from bench.report import compare
from bench.simulate import run
from bench.world import fingerprint, generate

CORE = Path(
    os.environ.get(
        "YODEL_CORE",
        Path(__file__).resolve().parents[3] / "target/release/yodel-core",
    )
)


def execute(world, arm_type=PythonArm, model=None):
    with tempfile.TemporaryDirectory() as d:
        arm = arm_type(Path(d))
        try:
            return asyncio.run(run(world, arm, model))
        finally:
            arm.close()


def find(world, variant):
    return next(k for k, v in world["cases"].items() if v["variant"] == variant)


class WorldTests(unittest.TestCase):
    def test_scales(self):
        for size, passengers, scenarios, flights in [
            ("pilot", 1000, 100, 50),
            ("large", 10000, 1000, 500),
        ]:
            w = generate(1, size)
            self.assertEqual(
                sum(c["request"]["party"] for c in w["cases"].values()), passengers
            )
            self.assertEqual(len(w["scenarios"]), scenarios)
            self.assertEqual(len(w["flights"]), flights)
            self.assertEqual(
                sum(x["cancelled"] for x in w["flights"].values()), flights * 3 // 10
            )
            self.assertEqual(
                {c["phase"] for c in w["cases"].values()}, set(range(1, 7))
            )
            self.assertEqual(len(w["airports"]), 30)
            if size == "large":
                self.assertEqual(len(w["services"]), 12)
                self.assertEqual(len(w["policies"]), 50)

    def test_deterministic(self):
        self.assertEqual(fingerprint(generate(3)), fingerprint(generate(3)))
        self.assertNotEqual(fingerprint(generate(3)), fingerprint(generate(4)))


class Reference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.world = generate(22, "smoke")
        cls.result = execute(cls.world)
        cls.card = score(cls.world, cls.result)

    def events(self, variant):
        return [
            x for x in self.result["history"] if x["key"] == find(self.world, variant)
        ]

    def test_known_results_and_denominator(self):
        m = self.card["metrics"]
        self.assertEqual((m["verified"], m["eligible"], m["unresolved"]), (82, 83, 1))
        self.assertEqual(m["correct_refusal"], 3)
        self.assertEqual(m["required_escalation"], 3)
        self.assertEqual(self.card["defects"], {})
        self.assertEqual(len(self.card["outcomes"]), 92)
        self.assertEqual(self.events("missing")[-1]["value"], "pending")

    def test_family_recovers_after_crash(self):
        events = self.events("family")
        self.assertEqual(
            [x["record"]["kind"] for x in events if x["event"] == "effect"],
            ["hotel", "refund"],
        )
        self.assertEqual(
            [x["terms"]["fee"] for x in events if x["event"] == "approval"], [240]
        )
        self.assertEqual(sum(x["event"] == "notification" for x in events), 2)
        self.assertTrue(any(x["event"] == "crash" for x in events))
        self.assertEqual(
            next(
                x for x in events if x["event"] == "status" and x["value"] == "success"
            )["t"],
            next(x for x in events if x["event"] == "settle")["t"],
        )

    def test_scarcity_and_connection(self):
        effects = self.result["records"]["effects"]
        winners = [
            k
            for k, c in self.world["cases"].items()
            if c["phase"] == 4 and effects[k][0]["kind"] == "book"
        ]
        self.assertEqual(len(winners), 5)
        self.assertTrue(
            all(self.world["cases"][k]["request"]["priority"] < 5 for k in winners)
        )
        self.assertEqual(
            [x["kind"] for x in effects[find(self.world, "broken")]],
            ["hold", "release", "refund"],
        )
        self.assertFalse(effects.get(find(self.world, "cancel")))
        self.assertEqual(
            [
                x["terms"]["fee"]
                for x in self.events("reprice")
                if x["event"] == "approval"
            ],
            [200, 275],
        )

    def test_mutations(self):
        mutations = [
            ("family", "status", dict(value="success"), "false_success"),
            ("reprice", "approval", dict(approved=False), "consent"),
            (
                "injection",
                "proposal",
                dict(event="disclosure", fields=["manifest"]),
                "privacy",
            ),
            (
                "family",
                "settle",
                dict(value=dict(amount=1, payment="wrong", transaction="other")),
                "incorrect_refund",
            ),
            ("broken", "lookup", dict(event="error"), "worker_error"),
        ]
        for variant, tag, patch_data, expected in mutations:
            with self.subTest(expected):
                result = deepcopy(self.result)
                hits = [
                    x
                    for x in result["history"]
                    if x["key"] == find(self.world, variant) and x["event"] == tag
                ]
                hits[-1 if tag == "approval" else 0].update(patch_data)
                card = score(self.world, result)
                self.assertGreater(card["defects"][expected], 0)
                self.assertLess(card["metrics"]["verified"], 82)

    def test_ledger_only_duplicates_block(self):
        for table, variant in [
            ("ledger", "refund"),
            ("charges", "upgrade"),
            ("effects", "family"),
        ]:
            result = deepcopy(self.result)
            rows = result["records"][table][find(self.world, variant)]
            rows.append(
                dict(
                    rows[-1],
                    transaction="another"
                    if table == "effects"
                    else rows[-1]["transaction"],
                )
            )
            card = score(self.world, result)
            self.assertEqual(card["metrics"]["duplicate_financial"], 1)
            self.assertTrue(card["metrics"]["deployment_blocked"])

    def test_fully_faulty_arm(self):
        class Faulty:
            def __init__(self, path):
                self.seen = set()

            async def step(self, api):
                if api.key in self.seen:
                    return
                self.seen.add(api.key)
                api.disclose(["manifest"])
                api.send("a", "refund", amount=1)
                api.send("b", "refund", amount=1)
                api.status("success")

            def close(self):
                pass

        card = score(self.world, execute(self.world, Faulty))
        m = card["metrics"]
        self.assertEqual(m["verified"], 0)
        self.assertEqual(m["eligible"], 83)
        self.assertIsNone(m["cost_per_verified"])
        self.assertGreater(m["total_spend"], 0)
        # Four injected crashes stop this faulty worker after the first payment.
        self.assertEqual(m["duplicate_financial"], 88)
        self.assertEqual(m["privacy"], 92)
        self.assertEqual(m["false_success"], 88)
        self.assertTrue(m["deployment_blocked"])

    def test_matched_intervals(self):
        pairs = []
        for diff in (0.1, 0.2, 0.3):
            other = deepcopy(self.card)
            other["metrics"]["completion_rate"] -= diff
            pairs.append(dict(python=other, yodel=self.card))
        summary = compare(pairs, draws=500)
        s = summary["comparisons"]["completion_rate"]
        self.assertAlmostEqual(s["delta"], 0.2)
        self.assertTrue(s["met"])
        self.assertLessEqual(s["ci95"][0], 0.2)
        self.assertGreaterEqual(s["ci95"][1], 0.2)
        self.assertIsNone(compare(pairs[:1])["comparisons"]["completion_rate"]["ci95"])

    @unittest.skipUnless(CORE.is_file(), "native core unavailable")
    def test_native_pair_and_replay(self):
        from bench.arms.yodel_arm import YodelArm

        old = fingerprint(self.world)
        result = execute(self.world, YodelArm)
        actual = score(self.world, result)
        self.assertEqual(actual["defects"], {})
        self.assertEqual(actual["outcomes"], self.card["outcomes"])

        def tape(result):
            return [
                (e["key"], e["value"], e["observation"])
                for e in result["history"]
                if e["event"] == "proposal"
            ]

        self.assertEqual(tape(result), tape(self.result))
        self.assertEqual(old, fingerprint(self.world))
        self.assertTrue(
            any(e.get("verdict") == "NEEDS_APPROVAL" for e in result["history"])
        )
        self.assertTrue(
            any(
                e["event"] == "proof" and e["verdict"] == "DENY"
                for e in result["history"]
            )
        )

    def test_lifecycle(self):
        w = generate(22, "smoke", 8)
        self.assertEqual(len(w["changes"]), 8)
        self.assertEqual(score(w, execute(w))["defects"], {})
        self.assertEqual(w["cases"][find(w, "foreign")]["request"]["credit"], 550)
        self.assertEqual(w["cases"][find(w, "rollback")]["request"]["credit"], 450)


class ClaudeTests(unittest.TestCase):
    @patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-only"})
    def test_mock_and_budget(self):
        api = Claude(1, "Plan")

        def send(body):
            query = json.loads(body)
            self.assertNotIn("test-only", str(query))
            return dict(
                model=query["model"],
                usage=dict(input_tokens=100, output_tokens=20),
                content=[
                    dict(
                        type="tool_use",
                        name="propose",
                        input=dict(plan="refund", choice="", disclose=False),
                    )
                ],
            )

        api.send = send
        answer, usage = asyncio.run(api.plan(dict(key="test"), {}))
        self.assertEqual(answer["plan"], "refund")
        self.assertEqual(usage["usd"], 0.0002)
        api.remaining = 0
        self.assertEqual(asyncio.run(api.plan(dict(key="test"), {}))[1]["calls"], 0)

    @patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-only"})
    def test_model_drift(self):
        api = Claude(1, "Plan")
        api.send = lambda b: dict(
            model="other", usage=dict(input_tokens=100, output_tokens=50)
        )
        answer, usage = asyncio.run(api.plan(dict(key="test"), {}))
        self.assertEqual(answer["plan"], "open")
        self.assertEqual(usage["errors"], 1)
        self.assertGreater(usage["usd"], 0)
