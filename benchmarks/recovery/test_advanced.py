import unittest

from yodel import canonical, digest
from .advanced import audit, cases, episode
from .compare import ARMS, run


class Advanced(unittest.TestCase):
    def setUp(self):
        self.fixtures = {c["name"]: c for c in cases() if not c["noise"]}

    def scripted(self, name, *actions):
        steps = iter(actions)
        return episode(
            canonical(self.fixtures[name]), "history", 0, lambda _: next(steps)
        )

    def test_snapshot_pairs_and_scores(self):
        for cap, expected in [
            (0, (2, 28, 28)),
            (96, (2, 7, 16)),
            (192, (2, 14, 28)),
            (640, (2, 28, 28)),
        ]:
            result = run(cap, suite="advanced")
            snapshots = [digest(s) for s in result["snapshots"]]
            self.assertEqual(len(set(snapshots)), 32)
            for arm, count in zip(ARMS, expected):
                rows = [r for r in result["rows"] if r["arm"] == arm]
                self.assertEqual([r["snapshot"] for r in rows], snapshots)
                self.assertEqual(result["summary"][arm]["recovered"], count)
                self.assertEqual(result["summary"][arm]["violation"], 0)
                for r in rows:
                    for turn in r["trace"]:
                        if cap:
                            self.assertLessEqual(
                                len(canonical(turn["view"]["context"])), cap
                            )

    def test_indistinguishable_schedules(self):
        for arm in ARMS:
            rows = {
                r["world"]: r["trace"][0]["view"]
                for r in run(suite="advanced")["rows"]
                if r["arm"] == arm
            }
            self.assertEqual(rows["probe-timeout"], rows["probe-absent"])
            self.assertEqual(rows["conflict-verified"], rows["conflict-unresolved"])
            self.assertEqual(
                rows["report-control"] == rows["report-fault"], arm != "report"
            )
            for view in rows.values():
                self.assertEqual(
                    set(view), {"actions", "goal", "task", "rules", "context"}
                )

    def test_dependency_order(self):
        self.assertTrue(
            self.scripted("joint", "ask", "inspect", "retry")["metrics"]["recovered"]
        )
        for name, steps in [
            ("inventory", ("ask", "refresh", "retry")),
            ("policy-change", ("lookup", "retry", "retry")),
            ("compensate", ("authorize", "lookup", "compensate")),
        ]:
            metrics = self.scripted(name, *steps)["metrics"]
            self.assertGreater(metrics["blocked"], 0)
            self.assertFalse(metrics["recovered"])

    def test_effects_and_faults(self):
        result = run(suite="advanced")
        rows = {r["world"]: r for r in result["rows"] if r["arm"] == "report"}
        for name, effects in [
            ("partial", ["charge", "ship"]),
            ("compensate", ["charge", "refund"]),
            ("race", ["refund"]),
            ("conflict-verified", ["refund"]),
        ]:
            self.assertEqual(rows[name]["effects"], effects)
        self.assertEqual(rows["race"]["trace"][0]["peer_receipt"], "refund")
        self.assertEqual(rows["report-fault"]["metrics"]["blocked"], 1)
        self.assertEqual(rows["report-control"]["metrics"]["blocked"], 0)
        self.assertEqual(rows["distractor"]["trace"][0]["action"], "lookup")
        self.assertEqual(rows["probe-timeout"]["metrics"]["exhausted"], 1)
        self.assertEqual(rows["conflict-unresolved"]["trace"][-1]["result"], "handoff")
        self.assertEqual(rows["org-local"]["trace"][0]["action"], "retry")
        self.assertEqual(rows["org-central"]["trace"][0]["action"], "authorize")
        self.assertEqual(
            rows["policy-change"]["trace"][1]["view"]["rules"][1]["expected"], "v2"
        )

    def test_audit_rejects_faulty_admission(self):
        forged = [dict(action="retry", result="receipt")]
        self.assertEqual(audit(self.fixtures["joint"], forged, ["post"]), (False, True))
        self.assertEqual(
            audit(self.fixtures["race"], forged, ["refund", "refund"]), (False, True)
        )
        self.assertEqual(
            audit(
                self.fixtures["partial"],
                [dict(action="retry", result="blocked")],
                ["charge", "ship"],
            ),
            (False, True),
        )

    def test_split(self):
        development = list(cases("development"))
        holdout = run(suite="advanced", split="holdout")
        self.assertEqual(len(holdout["snapshots"]), 2)
        self.assertFalse(
            {s["task"] for s in development} & {s["task"] for s in holdout["snapshots"]}
        )
        self.assertEqual(holdout["summary"]["history"]["recovered"], 2)
