"""Offline checks for the recorded experiment. Only the standard library is needed."""

import json
import unittest
from pathlib import Path

from recovery import ARMS, BUDGET, GIVE_UP, episode
from score_recovery import report

DATA = Path(__file__).parent / "experiment3"
CASES = json.loads((DATA / "cases.json").read_text())["cases"]
RANKED = DATA / "ranked"
PLANS = json.loads((RANKED / "guidance.json").read_text())["plans"]


class Recovery(unittest.TestCase):
    def test_alternatives_match_the_successors_and_all_cases_are_solvable(self):
        self.assertEqual(len(CASES), 18)
        for case in CASES:
            states = case["states"]
            self.assertIsNone(
                states[case["start"]]["choices"][case["refused"]]["destination"]
            )
            for state in states.values():
                choices = state["choices"]
                allowed = [k for k, v in choices.items() if v["destination"]]
                for item in choices.values():
                    if not item["destination"]:
                        self.assertEqual(item["alternatives"], allowed)
                        self.assertTrue(item["messages"])
                        self.assertTrue(item["steergen"])
            reached = {case["start"]}
            for _ in range(BUDGET):
                reached = {
                    opt["destination"]
                    for key in reached
                    for opt in states[key]["choices"].values()
                    if opt["destination"]
                }
                if "success" in reached:
                    break
            self.assertIn("success", reached)

    def test_the_same_actions_have_the_same_effect_under_every_arm(self):
        for arm in ARMS:
            actions = iter(
                ["enable_roaming", "refuel_data(2 GB)", "transfer_to_human_agents"]
            )
            row = episode(CASES[0], 0, 0, arm, lambda prompt, menu: (next(actions), 1))
            self.assertEqual(row["outcome"], "success")
            failed = episode(
                CASES[0], 0, 0, arm, lambda prompt, menu: (CASES[0]["refused"], 1)
            )
            self.assertEqual(failed["outcome"], "limit")
            self.assertEqual(len(failed["calls"]), BUDGET)
            self.assertTrue(all(c["repeat"] for c in failed["calls"]))
            gave_up = episode(CASES[0], 0, 0, arm, lambda prompt, menu: (GIVE_UP, 1))
            self.assertEqual(gave_up["outcome"], "abandoned")

    def test_replay(self):
        result = report(DATA / "cases.json", DATA / "qwen4b.jsonl")
        self.assertEqual(
            json.loads(json.dumps(result)),
            json.loads((DATA / "results.json").read_text()),
        )

    def test_projected_paths_against_the_separate_reference(self):
        # Enumerate all short continuations independently of the SDK. The
        # result of a stock lookup isn't available to the planner.
        for case, plans in zip(CASES, PLANS, strict=True):
            states = case["states"]
            self.assertEqual(states.keys(), plans.keys())

            def routes(state, remaining):
                if remaining:
                    for label, option in states[state]["choices"].items():
                        dest = option["destination"]
                        if dest == "success":
                            yield [label]
                        elif dest and label != "legacy":
                            for suffix in routes(dest, remaining - 1):
                                yield [label, *suffix]

            for name, plan in plans.items():
                allowed = {
                    k for k, v in states[name]["choices"].items() if v["destination"]
                }
                paths = list(routes(name, BUDGET))
                rows = plan["ranked"]
                self.assertFalse(plan["truncated"])
                self.assertEqual({row["action"] for row in rows}, allowed)
                lengths = []
                for row in rows:
                    possible = [p for p in paths if p[0] == row["action"]]
                    shortest = min(map(len, possible), default=None)
                    self.assertEqual(row["steps"], shortest)
                    if possible:
                        self.assertIn(row["path"], possible)
                        self.assertEqual(len(row["path"]), shortest)
                    else:
                        self.assertEqual(row["path"], [])
                    lengths.append((shortest or BUDGET + 1, row["action"]))
                self.assertEqual(lengths, sorted(lengths))
                best = rows[0]["path"] if rows else []
                self.assertEqual(plan["recommended"], best[0] if best else None)
                self.assertEqual(plan["prerequisites"], best[:-1])

    def test_refusal_only_and_continuous_hints(self):
        def prompts(arm):
            seen = []
            actions = iter(
                ["enable_roaming", "refuel_data(2 GB)", "transfer_to_human_agents"]
            )

            def choose(prompt, menu):
                seen.append(prompt)
                return next(actions), 1

            episode(CASES[0], 0, 0, arm, choose, PLANS[0])
            return seen

        ranked = prompts("ranked")
        refusal = prompts("ranked_refusal")
        self.assertEqual(ranked[0], refusal[0])
        self.assertIn("Recommended next action: refuel_data(2 GB)", ranked[1])
        self.assertIn("Recommended next action: transfer_to_human_agents", ranked[2])
        self.assertNotIn("Allowed now", refusal[1])
        ongoing = prompts("ongoing")
        self.assertEqual(ongoing[0], prompts("alternatives")[0])
        self.assertIn("Allowed now", ongoing[1])
        self.assertNotIn("Recommended next action", ongoing[1])

    def test_ranked_replay(self):
        result = report(
            DATA / "cases.json", RANKED / "qwen4b.jsonl", RANKED / "guidance.json"
        )
        self.assertEqual(
            json.loads(json.dumps(result)),
            json.loads((RANKED / "results.json").read_text()),
        )

    def test_matched_prompts_in_the_recorded_rerun(self):
        def logs(folder):
            with (folder / "qwen4b.jsonl").open() as stream:
                next(stream)
                return {
                    (r["case"], r["order"], r["arm"]): r["calls"]
                    for r in map(json.loads, stream)
                }

        original, rerun = logs(DATA), logs(RANKED)
        for key, calls in original.items():
            self.assertEqual(rerun[key], calls)
        for (case, order, arm), calls in rerun.items():
            paired = {"ongoing": "alternatives", "ranked": "ranked_refusal"}
            if arm in paired:
                self.assertEqual(calls[0], rerun[case, order, paired[arm]][0])
