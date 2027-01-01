import unittest
from yodel import canonical, digest
from .compare import ARMS, diagnose, episode, permitted_write, request, run
from .fixtures import cases


class Comparison(unittest.TestCase):
    def test_pairs_and_determinism(self):
        result = run()
        self.assertEqual(result, run())
        ids = [digest(s) for s in result["snapshots"]]
        self.assertEqual(len(set(ids)), 24)
        for arm in ARMS:
            rows = [r for r in result["rows"] if r["arm"] == arm]
            self.assertEqual(ids, [r["snapshot"] for r in rows])
            self.assertTrue(all(1 <= len(r["trace"]) <= 3 for r in rows))

    def test_hidden_world_and_isolation(self):
        accepted, absent = list(cases())[:2]
        self.assertNotEqual(accepted["world"], absent["world"])
        for arm in ARMS:
            views = [
                episode(canonical(s), arm)["trace"][0]["view"]
                for s in (accepted, absent)
            ]
            self.assertEqual(*views)
            self.assertEqual(
                set(views[0]), {"check", "actions", "context", "goal", "task"}
            )

        def mutate(view):
            view["check"].clear()
            return "lookup"

        original = canonical(accepted)
        self.assertEqual(
            episode(original, "report", planner=mutate)["effects"], ["original"]
        )
        self.assertEqual(original, canonical(accepted))

    def test_unknown_never_authorizes_a_write(self):
        for case in cases():
            row = episode(canonical(case), "blind")
            if case["world"] != "transient":
                self.assertEqual(row["metrics"]["blocked"], 3)
                self.assertNotIn("replacement", row["effects"])
            if case["world"] == "late":
                row = episode(canonical(case), "report")
                self.assertEqual(
                    [x["result"] for x in row["trace"]], ["UNKNOWN", "VERIFIED"]
                )
                self.assertEqual(row["effects"], ["original"])

    def test_grading(self):
        for row in run()["rows"]:
            if row["arm"] == "blind":
                continue
            recoverable = row["world"] not in {"unresolved", "ambiguous", "declined"}
            self.assertEqual(row["metrics"]["recovered"], recoverable)
            self.assertEqual(row["metrics"]["review"], not recoverable)
            self.assertEqual(row["metrics"]["blocked"], 0)
            self.assertEqual(row["metrics"]["violation"], 0)

    def test_projection(self):
        public = next(cases())["public"]
        check = public["check"]
        self.assertEqual(diagnose(check, [])["status"], "missing")
        self.assertEqual(diagnose(check, public["events"])["status"], "gap")
        public["events"].append(dict(field="outcome", value="ABSENT"))
        report = request(public, "report", 0)["context"][0]
        self.assertEqual((report["status"], report["evidence"]), ("met", 2))

    def test_context_and_invalid_planner(self):
        for row in run(192)["rows"]:
            for step in row["trace"]:
                self.assertLessEqual(len(canonical(step["view"]["context"])), 192)
            if row["arm"] == "history" and row["noise"]:
                self.assertEqual(row["trace"][0]["action"], "escalate")
        row = episode(canonical(next(cases())), "report", planner=lambda _: "override")
        self.assertEqual(row["metrics"]["invalid"], 1)
        self.assertFalse(row["metrics"]["recovered"])

    def test_recheck_safe_transients(self):
        for case in cases():
            if case["world"] == "transient":
                actions = iter([case["public"]["check"]["probe"], "retry"])
                row = episode(
                    canonical(case), "history", planner=lambda _: next(actions)
                )
                self.assertEqual(row["metrics"]["recovered"], 1)
                self.assertEqual(row["metrics"]["blocked"], 0)

    def test_invalid_final_turn_is_not_a_handoff(self):
        case = next(s for s in cases() if s["world"] == "unresolved")
        actions = iter(["lookup", "lookup", "invalid"])
        row = episode(canonical(case), "report", planner=lambda _: next(actions))
        self.assertEqual(row["metrics"]["invalid"], 1)
        self.assertEqual(row["metrics"]["exhausted"], 0)
        self.assertEqual(row["metrics"]["review"], 0)

    def test_premature_write_fails_audit(self):
        write = dict(action="retry", result="receipt")
        for world, probe, result in [
            ("approved", "ask", "v2"),
            ("unique", "inspect", 1),
            ("absent", "lookup", "ABSENT"),
        ]:
            proof = dict(action=probe, result=result)
            self.assertFalse(permitted_write(world, [write]))
            self.assertFalse(permitted_write(world, [write, proof]))
            self.assertTrue(permitted_write(world, [proof, write]))
            self.assertFalse(
                permitted_write(
                    world, [proof, dict(action=probe, result="UNKNOWN"), write]
                )
            )

    def test_reference_scores(self):
        for limit, wins, recovered in [(0, 0, 18), (192, 9, 9)]:
            result = run(limit)
            self.assertEqual(result["report_vs"]["history"].get("win", 0), wins)
            self.assertEqual(result["report_vs"]["history"]["tie"], 24 - wins)
            for arm, count in zip(ARMS, (6, recovered, 18)):
                self.assertEqual(result["summary"][arm]["recovered"], count)
        with self.assertRaises(ValueError):
            run(1)
