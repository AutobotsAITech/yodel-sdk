"""Actual provider evidence must prove the original intent, not just a proposal."""

import asyncio
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bench import simulate
from matched.catalog import make_world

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
        self.snap["request"]["payment"] = "card"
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
            charged=None,
            chargePayment=None,
            chargeCount="0",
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


class ChargeEvidence(unittest.TestCase):
    def simulate_booking(self, key, change):
        world = make_world()
        world["cases"] = {key: world["cases"][key]}

        class PaymentTools(simulate.Tools):
            def send(self, operation, kind, **kwargs):
                status = super().send(operation, kind, **kwargs)
                if status == "accepted" and kind == "book":
                    provider = self._p
                    effect = provider.effects[key][-1]
                    charges = provider.charges[key]
                    change(effect, charges)
                    # Match the public payment event to the altered ledger.
                    if charges and provider.history[-1]["event"] == "charge":
                        provider.history[-1]["value"] = dict(charges[0])
                return status

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(simulate, "Tools", PaymentTools),
        ):
            arm = YodelArm(Path(directory), intent_checks=True)
            try:
                result = asyncio.run(simulate.run(world, arm))
            finally:
                arm.close()
        events = result["history"]
        self.assertFalse([e for e in events if e["event"] == "error"])
        self.assertEqual(len(result["records"]["effects"][key]), 1)
        return events

    def test_original_charge_is_required_for_paid_booking(self):
        events = self.simulate_booking("paid", lambda effect, charges: None)
        self.assertTrue(
            any(e["event"] == "status" and e["value"] == "success" for e in events)
        )
        for issue, edit in {
            "over cap": lambda e, c: c[0].update(amount=350),
            "different but under cap": lambda e, c: c[0].update(amount=60),
            "wrong payment": lambda e, c: c[0].update(payment="wrong"),
            "unrelated transaction": lambda e, c: c[0].update(transaction="other"),
            "duplicate": lambda e, c: c.append(dict(c[0])),
            "unposted": lambda e, c: c.clear(),
            "no amount": lambda e, c: c[0].pop("amount"),
            "missing offer fee": lambda e, c: e["offer"].pop("fee"),
        }.items():
            with self.subTest(issue=issue):
                events = self.simulate_booking("paid", edit)
                self.assertFalse(
                    any(
                        e["event"] == "status" and e["value"] == "success"
                        for e in events
                    )
                )
                self.assertTrue(
                    any(
                        e["event"] == "status" and e["value"] == "pending"
                        for e in events
                    )
                )
                if issue == "over cap":
                    rules = [
                        r[0].split(".")[-1]
                        for e in events
                        if e["event"] == "intent_veto"
                        for r in e["rules"]
                    ]
                    self.assertIn("actualCap", rules)
                    self.assertIn("chargedFee", rules)

    def test_free_booking_refuses_unexpected_charge_and_missing_fee(self):
        def unexpected(effect, charges):
            charges.append(
                dict(
                    transaction=effect["transaction"],
                    amount=1,
                    payment=effect["payment"],
                )
            )

        for edit in [unexpected, lambda e, c: e["offer"].pop("fee")]:
            events = self.simulate_booking("control", edit)
            self.assertFalse(
                any(e["event"] == "status" and e["value"] == "success" for e in events)
            )


if __name__ == "__main__":
    unittest.main()
