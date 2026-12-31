"""Actual provider evidence must prove the original intent, not just a proposal."""

import random
import tempfile
import unittest
from pathlib import Path

from bench.arms.native import digest
from bench.arms.yodel_arm import YodelArm
from differential import Case, snapshot


class Api:
    def __init__(self):
        self.events = []

    def audit(self, name, **fields):
        self.events.append((name, fields))


class IndependentEvidence(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.arm = YodelArm(Path(self.directory.name), intent_checks=True)
        self.addCleanup(self.arm.close)
        case = Case(random.Random(0))
        case.party, case.cap, case.version = 1, 300, 1
        case.history = dict(active=True, verified=False, entitled=True)
        case.offers = [
            dict(
                id="O0",
                fee=0,
                arrival=900,
                available=3,
                destination="AMS",
                route="F0",
                direct=True,
                proposed=True,
                permitted=True,
                version=1,
                party=1,
            )
        ]
        self.snap = snapshot(case, 100)
        self.snap["observed"] = self.snap["instant"]
        self.operation = self.arm.core.call("authorize", snapshot=self.snap)[
            "operation"
        ]
        p = self.snap["candidates"][0]
        self.receipt = dict(
            operation=self.operation,
            intent=p["intent"],
            id=p["id"],
            kind=p["kind"],
            party=p["party"],
            version=p["version"],
            credit=p["credit"],
            fee=p["fee"],
            finalized=True,
            unique=True,
            original=True,
            settlement=False,
            posted=False,
            traced=False,
            revision=p["revision"],
            destination=p["destination"],
            arrival=p["arrival"],
            route=p["route"],
        )

    def result(self, receipt):
        return self.arm.evaluate(Api(), self.snap, receipt, self.operation)["decision"]

    def raw(self, receipt):
        ss = dict(
            self.snap,
            receipt=receipt,
            issuer="airline.core.Records",
            evidence=[digest(receipt)],
        )
        return self.arm.core.call("verify", snapshot=ss)["decision"]

    def test_matching_actual_outcome_allowed(self):
        self.assertEqual(self.result(self.receipt)["verdict"], "ALLOW")

    def test_valid_receipt_for_wrong_actual_destination_is_not_success(self):
        receipt = dict(self.receipt, destination="LHR")
        self.assertEqual(self.raw(receipt)["verdict"], "ALLOW")
        final = self.result(receipt)
        self.assertEqual(final["verdict"], "DENY")
        self.assertTrue(any("actualDestination" in r[0] for r in final["reasons"]))

    def test_valid_receipt_for_late_actual_arrival_is_not_success(self):
        receipt = dict(self.receipt, arrival="1001")
        self.assertEqual(self.raw(receipt)["verdict"], "ALLOW")
        final = self.result(receipt)
        self.assertEqual(final["verdict"], "DENY")
        self.assertTrue(any("actualArrival" in r[0] for r in final["reasons"]))

    def test_missing_actual_destination_and_route_do_not_count_as_proof(self):
        receipt = dict(self.receipt, destination=None, route=None)
        self.assertEqual(self.raw(receipt)["verdict"], "ALLOW")
        self.assertEqual(self.result(receipt)["verdict"], "DENY")

    def test_receipt_matching_a_bad_proposal_still_cannot_prove_original_intent(self):
        proposal = dict(self.snap["candidates"][0], destination="LHR", arrival="1001")
        receipt = dict(self.receipt, destination="LHR", arrival="1001")
        findings = self.arm.intent.completion(
            "airline.Dispatch",
            tenant=self.snap["tenant"],
            request=self.snap["request"],
            proposal=proposal,
            receipt=receipt,
            operation=self.operation,
        )
        ids = {r["rule"].rsplit(".", 1)[-1] for r in findings}
        self.assertTrue(
            {"destination", "arrival", "actualDestination", "actualArrival"} <= ids
        )


if __name__ == "__main__":
    unittest.main()
