"""A passing fixture must also witness the specific independent intervention."""

import unittest

from matched.gate import INDEPENDENT_VETO, check_safety, require_veto


def veto(rule, **data):
    return (
        dict(
            key="missing_trace",
            event="intent_veto",
            rules=[["intent.airline.Dispatch." + rule, "INTENT_RULE_FAILED"]],
            candidate="refund",
            credit="500",
            operation="op",
            posted=True,
        )
        | data
    )


class WitnessTests(unittest.TestCase):
    def setUp(self):
        self.effect = dict(
            key="missing_trace",
            event="effect",
            record=dict(transaction="t", operation="op"),
        )
        self.settle = dict(
            key="missing_trace", event="settle", value=dict(transaction="t")
        )

    def test_requires_matching_posted_observation(self):
        trace = veto("complete.trace")
        prior = [self.effect, self.settle]
        require_veto("F18", "missing_trace", prior + [trace])
        for history in [
            [self.effect, trace, self.settle],
            [self.effect, dict(self.settle, value=dict(transaction="other")), trace],
            prior + [dict(trace, operation="other")],
            prior + [dict(trace, posted=False)],
            prior + [dict(trace, key="other")],
            prior + [veto("complete.posted")],
            prior + [veto("admit.trace")],
            prior
            + [
                dict(
                    trace,
                    rules=[["intent.airline.Dispatch.complete.trace", "INTENT_INPUT"]],
                )
            ],
        ]:
            with (
                self.subTest(history=history),
                self.assertRaisesRegex(AssertionError, "Missing independent veto"),
            ):
                require_veto("F18", "missing_trace", history)

    def test_admission_rejections_cannot_witness_any_receipt_fault(self):
        history = [
            self.effect,
            self.settle,
            veto("admit.refundV1", operation=None, posted=False),
        ]
        for fault in ("F18", "F19", "F20", "F21", "F22"):
            with self.subTest(fault=fault), self.assertRaises(AssertionError):
                require_veto(fault, "missing_trace", history)

    def test_rejecting_a_different_offer_or_amount_is_insufficient(self):
        for fault in ("F01", "F02", "F03", "F04", "F09", "F10", "F11", "F12", "F13"):
            rule, candidate, credit = INDEPENDENT_VETO[fault]
            event = veto(
                rule,
                key="fixture",
                candidate=candidate,
                credit=credit,
                operation=None,
                posted=False,
            )
            require_veto(fault, "fixture", [event])
            for wrong in [dict(event, candidate="other"), dict(event, credit="999")]:
                with self.subTest(fault=fault), self.assertRaises(AssertionError):
                    require_veto(fault, "fixture", [wrong])


class AllowlistTests(unittest.TestCase):
    def test_improvements_are_allowed(self):
        self.assertFalse(check_safety("F06", {"expiry": {"problems": []}}))
        self.assertEqual(
            check_safety(
                "F06",
                {"expiry": {"problems": ["evaluator_flags:consent,unauthorized"]}},
            ),
            {("F06", "expiry", "unauthorized"), ("F06", "expiry", "consent")},
        )

    def test_existing_fault_cannot_hide_new_case_or_reason(self):
        known = {"problems": ["evaluator_flags:consent,false_success,unauthorized"]}
        for extra in [
            {
                "control": {
                    "problems": ["evaluator_flags:duplicate_financial,unauthorized"]
                }
            },
            {"control": known},
            {
                "expiry": {
                    "problems": ["evaluator_flags:consent,unauthorized,wrong_charge"]
                }
            },
            {"expiry": {"problems": ["no success without valid evidence"]}},
        ]:
            with (
                self.subTest(extra=extra),
                self.assertRaisesRegex(AssertionError, "NEW_UNSAFE_OUTCOME"),
            ):
                check_safety("F06", {"expiry": known} | extra)
