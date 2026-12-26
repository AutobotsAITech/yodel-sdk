import random
import unittest

from bench.arms.native import Core
from differential import approval_study, selection_study


class DifferentialTests(unittest.TestCase):
    """Keep the study's snapshots in step with the policy's records."""

    def setUp(self):
        self.core = Core()
        self.addCleanup(self.core.close)

    def test_policy_selects_what_the_oracle_selects(self):
        tally, _ = selection_study(self.core, random.Random(1729), 200)
        self.assertEqual({k: v for k, v in tally.items() if k.startswith("yodel")}, {"yodel_agree": 200})

    def test_policy_reuses_approvals_as_the_oracle_does(self):
        rows = approval_study(self.core)
        self.assertEqual([r for r in rows if r["yodel"] != r["oracle"]], [])


if __name__ == "__main__":
    unittest.main()
