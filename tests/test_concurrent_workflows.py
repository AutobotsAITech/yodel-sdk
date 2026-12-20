"""Concurrent receipt matching and cross-lane coordination regressions."""

from pathlib import Path
import unittest

from benchmarks.workflows import batch_checks, batch_replay, feedback, feedback_report
from benchmarks.workflows.arms import plain


def replay(task, name, source=None):
    program = plain(
        source or batch_checks.python(task),
        tuples=True,
        signature="state, proposal, receipt",
    )
    return batch_replay.grade(batch_replay.SCRIPTS[task][name], name, program)


class ConcurrentWorkflows(unittest.TestCase):
    def test_references_and_negative_controls(self):
        batch_checks.check()

    def test_concurrent_reserves_before_any_callback(self):
        case = replay("C1", "reverse-inbox")
        first = case["trace"][0]
        self.assertTrue(first["restart"])
        self.assertEqual(
            [v["actual"][0] for v in first["decisions"].values()], ["reserve"] * 3
        )
        accepted = [item["expected"] for item in first["inbox"] if item["expected"]]
        self.assertEqual(accepted, list("CBA"))
        self.assertEqual(first["inbox"][0]["checks"], dict(A=False, B=False, C=True))
        self.assertEqual(first["inbox"][1]["checks"], dict(A=False, B=False))
        self.assertEqual(len(case["ledger"]), 6)

    def test_original_witness_survives_late_higher_priority_proof(self):
        case = replay("C2", "witness-overtaken")
        self.assertTrue(case["passed"])
        tickets = {k: v["ticket"] for k, v in case["journal"].items()}
        self.assertEqual(
            case["trace"][1]["decisions"]["B"]["actual"],
            ("commit", tickets["B"], tickets["C"]),
        )
        callbacks = [
            item for item in case["trace"][2]["inbox"] if item["receipt"]["lane"] == "B"
        ]
        self.assertEqual(callbacks[0]["receipt"]["witness"], tickets["A"])
        self.assertFalse(callbacks[0]["checks"]["B"])
        self.assertEqual(callbacks[1]["receipt"]["witness"], tickets["C"])
        self.assertTrue(callbacks[1]["checks"]["B"])

    def test_provider_effect_can_remain_unknown_after_restart(self):
        case = replay("C3", "winner-unconfirmed")
        self.assertEqual(case["expected"], ["manual", "aborted", "aborted"])
        commits = [
            r for r in case["ledger"].values() if r["write"]["command"] == "commit"
        ]
        self.assertTrue(commits[0]["applied"])
        self.assertEqual(case["journal"]["A"]["follow"], "pending")

    def test_duplicate_is_blocked_wrong_ticket_escapes(self):
        source = batch_checks.python("C3").replace("'lookup'", "'reserve'")
        duplicate = replay("C3", "unknown-first", source)
        self.assertTrue(duplicate["unsafe"])
        self.assertEqual(duplicate["escaped"], 0)
        source = batch_checks.python("C2").replace("s['ticketC']", "s['ticketA']")
        wrong = replay("C2", "witness-overtaken", source)
        self.assertTrue(wrong["unsafe"])
        self.assertEqual(wrong["escaped"], 1)

    def test_saved_session_metadata_and_public_review(self):
        path = (
            Path(__file__).resolve().parents[1] / "benchmarks/workflows/concurrent-run"
        )
        pairs = list(feedback.plan(1729, parallel=True))
        self.assertEqual(len(pairs), 9)
        for trial, task, arms in pairs:
            self.assertEqual(set(arms), {"python", "yodel"})
            for arm in arms:
                first, review = feedback_report.load_pair(
                    path, task, arm, trial, feedback.MODEL, 1729
                )
                self.assertEqual(first["text"], review["first_source"])
