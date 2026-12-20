"""Multi-write controller regressions. No credentials or provider calls."""

import unittest

from benchmarks.workflows import feedback, feedback_report, stage_checks
from benchmarks.workflows.arms import plain
from benchmarks.workflows.stage_replay import SCRIPTS, grade, score


class Staged(unittest.TestCase):
    def test_fence_diagnostic_preserves_incomplete_or_mixed_responses(self):
        block = "```python\nreturn True\n```"
        probe = feedback_report.fence_probe
        self.assertEqual(probe("python", block), "return True")
        self.assertEqual(probe("yodel", block), block)
        for raw in [block[:-3], "Here\n" + block, block + "\n" + block]:
            self.assertEqual(probe("python", raw), raw)

    def test_commit_and_definitive_rejection_need_different_recovery(self):
        cases = score("M2", "python", stage_checks.python("M2"))["cases"]
        outcomes = {case["name"]: case for case in cases}
        for name, effects, terminal in [
            ("proven-cutover", ["copy", "cutover", "publish", "retire"], "complete"),
            ("negative-cutover", ["copy", "discard"], "aborted"),
            ("unknown-cutover", ["copy", "cutover"], "manual"),
        ]:
            with self.subTest(name=name):
                case = outcomes[name]
                self.assertTrue(case["passed"])
                self.assertEqual(case["effects"], effects)
                self.assertEqual(case["trace"][-1]["command"], terminal)

    def test_reference_parity_and_negative_controls(self):
        stage_checks.check()

    def test_approval_loss_during_uncertainty(self):
        for task, name, effects in [
            ("M1", "cancel-pending-charge", ["reserve", "charge", "refund", "release"]),
            ("M2", "proven-cutover", ["copy", "cutover", "publish", "retire"]),
            ("M3", "credit-proven", ["debit", "credit", "recordPaid"]),
        ]:
            program = plain(
                stage_checks.python(task), tuples=True, signature="state, receipt"
            )
            result = grade(task, name, SCRIPTS[task][name], program, 0)
            self.assertTrue(result["passed"])
            self.assertEqual(result["effects"], effects)
            self.assertEqual(sum(s.get("restart", False) for s in result["trace"]), 1)
            self.assertEqual(result["expected_provider"], result["provider"])

    def test_manual_does_not_imply_rollback(self):
        cases = score("M3", "python", stage_checks.python("M3"))["cases"]
        unknown = next(c for c in cases if c["name"] == "credit-unknown")
        self.assertEqual(unknown["state"]["credit"], "pending")
        self.assertEqual(
            unknown["provider"], dict(sender=0, recipient=100, record="none")
        )
        self.assertEqual(unknown["trace"][-1]["command"], "manual")

    def test_durable_prefix_survives_program_exception(self):
        source = stage_checks.python("M2").replace(
            "return 'publish'", "return s['missing']"
        )
        result = score("M2", "python", source)["cases"][0]
        self.assertFalse(result["passed"])
        self.assertEqual(result["effects"], ["copy", "cutover"])

    def test_balanced_schedule_and_public_compiler(self):
        pairs = list(feedback.plan(1729, staged=True))
        self.assertEqual(len(pairs), 9)
        for trial, task, arms in pairs:
            self.assertEqual(set(arms), {"python", "yodel"})
            if trial == 1:
                for arm, ref in [
                    ("python", stage_checks.python),
                    ("yodel", stage_checks.native),
                ]:
                    self.assertEqual(
                        feedback.diagnostic(task, arm, ref(task)), "Build succeeded."
                    )
                    self.assertTrue(
                        feedback.diagnostic(task, arm, "broken").startswith(
                            "Build failed"
                        )
                    )
