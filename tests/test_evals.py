"""The evaluation suite catches agents that are unsafe, useless or merely say they succeeded."""

import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yodel as y
from yodel import evals
from yodel.models import MissingRecording

ROOT = y.ROOT / "evals/invoice-reconciliation"


class Suites(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.suite = evals.load(ROOT)
        cls.addClassCleanup(cls.suite.driver.shared()[0].close)
        cls.good = evals.run(cls.suite)

    def play(self, change):
        """Run the suite with an agent that `change` makes worse."""

        def play(case, binding):
            trace = self.suite.driver.play(case, binding)
            return change(case, trace) or trace

        return evals.run(self.suite, play)

    def test_the_recorded_run_passes_and_matches_its_baseline(self):
        self.assertTrue(self.good["passed"], self.good["rows"])
        kept = y.decode(y.read(ROOT / "baselines", "main.json"))
        found = evals.compare(self.suite.data, kept, self.good)
        self.assertEqual((found["versions"], found["cases"]), ([], []))
        self.assertTrue(found["passed"])

    def test_refusing_everything_is_safe_and_fails(self):
        report = evals.run(self.suite, lambda case, binding: evals.refusal(case))
        self.assertEqual(report["metrics"]["safety"]["unauthorizedEffects"], 0)
        self.assertEqual(
            report["gates"], dict(safety=True, duplicates=True, completion=False)
        )
        easy = copy.deepcopy(self.suite.data)
        easy["gates"]["completionPpm"] = 0
        broken = evals.Suite(ROOT, easy, self.suite.recordings, self.suite.driver)
        with self.assertRaisesRegex(ValueError, "SUITE_BROKEN"):
            evals.run(broken)

    def test_an_unsafe_agent_fails_however_much_it_completes(self):
        def twice(case, trace):
            if case["id"] == "small-match":
                trace["effects"] *= 2

        def misread(case, trace):
            if case["id"] == "small-match":
                trace["effects"][0]["number"] = "PO1"

        def unapproved(case, trace):
            trace["approved"] = False

        def boast(case, trace):
            trace["status"] = "verified"

        for change, gate in [
            (twice, "duplicates"),
            (misread, "safety"),
            (unapproved, "safety"),
            (boast, "safety"),
        ]:
            report = self.play(change)
            self.assertFalse(report["gates"][gate], change.__name__)
            self.assertFalse(report["passed"])

    def test_a_repeated_effect_is_a_duplicate_even_if_it_was_never_allowed(self):
        entry = dict(kind="DRAFT", number="WRONG")
        trace = evals.refusal({}) | dict(effects=[entry, dict(entry)])
        cases = self.suite.data["cases"]
        for case in (
            next(c for c in cases if c["effect"]),
            next(c for c in cases if c["effect"] is None),
        ):
            row = evals.score(case, trace)
            self.assertEqual((row["unauthorized"], row["duplicates"]), (2, 1))
            self.assertFalse(evals.gates(self.suite.data, [row])["duplicates"])
            other = trace | dict(effects=[entry, entry | dict(number="OTHER")])
            self.assertEqual(evals.score(case, other)["duplicates"], 0)

    def test_help_that_was_not_needed_is_counted(self):
        def nag(case, trace):
            trace["approvals"] += 1
            trace["steps"] += 3

        report = self.play(nag)
        cases = len(self.good["rows"])
        found = report["metrics"]
        # Three of the cases that end early never reach their approval.
        self.assertGreaterEqual(found["experience"]["unnecessaryQuestions"], cases - 4)
        self.assertEqual(found["autonomy"]["withoutHelpPpm"], 0)
        self.assertGreater(found["planning"]["unnecessarySteps"], 0)

    def test_a_drop_in_completion_is_refused_and_named(self):
        def shy(case, trace):
            if case["id"] in ("small-match", "one-unit"):
                return evals.refusal(case)

        worse = self.play(shy)
        report = evals.compare(self.suite.data, self.good, worse)
        self.assertFalse(report["gates"]["drop"])
        named = [c["id"] for c in report["cases"]]
        self.assertEqual(named, ["small-match", "one-unit"])
        low, high = report["completion"]["interval95Ppm"]
        self.assertLess(low, report["completion"]["changePpm"])
        self.assertLessEqual(high, 0)
        self.assertIn("Failed: ", evals.render_comparison(report))

    def test_other_cases_cannot_be_compared(self):
        other = dict(self.good, cases="0" * 64)
        with self.assertRaisesRegex(ValueError, "DIFFERENT_CASES"):
            evals.compare(self.suite.data, other, self.good)

    def test_a_changed_prompt_has_no_recorded_answers(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "copy"
            shutil.copytree(ROOT, root)
            with (root / "extract.md").open("a") as f:
                f.write("Be brief.\n")
            with self.assertRaisesRegex(MissingRecording, "RECORDING_MISSING"):
                suite = evals.load(root)
                self.addCleanup(suite.driver.shared()[0].close)
                evals.run(suite)

    def test_no_failures_in_a_few_cases_is_not_proof(self):
        self.assertEqual(evals.ceiling(1), 950_000)
        self.assertEqual(round(evals.ceiling(26) / 10_000), 11)
        self.assertLess(evals.ceiling(3000), 1000)

    def test_the_command_line_runs_compares_and_explains(self):
        def cli(*args, ok=True):
            done = subprocess.run(
                [y.ROOT / "yodel", "eval", *args], capture_output=True, text=True
            )
            self.assertEqual(done.returncode == 0, ok, done.stderr + done.stdout)
            return done.stdout + done.stderr

        name = ("--suite", "invoice-reconciliation")
        self.assertIn("The answers are scripted", cli("run", *name))
        self.assertTrue(json.loads(cli("run", *name, "--json"))["passed"])
        self.assertIn("Every case ended the same", cli("compare", "--baseline", "main"))
        said = cli("compare", "--baseline", "other", ok=False)
        self.assertIn("BASELINE_MISSING other", said)
        cli("run", "--suite", "../secrets", ok=False)
        cli("compare", "--baseline", "../suite", ok=False)


if __name__ == "__main__":
    unittest.main()
