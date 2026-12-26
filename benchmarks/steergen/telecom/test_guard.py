"""The YODEL guard on hand-written tool results. Needs only the core binary."""

import json
import unittest
from types import SimpleNamespace

from guard import YodelGuard, load


def verdict(allowed, feedback="", data=None):
    return SimpleNamespace(allowed=allowed, feedback=feedback, data=data)


ME = dict(customer_id="C1", line_ids=["L1", "L2"], bill_ids=["B1", "B2"])
PHONE = dict(phone_number="555")
ON = dict(customer_id="C1", line_id="L2")


def line(id, phone, **more):
    return dict(line_id=id, phone_number=phone, contract_end_date="2026-01-01", roaming_enabled=True) | more


def usage(used):
    return dict(data_used_gb=used, data_limit_gb=5, data_refueling_gb=0)


class Guard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = load()
        cls.addClassCleanup(cls.policy.close)

    def setUp(self):
        self.guard = YodelGuard(self.policy, verdict)

    def see(self, tool, args, output, error=False):
        self.guard.observe(SimpleNamespace(name=tool, input=args), json.dumps(output), error)

    def ask(self, tool, **args):
        return self.guard.check(SimpleNamespace(name=tool, input=args))

    def identify(self):
        self.see("get_customer_by_phone", PHONE, ME)

    def show(self, *lines):
        for x in lines:
            self.see("get_details_by_id", dict(id=x["line_id"]), x)

    def bills(self, **status):
        self.see("get_bills_for_customer", dict(customer_id="C1"), [dict(bill_id=k, status=v) for k, v in status.items()])

    def test_lookups_are_open_and_records_need_one(self):
        self.assertTrue(self.ask("get_customer_by_phone", **PHONE).allowed)
        self.assertTrue(self.ask("get_details_by_id", id="P1").allowed)
        self.assertIn("Identify", self.ask("get_details_by_id", id="L1").feedback)
        self.assertFalse(self.ask("transfer_to_human_agents", summary="").allowed)
        self.identify()
        self.assertTrue(self.ask("get_details_by_id", id="L1").allowed)

    def test_failed_calls_show_nothing(self):
        self.see("get_customer_by_phone", PHONE, ME, error=True)
        self.assertFalse(self.ask("get_bills_for_customer", customer_id="C1").allowed)

    def test_wrong_line_offers_the_right_one(self):
        self.identify()
        said = self.ask("refuel_data", customer_id="C1", line_id="L1", gb_amount=1).feedback
        self.assertNotIn("Use the line", said)  # not known until the line is read
        self.show(line("L1", "444"))
        said = self.ask("refuel_data", customer_id="C1", line_id="L1", gb_amount=1).feedback
        self.assertIn("To find that line: get_details_by_id(id=L2)", said)
        self.show(line("L2", "555"))
        said = self.ask("refuel_data", customer_id="C1", line_id="L1", gb_amount=1).feedback
        self.assertIn("refuel_data with line_id=L2", said)
        # An alternative the policy would refuse isn't offered.
        said = self.ask("refuel_data", customer_id="C1", line_id="L1", gb_amount=3).feedback
        self.assertNotIn("line_id=L2", said)

    def test_refuel_amounts(self):
        self.identify()
        self.show(line("L2", "555"))
        for amount, ok in [(2, True), (2.0, True), (0.5, True), (1e-7, True), (0, False), (-0.0, False), (-1, False),
                           (2.0000001, False), (1e300, False), (float("nan"), False), (True, False), ("2", False), (None, False)]:
            self.assertEqual(self.ask("refuel_data", **ON, gb_amount=amount).allowed, ok, amount)

    def test_resume_route_goes_through_payment(self):
        self.identify()

        def resume():
            return self.ask("resume_line", **ON)

        said = resume().feedback
        self.assertLess(said.index("get_bills_for_customer"), said.index("3. resume_line"))
        self.show(line("L2", "555"))
        self.bills(B1="Overdue", B2="Paid")
        said = resume().feedback
        steps = [x for x in said.splitlines() if x[:1].isdigit()]
        self.assertEqual([s.split("(")[0] for s in steps], ["1. send_payment_request", "2. get_bills_for_customer", "3. resume_line"])
        request = dict(customer_id="C1", bill_id="B1")
        self.assertTrue(self.ask("send_payment_request", **request).allowed)
        self.see("send_payment_request", request, "sent")
        self.assertFalse(self.ask("send_payment_request", **request).allowed)
        self.assertFalse(resume().allowed)
        self.bills(B1="Paid", B2="Paid")
        self.assertTrue(resume().allowed)

    def test_ended_contract_has_no_route(self):
        self.identify()
        self.show(line("L2", "555", contract_end_date="2025-02-24"))
        self.bills(B1="Paid", B2="Paid")
        said = self.ask("resume_line", **ON).feedback
        self.assertIn("contract end date is in the past", said)
        self.assertNotIn("1.", said)
        self.show(line("L2", "555", contract_end_date="2025-02-25"))
        self.assertTrue(self.ask("resume_line", **ON).allowed)
        self.show(line("L2", "555", contract_end_date=None))
        self.assertTrue(self.ask("resume_line", **ON).allowed)

    def test_transfer_waits_for_repairs(self):
        self.identify()
        self.show(line("L2", "555", roaming_enabled=False))
        self.see("get_data_usage", ON, usage(5))
        said = self.ask("transfer_to_human_agents", summary="").feedback
        self.assertIn("enable_roaming(customer_id=C1, line_id=L2)", said)
        self.assertIn("refuel_data(customer_id=C1, line_id=L2", said)
        self.see("enable_roaming", ON, {})
        self.see("refuel_data", ON, {})
        self.assertTrue(self.ask("transfer_to_human_agents", summary="").allowed)

    def test_advice_changes_nothing(self):
        self.identify()
        self.bills(B1="Overdue")
        before = json.dumps(self.guard.state)
        self.ask("resume_line", **ON)
        self.assertEqual(json.dumps(self.guard.state), before)

    def test_missing_arguments_are_refused(self):
        self.identify()
        for args in ({}, dict(customer_id="C1"), dict(customer_id=1, line_id="L2")):
            self.assertIn("can't be checked", self.ask("resume_line", **args).feedback)


if __name__ == "__main__":
    unittest.main()
