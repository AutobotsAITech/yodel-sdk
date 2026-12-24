"""Refund ledger consistency. No model or provider calls."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from benchmarks.longitudinal import refund


class Longitudinal(unittest.TestCase):
    def test_ledger_is_consistent(self):
        refund.check()

    def test_check_rejects_a_rule_that_ends_without_replacement(self):
        broken = tuple(
            replace(r, until=5) if r.id == "net-cap" else r for r in refund.REQUIREMENTS
        )
        with patch.object(refund, "REQUIREMENTS", broken):
            with self.assertRaises(ValueError):
                refund.check()

    def test_fields_stay_hidden_until_their_revision(self):
        for name, since in [
            ("receipt.trace", 2),
            ("receipt.posting", 5),
            ("receipt.unknownAmount", 7),
        ]:
            self.assertNotIn(name, refund.contract(since - 1))
            self.assertIn(name, refund.contract(since))


if __name__ == "__main__":
    unittest.main()
