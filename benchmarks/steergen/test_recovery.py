"""Offline checks for the recorded experiment. Only the standard library is needed."""

import json
import unittest
from pathlib import Path

from recovery import ARMS, BUDGET, GIVE_UP, episode
from score_recovery import report

DATA = Path(__file__).parent / "experiment3"
CASES = json.loads((DATA / "cases.json").read_text())["cases"]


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
