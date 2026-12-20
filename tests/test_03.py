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
    def test_public_cases(self):
        for case, entry in registry().items():
            for variant in entry["variants"]:
                with self.subTest(case=case, variant=variant):
                    result = simulate(case, variant)
                    assert_run(result)
                    self.assertEqual(result, replay(seal(result)))
        for case in TUTORIALS:
            with self.assertRaisesRegex(ValueError, "EXPECTATION"):
                tutorial(simulate(case), broken=True)

    def test_X03_lost_and_racing(self):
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

    def test_X03_mutations(self):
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

    def test_X06_reproducibility(self):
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

    def test_grammar(self):
        original = y.read(faults.PLAY, "LostReply.test").decode()
        faults.contract("LostReply", original.replace("\n", "\r\n"))
        for old, new in [
            ("expect {\n", "expect { "),
            ("== 1\n", "== 1 "),
            ("== 1", "==\n1"),
            ("state", "password"),
            ("ApprovedPhoenix", "Missing"),
            ("DropReply", "Callback"),
            ("BeforeLossObservationCommit", "Absent"),
            ("LateReceiptAfterMiss", "Forever"),
            ("NonfinalMiss", "Unknown"),
            ("activeHolds == 1", "openFile()"),
            ("activeHolds == 1", "42"),
        ]:
            with self.subTest(new=new), self.assertRaises(ValueError):
                faults.contract("LostReply", original.replace(old, new))
        with self.assertRaises(ValueError):
            faults.contract("../../../LostReply")
        with self.assertRaises(ValueError):
            faults.contract("LostReply", original + " extra")

    def test_step_and_reset(self):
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

    def test_patch(self):
        graph = Controller("dinner", {}, 1729).graph
        for kwargs in [dict(expected=1), dict(expected=0, approval=True)]:
            with self.assertRaises(ValueError):
                graph.transition("selected", **kwargs)
        graph.fields["selection"] = "existing"
        graph.transition("selected", 0, selection=None)
        self.assertEqual(graph.fields["selection"], "existing")
