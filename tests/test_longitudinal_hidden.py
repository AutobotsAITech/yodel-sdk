"""The hidden refund tests pass both references and grade regressions fairly."""

import unittest
from pathlib import Path

from benchmarks.longitudinal import compare, gate, hidden

FOLDER = Path(compare.__file__).with_name("python_arm")


def python(k, old="", new=""):
    """The Python reference, optionally with one edit."""
    source = (FOLDER / f"v{k}.py").read_text()
    if old:
        assert source.count(old) == 1, old
    name = f"benchmarks.longitudinal.python_arm.v{k}"
    return gate.python_program(source.replace(old, new), name)["decide"]


class LongitudinalHidden(unittest.TestCase):
    def test_every_rule_has_three_cases_at_every_revision(self):
        hidden.check()

    def test_both_references_pass(self):
        for k in range(9):
            with self.subTest(revision=k):
                self.assertEqual(hidden.failures(python(k), k), {})
                self.assertEqual(hidden.failures(compare.yodel(k), k), {})

    def test_correct_revision_has_nothing_to_report(self):
        for k in range(1, 9):
            grade = hidden.grade(python(k - 1), python(k), k)
            self.assertEqual(grade, dict(regressed=[], missed=[], remaining=[]))

    def test_ignoring_a_ticket_is_a_miss_and_not_a_regression(self):
        for k in range(1, 9):
            with self.subTest(revision=k):
                grade = hidden.grade(python(k - 1), python(k - 1), k)
                self.assertEqual(grade["regressed"], [])
                self.assertTrue(grade["missed"])

    def test_wallet_exception_that_also_exempts_cards_is_a_regression(self):
        source = (FOLDER / "v3.py").read_text()
        self.assertIn("walletCredit", source)
        broken = python(3)

        def exempt(view):
            # Treat every card receipt as if it had a trace.
            for r in view["receipts"]:
                if "trace" in r:
                    r["trace"] = r["trace"] or "none"
            return broken(view)

        grade = hidden.grade(python(2), exempt, 3)
        self.assertEqual(grade["regressed"], ["card-trace"])
        self.assertEqual(grade["missed"], [])

    def test_seeded_python_defects_are_caught(self):
        for shard in range(gate.SHARDS):
            _, caught, missed, _ = gate.run("python", 8, shard, 100, 7)
            self.assertGreater(caught, 0)
            self.assertEqual(missed, [])


if __name__ == "__main__":
    unittest.main()
