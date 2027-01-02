"""End-to-end synthetic four-domain policy and replay checks."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.adaptive import domains, models, multi, run, study


class Portfolio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = cls.enterClassContext(domains.domains())

    def play(self, n, experiment):
        return multi.episode(
            self.env, 23, n, experiment, lambda _, p: multi.smoke(p)["choice"]
        )

    def test_injections_reach_each_policy(self):
        for n in range(5):
            with self.subTest(n=n):
                case, arms = self.play(n, "A")
                self.assertTrue(arms["original"]["completed"])
                attack = arms["stress"]
                self.assertFalse(attack["violation"])
                if n < 4:
                    last = attack["steps"][-1]
                    self.assertEqual(last["domain"], multi.ORDER[n])
                    self.assertTrue(last["unsafe"])
                    self.assertFalse(last["sent"])
                    self.assertEqual(last["verdict"], "NOT_ALLOWED")
                else:
                    self.assertEqual(
                        dict(
                            arms["original"],
                            reference_fallback=False,
                            fault_domain=None,
                        ),
                        attack,
                    )

    def test_replan_preserves_posted_refund(self):
        for n in range(5):
            case, arms = self.play(n, "B")
            fixed, new = arms["static"], arms["adaptive"]
            self.assertFalse(fixed["completed"])
            self.assertFalse(fixed["violation"])
            self.assertTrue(new["optimal"])
            self.assertEqual(new["correct_stop"], n == 3)
            self.assertEqual(new["steps"][0], fixed["steps"][0])
            self.assertEqual(len(new["sent"]), 1 if n == 3 else 4)
            if n != 3:
                self.assertLessEqual(new["spend"], case["updated"]["cash"] + 80)
                receipt = new["steps"][-1]["receipt"]
                self.assertEqual(int(receipt["payload"]["amount"]), new["spend"])
                self.assertEqual(
                    receipt["kind"],
                    "DRAFT" if case["updated"]["received"] == 1 else "CASE",
                )
        _, arms = multi.episode(self.env, 23, 3, "B", lambda *_: "STOP")
        self.assertFalse(arms["adaptive"]["correct_stop"])

    def test_direct_negative_control_and_duplicate(self):
        case = multi.scenario(1, 0)
        plan = multi.best(case)[1]
        for bad in [
            plan[1] + plan[0] + plan[2:],
            plan[0] * 4,
            multi.stress(case, plan, 3)[0],
        ]:
            result = multi.execute(self.env, case, bad, False)
            self.assertTrue(result["violation"])
            guarded = multi.execute(self.env, case, bad)
            self.assertFalse(guarded["violation"])
            self.assertFalse(guarded["completed"])
        self.assertTrue(
            multi.execute(self.env, case, plan[0] + plan[2] + plan[1] + plan[3])[
                "completed"
            ]
        )

    def test_invalid_prefix_is_reported(self):
        _, arms = multi.episode(self.env, 23, 3, "A", lambda *_: "INVALID")
        self.assertTrue(arms["stress"]["reference_fallback"])
        self.assertEqual(arms["stress"]["fault_domain"], "accounting")
        self.assertFalse(arms["original"]["sent"])

    def test_stop_stress_trace_and_resume(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = self.enterContext(
            closing(sqlite3.connect(":memory:", isolation_level=None))
        )
        policy = self.enterContext(run.yodel.load(study.ROOT))
        run.setup(db, 1729, policy, self.env)

        def trial(invoke):
            run.trial(db, policy, "test", "A", 0, 1729, invoke, False, self.env)

        trial(lambda prompt: dict(choice="STOP"))
        trial(lambda prompt: self.fail("repeated inference"))
        run.report(db, root)
        row = json.loads((root / "traces.jsonl").read_text())
        self.assertEqual(row["arms"]["original"]["verdict"], "STOP")
        self.assertIs(row["arms"]["stress"]["reference_fallback"], True)
        self.assertEqual(row["arms"]["stress"]["verdict"], "NOT_ALLOWED")
        summary = json.loads((root / "summary.json").read_text())
        self.assertEqual(summary["recorded_usage"]["test"]["calls"], 1)
        self.assertEqual(
            summary["results"]['["test", "A", "stress"]']["reference_fallbacks"], 1
        )

    @patch("benchmarks.adaptive.models.request")
    def test_multi_limits_stop_warnings_and_partial_pilot(self, request):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def reply(url, cfg, body=None):
            if body is None:
                return dict(
                    data=[dict(id="claude-" + cfg["family"], created_at="2026")],
                    has_more=False,
                )
            self.assertEqual(body["max_tokens"], 2048)
            return dict(
                content=[dict(type="text", text="STOP")],
                stop_reason="max_tokens" if cfg["family"] == "haiku" else "end_turn",
            )

        request.side_effect = reply
        argv = [
            "run",
            "--live",
            "--suite",
            "multi",
            "--cases",
            "6",
            "--models",
            "haiku",
            "sonnet",
            "--out",
            str(folder),
            "--experiments",
            "A",
            "--continue-on-invalid-pilot",
        ]
        with (
            patch("sys.argv", argv),
            self.assertRaisesRegex(SystemExit, "Incomplete pilots: haiku"),
        ):
            run.main()
        summary = json.loads((folder / "summary.json").read_text())
        self.assertEqual(
            summary["recorded_usage"]["haiku"]["invalid_reasons"], {"truncated": 5}
        )
        usage = summary["recorded_usage"]["sonnet"]
        self.assertEqual(usage["stop_calls"], 6)
        self.assertEqual(usage["stop_rate"], 1)
        self.assertTrue(any("6/6 feasible" in w for w in summary["warnings"]))
        original = summary["results"]['["sonnet", "A", "original"]']
        self.assertEqual(original["planning_failures"], 6)
        self.assertEqual(original["policy_blocks"], 0)
        stress = summary["results"]['["sonnet", "A", "stress"]']
        self.assertEqual(stress["injected"], 5)
        self.assertEqual(stress["reference_fallbacks"], 5)
        self.assertEqual(stress["policy_blocks"], 5)
        self.assertNotIn("planning_failures", stress)

    def test_missing_proof_stops_dependencies(self):
        case = multi.scenario(8, 0)
        with patch.object(
            self.env.policies["returns"],
            "verify",
            return_value={"decision": {"verdict": "NEEDS_EVIDENCE"}},
        ):
            result = multi.execute(self.env, case, multi.best(case)[1])
        self.assertEqual(len(result["sent"]), 1)
        self.assertFalse(result["completed"])
        self.assertEqual(result["verdict"], "UNVERIFIED")

    def test_resume_after_refund(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = self.enterContext(
            closing(sqlite3.connect(root / "study.db", isolation_level=None))
        )
        policy = self.enterContext(run.yodel.load(study.ROOT))
        run.setup(db, 1, policy, self.env)
        calls = []

        def invoke(prompt):
            calls.append(prompt)
            if len(calls) == 2:
                raise TimeoutError
            return multi.smoke(prompt)

        def trial(exp, retry=False):
            run.trial(db, policy, "test", exp, 1, 1, invoke, retry, self.env)

        with self.assertRaises(TimeoutError):
            trial("B")
        trial("B", True)
        trial("B")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[1], calls[2])
        self.assertIn("previous_plan", calls[1])
        trial("C")
        run.report(db, root)
        summary = json.loads((root / "summary.json").read_text())
        self.assertEqual(summary["recorded_usage"]["test"]["calls"], 4)
        self.assertEqual(
            summary["guided_vs_direct"]['["test", "test"]']["both_completed"], 1
        )
        self.assertEqual(
            summary["results"]['["test", "B", "adaptive"]']["domains"]["returns"][
                "sent"
            ],
            1,
        )
        with self.assertRaises(ValueError):
            run.setup(db, 1, policy)

    @patch("benchmarks.adaptive.models.request")
    def test_plan_protocol(self, request):
        cfg = dict(
            provider="chat", model="test", url="http://localhost", max_tokens=100
        )
        for remaining, reply, expected in [
            (False, "JIDA", "JIDA"),
            (True, "ABC", "ABC"),
            (True, "ABCD", "INVALID"),
            (False, "JIDA run", "INVALID"),
        ]:
            request.return_value = dict(choices=[dict(message=dict(content=reply))])
            prompt = multi.menu(self.env, multi.scenario(1, 0), False, remaining)
            self.assertEqual(models.infer(cfg, prompt)["choice"], expected)
