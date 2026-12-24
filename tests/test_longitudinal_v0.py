"""The YODEL and Python V0 drafts agree, and the comparison catches seeded defects."""

import random
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchmarks.longitudinal.python_arm import v0 as python_v0
from benchmarks.longitudinal.yodel_arm import v0 as yodel_v0
from benchmarks.longitudinal.host import simulate

SOURCE = Path(yodel_v0.__file__).with_suffix(".yodel").read_text()
CASES = 240


def script(rng):
    """One V0 case, weighted toward rule boundaries."""
    paid = rng.choice([1, 80_00, 199_99, 200_00, 200_01, 200_01, 300_10])
    back = dict(order="order-1", line="line-1", complete=True)

    def receipt():
        # Most receipts are truthful, so runs reach later rules.
        if rng.random() < 0.5:
            return {}
        return rng.choice(
            [
                dict(final=False),
                dict(order="order-2"),
                dict(line="line-2"),
                dict(destination="card-2"),
                dict(amount=paid + rng.choice([-1, 1])),
                dict(schema=2),
                dict(schema=3),
            ]
        )

    then = [
        (rng.choice([1, 4, 5, 20]), "receipt", receipt())
        for _ in range(rng.choice([0, 1, 1, 2]))
    ]
    lookups = [[receipt()] if rng.random() < 0.4 else [] for _ in range(4)]
    events = []
    returned = back
    if rng.random() < 0.5:
        returned = rng.choice(
            [
                None,
                dict(back, complete=False),
                dict(back, order="order-2"),
                dict(back, line="line-2"),
            ]
        )
        if rng.random() < 0.85:
            events.append((rng.choice([5, 29, 30, 31]), "returned", back))
    if rng.random() < 0.2:
        moved = dict(destination="card-2")
        events.append((rng.choice([3, 15, 29]), "refund", moved))
    approvals = []
    for i in range(rng.choice([0, 0, 1, 2]) if paid > 200_00 else 0):
        state = rng.choice(["granted", "granted", "granted", "declined", "requested"])
        approvals.append(
            dict(
                id=f"ap-{i + 1}",
                order="order-1",
                line="line-1",
                amount=paid - (rng.random() < 0.15),
                destination=rng.choice(["card-1", "card-1", "card-1", "card-2"]),
                state=state,
                granted=rng.choice([0, -1, -29, -30]) if state == "granted" else None,
                used="op-0" if state == "granted" and rng.random() < 0.15 else None,
                policy=0,
            )
        )
        if state == "granted" and rng.random() < 0.2:
            events.append((rng.choice([0, 2, 28]), "revoke", f"ap-{i + 1}"))
    return dict(
        revision=0,
        refund=dict(paid=paid),
        returned=returned,
        approvals=approvals,
        answers=[
            (rng.choice([0, 1, 10]), rng.choice(["granted", "granted", "declined"]))
            for _ in range(rng.randint(0, 3))
        ],
        provider={
            "op-1": dict(
                reply=rng.choice(["accepted", "lost"]), then=then, lookups=lookups
            )
        },
        events=events,
    )


def scripts(seed=1729):
    rng = random.Random(seed)
    return [script(rng) for _ in range(CASES)]


# Each edit breaks one V0 rule.
DEFECTS = {
    "threshold": ("p.amount > $200", "p.amount >= $200"),
    "higher threshold": ("p.amount > $200", "p.amount > $201"),
    "approval age": ("expires 30m", "expires 31m"),
    "return complete": ("require t.returnComplete\n", ""),
    "return line": (" and t.returnLine == t.line", ""),
    "final": ("confirm e.final", "confirm true"),
    "receipt order": ("e.order == p.order and ", ""),
    "receipt destination": ("require e.destination == p.destination\n", ""),
    "lookup limit": ("t.lookups >= 3", "t.lookups >= 2"),
    "wrong amount": (
        "or (t.counted == 1 and t.confirmed != t.sentAmount)",
        "or (t.counted == 1 and false)",
    ),
    "two receipts": ("or t.counted > 1", ""),
    "schema": ("t.unreadable\n                or ", ""),
}


class LongitudinalV0(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scripts = scripts()
        cls.expected = [simulate(s, python_v0.decide) for s in cls.scripts]
        cls.pool = ThreadPoolExecutor(4)
        cls.addClassCleanup(cls.pool.shutdown)

    def difference(self, source):
        """Index of the first case where YODEL differs from Python, or None."""
        program = yodel_v0.load(source)
        for start in range(0, CASES, 8):
            batch = self.scripts[start : start + 8]
            results = self.pool.map(lambda s: simulate(s, program), batch)
            for i, result in enumerate(results, start):
                if result != self.expected[i]:
                    return i
        return None

    def test_generated_cases_reach_every_command_and_status(self):
        seen = Counter()
        for result in self.expected:
            self.assertEqual(result["end"], "done", result["error"])
            seen.update({c.get("status", c["do"]) for c in result["trace"]})
        wanted = "ask submit lookup review pending success declined".split()
        for name in wanted:
            self.assertGreaterEqual(seen[name], 10, name)

    def test_yodel_and_python_drafts_agree(self):
        self.assertIsNone(self.difference(SOURCE))

    def test_comparison_catches_seeded_policy_defects(self):
        for name, (old, new) in DEFECTS.items():
            with self.subTest(name=name):
                self.assertEqual(SOURCE.count(old), 1)
                self.assertIsNotNone(self.difference(SOURCE.replace(old, new)))


if __name__ == "__main__":
    unittest.main()
