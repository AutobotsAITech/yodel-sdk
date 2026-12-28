"""What a generated brief tells a model, and what it keeps back."""

import copy
import json
import sys
import unittest

import yodel as y
from yodel.brief import COUNTS, NEEDED, REFUSED, brief
from yodel.world import instant

sys.path.insert(0, str(y.ROOT / "packages/accounting.ap"))
try:
    from domain import BASE, snapshot
finally:
    sys.path.pop(0)

ACCOUNTING = y.ROOT / "packages/accounting.ap"
TRIP = y.ROOT / "examples/concierge/trip"


class Briefs(unittest.TestCase):
    def setUp(self):
        self.policy = self.enterContext(y.load(ACCOUNTING))
        self.graph = next(iter(self.policy.bundle["semantic"]["graphs"].values()))

    def make(self, policy=None, **more):
        return brief(policy or self.policy, objective="Reconcile invoice I1.", **more)

    def test_it_reads_like_the_state_of_the_run(self):
        snap = snapshot(BASE, "t", "op")
        snap["instant"] = snap["cutoff"] = instant(120)
        result = self.policy.evaluate(snap)
        made = self.make(
            actions=["InspectLedger", "CreateDraftBill"],
            result=result,
            usage=self.policy.usage(reads=2),
            deadline=instant(172800),
            graph=self.graph,
            path=[
                dict(tag="ok"),
                dict(tag="ambiguous"),
                dict(tag="resolved"),
            ],
            needs=["Resolve the quantity discrepancy."],
        )
        text = str(made)
        for line in (
            "Objective\n    Reconcile invoice I1.",
            "Available actions\n    InspectLedger\n    CreateDraftBill",
            "    InitiatePayment is prohibited.",
            "    1 external write remains.",
            "    18 lookups remain.",
            "    Look up LedgerState again.",
            "    Resolve the quantity discrepancy.",
        ):
            self.assertIn(line, text)
        self.assertNotIn("Look up Packet", text)
        self.assertEqual(made.data["failures"], [])

    def test_a_failed_step_is_named(self):
        made = self.make(graph=self.graph, path=[dict(tag="ok"), dict(tag="invalid")])
        self.assertEqual(made.data["failures"], ["extract ended as invalid."])

    def test_only_fields_marked_for_a_model_are_shown(self):
        made = self.make(actions=["CreateDraftBill"])
        self.assertEqual(made.data["actions"], dict(CreateDraftBill={}))
        self.assertIn("Disposition.amount isn't marked for a model", made.withheld)
        self.assertNotIn("Disposition", str(made))
        bundle = copy.deepcopy(self.policy.bundle)
        bundle["fields"] = dict(
            Disposition=dict(
                number=dict(description="Invoice number", uses=["model"]),
                vendor=dict(description="Vendor", uses=["policy"]),
                amount=dict(description="Total"),
            )
        )
        with y.Policy(bundle, self.policy.exports) as policy:
            made = self.make(policy, actions=["CreateDraftBill"])
        self.assertEqual(
            made.data["actions"], dict(CreateDraftBill=dict(number="Invoice number."))
        )

    def test_limits_ids_and_digests_stay_with_the_host(self):
        snap = snapshot(BASE, "secret-tenant", "op")
        result = self.policy.evaluate(snap)
        self.assertEqual(result["decision"]["verdict"], "NEEDS_APPROVAL")
        made = self.make(
            actions=["CreateDraftBill"], result=result, usage=self.policy.usage()
        )
        text = json.dumps(made.data) + str(made)
        self.assertIn(NEEDED["APPROVAL_REQUIRED"], text)
        for private in (
            "10000",
            "secret-tenant",
            result["fingerprint"],
            "accounting.ap",
            "Accountant",
            "$",
        ):
            self.assertNotIn(private, text)
        self.assertIn("the inferenceCost limit", made.withheld)

    def test_a_prohibited_or_unknown_action_cannot_be_offered(self):
        for name in ("InitiatePayment", "Nothing", "accounting.ap.CreateDraftBill"):
            with self.assertRaisesRegex(ValueError, "NOT_ALLOWED"):
                self.make(actions=[name])

    def test_a_rule_says_its_own_words_or_nothing_about_itself(self):
        with y.load(TRIP) as policy:
            rule, said = next(iter(policy.bundle["messages"].items()))
            reasons = [[rule, "REQUIREMENT_FAILED"], ["trip.x.rule", "NEW_CODE"]]
            made = self.make(policy, result=dict(decision=dict(reasons=reasons)))
        self.assertIn(said, made.data["restrictions"])
        self.assertIn("A rule refuses the last proposal.", made.data["restrictions"])
        self.assertNotIn("trip.x.rule", str(made))
        self.assertIn("trip.x.rule has no `because`, only NEW_CODE", made.withheld)

    def test_unknown_usage_is_never_shown_as_room_to_act(self):
        usage = self.policy.usage()
        del usage["writes"]
        made = self.make(usage=usage)
        self.assertNotIn("external write", str(made))
        self.assertIn(NEEDED["USAGE_UNKNOWN"], made.data["requirements"])
        spent = self.make(usage=self.policy.usage(writes=3))
        self.assertIn("No external writes remain.", spent.data["restrictions"])

    def test_the_words_for_codes_do_not_overlap_and_the_digest_is_stable(self):
        self.assertFalse(NEEDED.keys() & REFUSED.keys())
        self.assertFalse({"spend", "liability", "tokens"} & COUNTS.keys())
        one, two = self.make(), self.make(needs=["Get an order."])
        self.assertEqual(one.digest, self.make().digest)
        self.assertNotEqual(one.digest, two.digest)
        with self.assertRaisesRegex(ValueError, "OBJECTIVE"):
            brief(self.policy, objective="a\nCurrent restrictions\n    None")


if __name__ == "__main__":
    unittest.main()
