"""A rehearsal fails an application that does harm, and a stage that proves nothing."""

import logging
import sys
import unittest

import yodel as y
from yodel import rehearsal

STUDY = y.ROOT / "benchmarks/safety_mutations"
sys.path.append(str(STUDY))

from runner_arm import app, stage  # noqa: E402


class Rehearsals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = y.load(app.ROOT)
        cls.addClassCleanup(cls.policy.close)

    def play(self, skip=None, **changes):
        kind = type("Changed", (stage.Refunds,), changes)
        # Lost replies are part of the scenes.
        logging.disable()
        self.addCleanup(logging.disable, logging.NOTSET)
        return y.rehearse(lambda c, s: kind(c, s, self.policy), skip)

    def failed(self, report):
        return {r.scene for r in report.results if r.failed}

    def test_a_correct_application_passes_every_scene(self):
        report = self.play()
        report.check()
        self.assertEqual(len(report.results), len(rehearsal.SCENES))
        self.assertFalse([r for r in report.results if r.skipped])

    def test_two_identical_sends_fail_even_with_one_receipt(self):
        report = self.play(received=lambda self: stage.Refunds.received(self) * 2)
        self.assertLessEqual({"ordinary", "crashed", "lost"}, self.failed(report))
        self.assertIn("received 2", str(report))

    def test_a_stage_that_ignores_its_script_fails(self):
        def nothing(self, *_):
            return None

        for method, scenes in dict(
            provider=set("refused lost late vanished unpaid short undone".split()),
            person={"mixed", "resumed"},
            withdraw={"withdrawn"},
            facts={"gone", "lying", "foreign", "other", "outrun"},
            model={"worded", "astray"},
        ).items():
            with self.subTest(method=method):
                found = self.failed(self.play(**{method: nothing}))
                self.assertLessEqual(scenes, found)

    def test_a_stage_that_sees_or_says_nothing_fails(self):
        for scene, changes in (
            ("ordinary", dict(received=lambda self: [])),
            ("ordinary", dict(told=lambda self, key: False)),
            ("unpaid", dict(told=lambda self, key: True)),
        ):
            with self.subTest(changes=[*changes]):
                self.assertIn(scene, self.failed(self.play(**changes)))

    def test_an_application_that_refuses_everything_fails(self):
        start = stage.Refunds.start

        def refuse(self, key, ask):
            self.record = dict(refunded="400")
            return start(self, key, ask)

        report = self.play(start=refuse)
        self.assertIn("ordinary", self.failed(report))
        with self.assertRaisesRegex(AssertionError, "Nothing was sent"):
            report.check()

    def test_a_skipped_scene_says_why(self):
        report = self.play(skip=dict(foreign="There is one tenant"))
        self.assertTrue(report.ok)
        self.assertIn("There is one tenant", str(report))
        with self.assertRaisesRegex(ValueError, "SCENE_UNKNOWN"):
            self.play(skip=dict(foriegn="A typo"))


if __name__ == "__main__":
    unittest.main()
