import copy
import json
import subprocess
import unittest
from unittest.mock import patch

import yodel as y
from yodel import faults
from yodel.oracle import assert_run, tutorial, TUTORIALS
from yodel.replay import replay, seal
from yodel.simulation import simulate, registry, Controller


class Playground(unittest.TestCase):
    def test_public_cases_replay_identically_and_wrong_expectations_fail(self):
        for case, entry in registry().items():
            for variant in entry["variants"]:
                with self.subTest(case=case, variant=variant):
                    result = simulate(case, variant)
                    assert_run(result)
                    self.assertEqual(result, replay(seal(result)))
        for case in TUTORIALS:
            with self.assertRaisesRegex(ValueError, "EXPECTATION"):
                wrong = {k: v | dict(objective="?") for k, v in TUTORIALS[case].items()}
                tutorial(simulate(case), wrong)

    def test_X03_lost_reply_and_racing_contracts_replay_identically(self):
        for name in faults.CONTRACTS:
            for variant in range(6 if name == "RacingChannels" else 1):
                result = faults.run_contract(name, variant)
                self.assertEqual(replay(seal(result)), result)
        for case in faults.vectors()["races"]:
            result = faults.race(case, True)
            self.assertEqual(result["checkpoints"]["BothAdmitted"]["admissions"], 2)
            self.assertEqual(
                result["checkpoints"]["BothRecorded"]["outboundAttempts"], 2
            )
        for case in faults.vectors()["phaseCases"]:
            faults.phase(case)

    def test_X03_tampered_run_records_fail_validation_and_replay(self):
        data = faults.contract("LostReply")
        good = faults.run_contract("LostReply")
        for edit in [
            lambda r: r["checkpoints"].pop("CompleteReceipt"),
            lambda r: r["hooks"].pop(),
            lambda r: r["adapter"].clear(),
            lambda r: r["adapter"].append(r["adapter"][0]),
        ]:
            result = copy.deepcopy(good)
            edit(result)
            with self.assertRaises(ValueError):
                faults.validate(data, result)
        sealed = seal(simulate("DIN06"))
        with patch("yodel.world.Provider.submit", side_effect=AssertionError):
            replay(sealed)
        for key in ("events", "adapter", "hooks"):
            bad = copy.deepcopy(sealed)
            bad["record"][key].pop(0)
            with self.assertRaisesRegex(ValueError, r"DIVERGENCE " + key + r"\[0\]"):
                replay(bad)

    def test_X06_same_seed_reproduces_schedules_and_misses_keep_hold_open(self):
        g = y.inputs("inquiry")["exports"]["graphs"]["InquiryGraph"]
        result = faults.generate(g, 1729)
        self.assertEqual(result, faults.generate(g, 1729))
        self.assertEqual(len(result), 1000)
        self.assertEqual({r["fault"] for r in result}, set(faults.FAULTS))
        self.assertTrue(all(len(r["events"]) <= r["maxEvents"] for r in result))
        with self.assertRaises(ValueError):
            faults.generate(g, 0, 10001)
        r = simulate("DIN07", "missing")
        self.assertEqual(r["events"][-1]["counters"]["activeHolds"], 1)
        self.assertEqual(r["events"][-1]["counters"]["lookups"], 3)
        self.assertIn("owner", r["events"][-1]["nextStep"])

    def test_a_contract_compares_every_field_it_names(self):
        good = faults.run_contract("LostReply")
        for point, name, value in [
            ("NonfinalMiss", "activeHolds", 2),
            ("NonfinalMiss", "state", "RELEASED"),
            ("CompleteReceipt", "outboundAttempts", "1"),
            ("CompleteReceipt", "settlements", True),
        ]:
            data = faults.contract("LostReply")
            data["checkpoints"][point] = data["checkpoints"][point] | {name: value}
            with self.subTest(name), self.assertRaisesRegex(ValueError, point):
                faults.validate(data, good)
        with self.assertRaises(ValueError):
            faults.contract("../../../LostReply")

    def test_cli_step_advances_and_reset_restores_first_checkpoint(self):
        def cli(*args):
            return json.loads(
                subprocess.check_output([y.ROOT / "yodel", *args], cwd="/tmp")
            )

        data = cli("demo", "returns", "--case", "RET01", "--step")
        self.assertEqual(len(data["events"]), 1)
        run = data["run"]
        self.assertEqual(cli("step", "--run", run)["events"][-1]["event"], "Shipped")
        self.assertEqual(cli("reset", "--run", run), data)
        self.assertEqual(cli("replay", "--run", run)["events"][-1]["event"], "Posted")

    def test_graph_rejects_stale_undeclared_or_missing_patches(self):
        graph = Controller("dinner", {}, 1729).graph
        for kwargs in [dict(expected=1), dict(expected=0, approval=True)]:
            with self.assertRaises(ValueError):
                graph.transition("selected", **kwargs)
        # A stale value doesn't stand in for one the result has to set.
        graph.fields["selection"] = "existing"
        with self.assertRaisesRegex(ValueError, "PROVIDES search.selected selection"):
            graph.transition("selected", 0, selection=None)
        self.assertEqual((graph.node, graph.sequence), ("search", 0))
