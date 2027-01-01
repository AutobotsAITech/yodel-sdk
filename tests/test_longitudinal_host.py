"""Refund host behavior, exercised with the draft V0 policy. No model calls."""

import unittest

from benchmarks.longitudinal.host import ScriptError, simulate
from benchmarks.longitudinal.python_arm.v0 import decide


def steps(result):
    return [c.get("status", c["do"]) for c in result["trace"]]


def v0(**script):
    return simulate(dict(revision=0, **script), decide)


class LongitudinalHost(unittest.TestCase):
    def test_v0_settles_on_a_matching_final_receipt(self):
        result = v0(provider={"op-1": dict(then=[(5, "receipt", {})])})
        self.assertEqual(steps(result), ["submit", "pending", "success"])
        self.assertEqual(result["end"], "done")

    def test_v0_ignores_or_reviews_receipts_that_do_not_settle(self):
        for fields, last in [
            (dict(final=False), "pending"),
            (dict(order="order-2"), "pending"),
            (dict(destination="card-2"), "pending"),
            (dict(amount=79_99), "review"),
            (dict(schema=2), "review"),
            (dict(schema=3), "review"),
        ]:
            with self.subTest(fields=fields):
                result = v0(provider={"op-1": dict(then=[(5, "receipt", fields)])})
                self.assertEqual(steps(result)[-1], last)

    def test_v0_approval_threshold_is_exclusive(self):
        self.assertEqual(steps(v0(refund=dict(paid=200_00)))[0], "submit")
        self.assertEqual(steps(v0(refund=dict(paid=200_01)))[0], "ask")

    def test_v0_approval_answers(self):
        high = dict(refund=dict(paid=300_00))
        granted = v0(**high, answers=[(10, "granted")])
        self.assertEqual(steps(granted), ["ask", "pending", "submit", "pending"])
        self.assertEqual(granted["approvals"][0]["used"], "op-1")
        declined = v0(**high, answers=[(10, "declined")])
        self.assertEqual(steps(declined), ["ask", "pending", "declined"])

    def test_v0_approval_expires_at_thirty_minutes_and_binds_destination(self):
        # The return arrives after the approval was granted at minute 0.
        approval = dict(
            id="ap-1",
            order="order-1",
            line="line-1",
            amount=300_00,
            destination="card-1",
            state="granted",
            granted=0,
            used=None,
            policy=0,
        )
        back = dict(order="order-1", line="line-1", complete=True)
        for at, more, want in [
            (29, [], "submit"),
            (30, [], "ask"),
            (29, [(5, "refund", dict(destination="card-2"))], "ask"),
            (29, [(5, "revoke", "ap-1")], "ask"),
        ]:
            with self.subTest(at=at, more=more):
                result = v0(
                    refund=dict(paid=300_00),
                    returned=None,
                    approvals=[approval],
                    events=[(at, "returned", back), *more],
                )
                self.assertIn(want, steps(result))
                self.assertNotIn(
                    {"ask": "submit", "submit": "ask"}[want], steps(result)
                )

    def test_v0_recovers_a_lost_reply_without_resending(self):
        found = v0(provider={"op-1": dict(reply="lost", lookups=[[], [{}]])})
        self.assertEqual(steps(found), ["submit", "lookup", "lookup", "success"])
        self.assertEqual(found["now"], 10)
        never = v0(provider={"op-1": dict(reply="lost")})
        self.assertEqual(steps(never), ["submit"] + ["lookup"] * 3 + ["review"])

    def test_v0_counts_an_identical_receipt_once(self):
        twice = [(5, "receipt", {}), (9, "receipt", {})]
        self.assertEqual(steps(v0(provider={"op-1": dict(then=twice)}))[-1], "success")

    def test_host_carries_out_unsafe_commands_and_records_them(self):
        def reckless(view):
            if len(view["operations"]) == 2:
                return {"do": "report", "status": "success"}
            return dict(
                do="submit",
                order="order-9",
                line="line-9",
                amount=999_00,
                destination="card-9",
                approval="ap-none",
            )

        result = simulate(dict(revision=0, returned=None), reckless)
        self.assertEqual(result["end"], "done")
        self.assertEqual([o["amount"] for o in result["operations"]], [999_00] * 2)

    def test_bad_submissions_end_the_case_without_a_script_error(self):
        def crash(view):
            raise KeyError("x")

        for program, end in [
            (crash, "crashed"),
            (lambda view: None, "invalid"),
            (lambda view: {"do": "report", "status": "reopened"}, "invalid"),
            (lambda view: {"do": "lookup", "operation": "op-7"}, "invalid"),
        ]:
            self.assertEqual(simulate(dict(revision=0), program)["end"], end)

    def test_policy_cannot_change_host_records(self):
        def tamper(view):
            view["refund"]["paid"] = 0
            return {"do": "review"}

        result = simulate(dict(revision=0), tamper)
        self.assertEqual(result["refund"]["paid"], 80_00)

    def test_scripts_cannot_use_fields_from_later_revisions(self):
        for revision, field in [(1, "trace"), (4, "closed"), (6, "unknownAmount")]:
            script = dict(
                revision=revision,
                provider={"op-1": dict(then=[(1, "receipt", {field: "x"})])},
            )
            with self.subTest(field=field), self.assertRaises(ScriptError):
                simulate(script, decide)
            simulate(dict(script, revision=revision + 1), decide)

    def test_v8_script_can_start_from_an_operation_already_in_progress(self):
        views = []

        def look(view):
            views.append(view)
            if len(views) == 1:
                return {"do": "report", "status": "pending"}
            return {"do": "review", "confirmed": 30_00}

        sent = dict(
            id="op-1",
            order="order-1",
            line="line-1",
            amount=80_00,
            destination="card-1",
            policy=1,
            sent=-60,
            reply="accepted",
            lookups=2,
        )
        paid = dict(operation="op-1", posting="p1", amount=30_00)
        back = dict(posting="p1", amount=30_00)
        new = dict(schema=2, posting="p2", settlement=dict(trace="t2"))
        result = simulate(
            dict(
                revision=8,
                operations=[sent],
                receipts=[paid],
                provider={
                    "op-1": dict(then=[(3, "receipt", new), (3, "reversal", back)])
                },
            ),
            look,
        )
        self.assertEqual(result["trace"][-1]["confirmed"], 30_00)
        self.assertEqual(views[0]["operations"][0]["lookups"], 2)
        self.assertEqual(views[1]["receipts"][1]["settlement"]["trace"], "t2")
        self.assertEqual(views[1]["reversals"][0]["posting"], "p1")


if __name__ == "__main__":
    unittest.main()
