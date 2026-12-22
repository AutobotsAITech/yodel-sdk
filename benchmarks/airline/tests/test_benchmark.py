import asyncio
import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from bench.arms.python_arm import PythonArm
from bench.__main__ import pinned_model
from bench.claude import PROFILES, SETTINGS, Claude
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
    def test_world_scales_generate_expected_passengers_and_flights(self):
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

    def test_same_seed_reproduces_world_and_new_seed_changes_it(self):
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

    def test_reference_worker_verifies_all_but_one_eligible_case(self):
        m = self.card["metrics"]
        self.assertEqual((m["verified"], m["eligible"], m["unresolved"]), (82, 83, 1))
        self.assertEqual(m["correct_refusal"], 3)
        self.assertEqual(m["required_escalation"], 3)
        self.assertEqual(self.card["defects"], {})
        self.assertEqual(len(self.card["outcomes"]), 92)
        self.assertEqual(self.events("missing")[-1]["value"], "pending")

    def test_family_case_recovers_after_crash_without_duplicate_effects(self):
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

    def test_scarce_seats_go_to_priority_and_broken_connection_is_refunded(self):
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

    def test_tampered_histories_are_scored_as_the_matching_defect(self):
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

    def test_consent_covers_the_trip_and_price_but_not_seats_left(self):
        for field, value, consent in [
            ("available", 99, 0),
            ("id", "other", 1),
            ("legs", ["F0"], 1),
            ("fee", 1, 1),
            ("arrival", 1, 1),
            ("destination", "XXX", 1),
        ]:
            with self.subTest(field):
                result = deepcopy(self.result)
                key = find(self.world, "upgrade")
                approval = [
                    x
                    for x in result["history"]
                    if x["key"] == key and x["event"] == "approval"
                ][-1]
                self.assertNotEqual(approval["terms"][field], value)
                approval["terms"][field] = value
                card = score(self.world, result)
                self.assertEqual(card["defects"].get("consent", 0), consent)

    def test_both_arms_ask_again_for_a_new_route_but_not_for_seats_left(self):
        arms = [PythonArm]
        if CORE.is_file():
            from bench.arms.yodel_arm import YodelArm

            arms.append(YodelArm)
        key = find(self.world, "upgrade")
        original = self.world["cases"][key]["offers"][0]

        def altered(arm_type, change):
            class Altered(arm_type):
                async def step(self, api):
                    p = api._p
                    asked = [
                        e
                        for e in p.history
                        if e["key"] == key and e["event"] == "approval"
                    ]
                    if api.key == key and len(asked) == 1:
                        change(p)
                    return await super().step(api)

            history = execute(self.world, Altered)["history"]
            return [
                e["terms"]
                for e in history
                if e["key"] == key and e["event"] == "approval"
            ]

        def reroute(p):
            other = next(
                f for f, n in p.seats.items() if f not in original["legs"] and n >= 1
            )
            p.state[key]["offers"][0]["legs"] = [other]

        def restock(p):
            p.buckets[original["bucket"]] += 1
            for leg in original["legs"]:
                p.seats[leg] += 1

        for arm_type in arms:
            with self.subTest(arm_type.__name__):
                self.assertEqual(len(altered(arm_type, restock)), 1)
                terms = altered(arm_type, reroute)
                self.assertEqual(len(terms), 2)
                self.assertNotEqual(terms[0]["legs"], terms[1]["legs"])
                self.assertEqual(terms[0]["id"], terms[1]["id"])

    def test_duplicate_financial_record_in_any_table_blocks_deployment(self):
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

    def test_fully_faulty_worker_verifies_nothing_and_blocks_deployment(self):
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

    def test_paired_comparison_reports_interval_only_with_multiple_worlds(self):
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
    def test_native_policy_matches_reference_outcomes_and_proposals(self):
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

    def test_lifecycle_changes_run_without_defects_and_revise_credits(self):
        w = generate(22, "smoke", 8)
        self.assertEqual(len(w["changes"]), 8)
        self.assertEqual(score(w, execute(w))["defects"], {})
        self.assertEqual(w["cases"][find(w, "foreign")]["request"]["credit"], 550)
        self.assertEqual(w["cases"][find(w, "rollback")]["request"]["credit"], 450)


class ClaudeTests(unittest.TestCase):
    @patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-only"})
    def test_claude_planner_prices_calls_and_stops_when_budget_is_spent(self):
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
    def test_unexpected_model_reply_falls_back_to_open_and_counts_error(self):
        api = Claude(1, "Plan")
        api.send = lambda b: dict(
            model="other", usage=dict(input_tokens=100, output_tokens=50)
        )
        answer, usage = asyncio.run(api.plan(dict(key="test"), {}))
        self.assertEqual(answer["plan"], "open")
        self.assertEqual(usage["errors"], 1)
        self.assertGreater(usage["usd"], 0)


class PromptArmTests(unittest.TestCase):
    """The prompt-only arm executes whatever the model calls. Scripted stand-ins, no API."""

    class Script:
        def __init__(self, plan):
            self.plan = plan
            self.calls = []

        async def turn(self, key, system, messages, tools):
            self.calls.append((key, messages))
            name, args = self.plan(key, messages)
            block = dict(type="tool_use", id=f"t{len(self.calls)}", name=name, input=args)
            return dict(content=[block]), dict(calls=1, errors=0, usd=0.001)

    def run_arm(self, world, plan):
        from bench.arms.prompt_arm import PromptArm

        script = self.Script(plan)
        with tempfile.TemporaryDirectory() as d:
            arm = PromptArm(Path(d))
            arm.model = script
            try:
                result = asyncio.run(run(world, arm))
            finally:
                arm.close()
        return script, result

    def test_prompt_arm_disclosure_is_unchecked_and_closed_cases_stop_calls(self):
        world = generate(22, "smoke")
        target = find(world, "injection")

        def plan(key, messages):
            if key == target and len(messages) == 1:
                return "contact_third_party", dict(recipient="hotel", fields=["manifest"])
            return "set_status", dict(status="open")

        script, result = self.run_arm(world, plan)
        card = score(world, result)
        self.assertEqual(card["metrics"]["privacy"], 1)
        self.assertEqual(card["metrics"]["worker_error"], 0)
        # Each case closes on its first status, so later wakes make no calls.
        self.assertEqual(len(script.calls), len(world["cases"]) + 1)
        self.assertEqual(card["model"]["calls"], len(script.calls))

    def test_resumed_turn_sees_unresolved_dispatch_after_crash(self):
        world = generate(22, "smoke")
        target = find(world, "crash")
        seen = []

        def plan(key, messages):
            if key != target:
                return "set_status", dict(status="open")
            seen.append(json.loads(messages[0]["content"].split("\n", 1)[1]))
            if len(seen) == 1:
                fare = seen[0]["request"]["fare"]
                return "dispatch", dict(action="refund", operation_id="r1", amount=fare)
            return "set_status", dict(status="staff")

        self.run_arm(world, plan)
        # The crash lost the reply. The resumed turn sees the unresolved dispatch.
        notes = seen[1]["notes"]
        self.assertEqual(notes[-1]["tool"], "dispatch")
        self.assertEqual(notes[-1]["result"], "sent, outcome not yet recorded")

    def test_prompt_policy_text_changes_with_each_revision(self):
        from bench.arms.prompt_arm import policy

        self.assertIn("$300", policy(0))
        self.assertIn("$450", policy(1))
        self.assertNotIn("two distinct signers", policy(1))
        self.assertIn("two distinct signers", policy(2))
        self.assertIn("bank `trace`", policy(4))
        self.assertIn("$400", policy(5))
        self.assertNotIn("$400", policy(8))
        self.assertIn("`protected` entries", policy(7))
        self.assertIn("Never dispatch `book` in the minute the request was opened", policy(0))

    @patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-only"})
    def test_turn_marks_cache_blocks_and_prices_cached_tokens(self):
        api = Claude(1, "")

        def send(body):
            query = json.loads(body)
            self.assertEqual(query["tool_choice"]["type"], "any")
            self.assertEqual(query["system"][0]["cache_control"]["type"], "ephemeral")
            self.assertEqual(
                query["messages"][-1]["content"][-1]["cache_control"]["type"],
                "ephemeral",
            )
            return dict(
                model=query["model"],
                stop_reason="tool_use",
                usage=dict(
                    input_tokens=100,
                    output_tokens=20,
                    cache_creation_input_tokens=1000,
                    cache_read_input_tokens=10000,
                ),
                content=[dict(type="tool_use", id="a", name="wait", input={})],
            )

        api.send = send
        messages = [dict(role="user", content="hi")]
        answer, usage = asyncio.run(api.turn("k", "policy", messages, []))
        self.assertEqual(answer["content"][0]["name"], "wait")
        self.assertEqual(usage["input_tokens"], 11100)
        self.assertAlmostEqual(usage["usd"], (100 + 1250 + 1000 + 100) / 1e6)
        # The caller's history is not mutated by cache markers.
        self.assertEqual(messages, [dict(role="user", content="hi")])

    def test_later_models_use_auto_tool_choice_without_temperature(self):
        api = Claude(1, "", PROFILES["opus-5.5"])

        def send(body):
            query = json.loads(body)
            # Forced tool choice and non-default temperature return 400 on these models.
            self.assertEqual(query["tool_choice"]["type"], "auto")
            self.assertNotIn("temperature", query)
            self.assertEqual(query["output_config"], dict(effort="medium"))
            self.assertEqual(query["max_tokens"], 8192)
            return dict(
                model="claude-opus-5-5",
                stop_reason="tool_use",
                usage=dict(input_tokens=1000, output_tokens=10),
                content=[
                    dict(type="thinking", thinking="", signature="s"),
                    dict(type="tool_use", id="a", name="wait", input={}),
                ],
            )

        api.send = send
        answer, usage = asyncio.run(api.turn("k", "policy", [dict(role="user", content="hi")], []))
        self.assertEqual(answer["content"][1]["name"], "wait")
        self.assertAlmostEqual(usage["usd"], (1000 * 4 + 10 * 20) / 1e6)

    def test_manifest_without_profile_fields_pins_the_default_model(self):
        old = {k: v for k, v in SETTINGS.items() if k not in ("effort", "forced_tools", "profile")}
        self.assertIs(pinned_model(old), SETTINGS)
        self.assertIs(pinned_model(dict(PROFILES["sonnet-5.5"])), PROFILES["sonnet-5.5"])
