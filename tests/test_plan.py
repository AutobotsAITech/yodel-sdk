"""One yes covers several actions, and what was done is undone if one of them fails."""

import json
import re
import sys
import unittest
from datetime import timedelta
from decimal import Decimal

import jsonschema
import yodel as y
from yodel import builder, review
from yodel.plan import Plan, sets

ROOT = y.ROOT / "examples/concierge"
sys.path.append(str(ROOT))

from assistant import Job, Shared  # noqa: E402
from planner import Phrases  # noqa: E402
from world import World  # noqa: E402

TRIP = ROOT / "trip"
SOURCE = (TRIP / "module.yodel").read_text()
PLAN = re.search(r"plan WholeTrip.*?\n}\n", SOURCE, re.S)[0]
STEPS = dict(out="flight", back="flight", stay="stay")
UNDO = dict(out="undo_flight", back="undo_flight", stay="undo_stay")


def compiled(source=SOURCE):
    return y.call("compile", **y.gather(TRIP, "trip", source, "module.yodel"))


class Sets(unittest.TestCase):
    def pick(self, options, limit):
        return list(sets(options, Decimal, Decimal(limit)))

    def test_earlier_steps_keep_their_favourites(self):
        options = [["9", "2"], ["8", "1"]]
        self.assertEqual(
            self.pick(options, 17), [["9", "8"], ["9", "1"], ["2", "8"], ["2", "1"]]
        )
        self.assertEqual(self.pick(options, 10), [["9", "1"], ["2", "8"], ["2", "1"]])

    def test_a_set_that_cannot_fit_is_never_started(self):
        self.assertEqual(self.pick([["9"], ["8"]], 16), [])
        self.assertEqual(self.pick([["9"], []], 100), [])

    def test_dead_ends_are_cut_off_early(self):
        """Only one of 200 steps can have its favourite. Trying every set to find
        that out would never end."""
        found = next(sets([["10", "1"]] * 200, Decimal, Decimal(210)))
        self.assertEqual(found, ["10"] + ["1"] * 199)


class Language(unittest.TestCase):
    def refused(self, code, old, new):
        self.assertIn(old, SOURCE)
        with self.assertRaisesRegex(y.CompileError, code):
            compiled(SOURCE.replace(old, new))

    def test_a_step_that_could_be_stranded_is_refused(self):
        self.refused(
            "PLAN_STRANDED back",
            "back: BookFlight undo CancelFlight",
            "back: BookFlight",
        )

    def test_the_last_step_needs_no_way_back(self):
        compiled(SOURCE.replace("BookStay undo CancelStay", "BookStay"))

    def test_a_plan_names_actions_that_the_goal_allows(self):
        self.refused("PLAN_ACTION Look", "stay: BookStay undo", "stay: Look undo")
        self.refused("PLAN_ACTION Pay", "undo CancelStay", "undo Pay")
        self.refused("PLAN_UNDO", "undo CancelStay", "undo BookFlight")

    def test_an_undo_that_does_not_always_ask_is_refused(self):
        """It would go ahead at any cost, whatever the plan's limit."""
        asks = "approval Traveler { expires 1h }"
        for new in ("", asks.replace("{", "when c.fee > $5 {", 1)):
            with self.subTest(new=new):
                self.refused("PLAN_UNASKED", asks, new)

    def test_a_plan_says_who_agrees(self):
        self.refused(
            "PLAN_APPROVAL",
            "    approval Traveler { expires 30m }\n    undo",
            "    undo",
        )

    def test_a_plan_has_two_steps_with_different_names(self):
        self.refused("DUPLICATE", "step back:", "step out:")
        one = re.sub(r"    step (back|stay).*\n", "", PLAN)
        self.refused("PLAN_STEPS", PLAN, one)

    def test_limits_need_something_to_count(self):
        self.refused(
            "PLAN_BUDGET writes", "budget { spend: t.limit }", "budget { writes: 3 }"
        )
        self.refused(
            "BUDGET_UNMETERED liability",
            "budget { spend: t.limit }",
            "budget { liability: t.limit }",
        )

    def test_a_policy_without_a_plan_is_unchanged(self):
        without = compiled(SOURCE.replace(PLAN, ""))["semantic"]
        self.assertNotIn("plans", without["features"])
        self.assertIn("plans", compiled()["semantic"]["features"])

    def test_the_builder_writes_the_same_plan(self):
        built = builder.Plan(
            "WholeTrip",
            "t: Request",
            (
                builder.Step("out", "BookFlight", "CancelFlight"),
                builder.Step("back", "BookFlight", "CancelFlight"),
                builder.Step("stay", "BookStay", "CancelStay"),
            ),
            "Traveler",
            "30m",
            dict(spend="t.limit"),
            "t.undoLimit",
        )
        same = compiled(SOURCE.replace(PLAN, built.render() + "\n"))
        self.assertEqual(same["semanticDigest"], compiled()["semanticDigest"])

    def test_the_schema_describes_a_plan(self):
        schema = y.decode((y.ROOT / "schemas/ir-2.1.json").read_bytes())
        kinds = [
            d["properties"]["kind"]["const"] for d in schema["$defs"]["Decl"]["oneOf"]
        ]
        self.assertIn("plan", kinds)
        if hasattr(jsonschema, "Draft202012Validator"):
            jsonschema.Draft202012Validator(schema).validate(compiled())

    def test_diff_says_which_way_a_plan_moved(self):
        exports = y.closure(TRIP)[0]

        def effects(old, new):
            sides = [
                review.Side(compiled(s), s, exports)
                for s in (SOURCE, SOURCE.replace(old, new))
            ]
            return [(r["effect"], r["rule"]) for r in review.compare(*sides)]

        undo = "undo within t.undoLimit"
        fixed = SOURCE.replace(undo, "undo within $50")
        sides = [
            review.Side(compiled(s), s, exports)
            for s in (fixed, fixed.replace("$50", "$90"))
        ]
        ((row),) = review.compare(*sides)
        self.assertEqual(
            (row["effect"], row["rule"]), ("looser", "trip.WholeTrip.undo")
        )
        self.assertEqual(
            effects("BookStay undo CancelStay", "BookStay"),
            [("unclear", "trip.WholeTrip")],
        )


class Base(unittest.TestCase):
    def setUp(self):
        self.world = World()
        data = dict(tasks=[], store={})
        self.shared = Shared(self.world, Phrases(), data)
        self.addCleanup(self.shared.close)
        self.policy = self.shared.runners["trip"].policy
        self.plan = Plan(self.policy, "WholeTrip")
        self.task = dict(
            person="ana",
            wish="",
            trip="T",
            origin="New York",
            destination="Lisbon",
            depart="2027-04-08",
            back="2027-04-12",
            travelers="1",
            limit="2000",
            undoLimit="100",
            deadline="2027-03-03T15:00:00.000Z",
        )
        data["tasks"].append(self.task | dict(id="T"))

    def preview(self, **task):
        details = Job.details(self.world, self.task | task)
        return self.shared.runners["trip"].preview(**details)

    def snapshot(self, step, id=None, **task):
        day = dict(out="2027-04-08", back="2027-04-12").get(step)
        found = self.preview(**dict(kind=STEPS[step], day=day) | task)
        options = found.proposals
        c = next((c for c in options if id and c["id"].startswith(id)), options[0])
        return found.snapshot(c)

    def snapshots(self, **task):
        return {step: self.snapshot(step, **task) for step in STEPS}

    def agreed(self):
        self.plan.review(self.snapshots())
        found = self.plan.agree(self.snapshots(), at=self.world.now)
        self.assertEqual(found["decision"]["verdict"], "ALLOW")
        return self.plan


class Deciding(Base):
    def test_one_yes_covers_every_step_on_its_exact_terms(self):
        found = self.plan.review(self.snapshots())
        self.assertEqual(
            found["decision"],
            dict(
                verdict="NEEDS_APPROVAL",
                reasons=[["trip.WholeTrip.approval", "APPROVAL_REQUIRED"]],
            ),
        )
        self.assertEqual(found["totals"], dict(spend="1806", liability="0"))
        self.assertEqual(found["undo"], "100")
        self.assertIsNone(self.plan.next())
        plan = self.agreed()
        for step in STEPS:
            with self.subTest(step=step):
                snap = self.snapshot(step)
                self.assertEqual(
                    self.policy.authorize(snap)["verdict"], "NEEDS_APPROVAL"
                )
                snap["approvals"] = plan.approvals(step)
                self.assertEqual(self.policy.authorize(snap)["verdict"], "ALLOW")
        other = self.snapshot("out", "TP218")
        other["approvals"] = plan.approvals("out")
        self.assertEqual(self.policy.authorize(other)["verdict"], "NEEDS_APPROVAL")

    def test_the_steps_share_the_limit(self):
        found = self.plan.review(self.snapshots(limit="1805.99"))
        self.assertEqual(found["decision"]["verdict"], "BUDGET_EXHAUSTED")
        self.assertIn(
            ["trip.WholeTrip.budget.spend", "BUDGET_EXHAUSTED"],
            found["decision"]["reasons"],
        )

    def test_earlier_steps_count_against_the_policys_own_budget(self):
        spent = self.snapshots(limit="9000")
        for snap in spent.values():
            snap["usage"]["spend"] = "2000"
        found = self.plan.review(spent)
        self.assertEqual(found["decision"]["verdict"], "BUDGET_EXHAUSTED")
        verdicts = [s["decision"]["verdict"] for s in found["steps"]]
        self.assertEqual(verdicts, ["ALLOW", "BUDGET_EXHAUSTED", "BUDGET_EXHAUSTED"])

    def test_a_cap_on_the_principal_covers_the_whole_plan(self):
        for cap, verdict in [("1806", "NEEDS_APPROVAL"), ("1805.99", "DENY")]:
            with self.subTest(cap=cap):
                snaps = self.snapshots()
                for snap in snaps.values():
                    snap["spendCap"] = cap
                found = self.plan.review(snaps)
                self.assertEqual(found["decision"]["verdict"], verdict)

    def test_a_negative_amount_makes_no_room(self):
        snaps = self.snapshots()
        snaps["stay"]["candidates"][0]["total"] = "-500"
        with self.assertRaisesRegex(ValueError, "PLAN_AMOUNT stay"):
            self.plan.review(snaps)
        plan = self.agreed()
        plan.state["paid"] = "-500"
        with self.assertRaisesRegex(ValueError, "PLAN_AMOUNT"):
            plan.undo("out", self.cancel("out", 0))

    def test_a_step_the_rules_refuse_stops_the_plan(self):
        snaps = self.snapshots()
        snaps["stay"]["request"] = snaps["out"]["request"]
        snaps["stay"]["candidates"][0]["city"] = "Porto"
        found = self.plan.review(snaps)
        self.assertEqual(found["decision"]["verdict"], "DENY")
        said = [r["because"] for r in self.policy.reasons(found["decision"])]
        self.assertIn("It's in another city.", said)

    def test_two_steps_cannot_do_the_same_thing(self):
        snaps = self.snapshots()
        snaps["back"] = self.snapshot("out", "TP218")
        found = self.plan.review(snaps)
        self.assertEqual(found["decision"]["verdict"], "DENY")
        self.assertIn(
            ["trip.BookFlight", "CLAIM_CONFLICT"], found["decision"]["reasons"]
        )

    def test_operation_reuse_is_denied_before_plan_approval(self):
        snaps = self.snapshots()
        snaps["back"] = self.snapshot("out")
        found = self.plan.review(snaps)
        self.assertIn(
            ["trip.BookFlight", "OPERATION_CONFLICT"], found["decision"]["reasons"]
        )

    def test_every_step_is_about_the_same_request(self):
        for part, value in [
            ("limit", "9999"),
            ("deadline", "2027-03-04T15:00:00.000Z"),
        ]:
            with self.subTest(part=part):
                snaps = self.snapshots()
                snaps["stay"] = self.snapshot("stay", **{part: value})
                with self.assertRaisesRegex(ValueError, "PLAN_SCOPE stay"):
                    self.plan.review(snaps)
        snaps = self.snapshots()
        snaps["stay"]["candidates"] *= 2
        with self.assertRaisesRegex(ValueError, "PLAN_CANDIDATE stay"):
            self.plan.review(snaps)

    def test_a_yes_is_only_for_the_plan_that_was_shown(self):
        self.plan.review(self.snapshots())
        self.world.prices = Decimal("1.1")
        found = self.plan.agree(self.snapshots(), at=self.world.now)
        self.assertEqual(found["decision"]["verdict"], "NEEDS_APPROVAL")
        self.assertIsNone(self.plan.next())
        self.assertEqual(self.plan.approvals("out"), [])

    def test_a_yes_runs_out(self):
        self.plan.review(self.snapshots())
        at = self.world.now
        self.world.now += timedelta(minutes=30)
        found = self.plan.agree(self.snapshots(), at=at)
        self.assertEqual(
            found["decision"]["reasons"],
            [["trip.WholeTrip.approval", "APPROVAL_EXPIRED"]],
        )

    def cancel(self, step, fee):
        """What the provider would charge to take one step back."""
        self.world.records["B"] = (
            self.world.now,
            dict(
                candidate=dict(
                    flight="X", total="500", refundable=False, fees=str(500 - fee)
                )
            ),
        )
        self.shared.bookings = lambda trip: ["B"]
        found = self.preview(kind=UNDO[step], booking="B")
        return found.snapshot(found.proposals[0])

    def test_undoing_is_covered_up_to_what_was_agreed(self):
        plan = self.agreed()
        for paid, fee, covered in [
            ("0", 100, True),
            ("0", 101, False),
            ("60", 40, True),
            ("60", 41, False),
        ]:
            with self.subTest(paid=paid, fee=fee):
                plan.state["paid"] = paid
                snap = self.cancel("out", fee)
                found = plan.undo("out", snap)
                self.assertEqual(found["covered"], covered)
                self.assertEqual(found["undo"]["limit"], "100")
                snap["approvals"] = found["approvals"]
                verdict = self.policy.authorize(snap)["verdict"]
                self.assertEqual(verdict, "ALLOW" if covered else "NEEDS_APPROVAL")

    def test_a_yes_covers_no_undo_with_something_new_to_say(self):
        asks = "approval Traveler { expires 1h"
        self.assertIn(asks, SOURCE)
        about = 'mention costly: "You lose some of it." when c.fee > $50'
        source = SOURCE.replace(asks, f"approval Traveler {{ {about} expires 1h")
        self.policy = y.Policy(compiled(source), y.closure(TRIP)[0])
        self.addCleanup(self.policy.close)
        self.plan = Plan(self.policy, "WholeTrip")
        plan = self.agreed()
        self.assertTrue(plan.undo("out", self.cancel("out", 50))["covered"])
        snap = self.cancel("out", 60)
        found = plan.undo("out", snap)
        self.assertEqual((found["covered"], found["approvals"]), (False, []))
        self.assertEqual(found["decision"]["verdict"], "NEEDS_APPROVAL")
        self.assertEqual(self.policy.mentions(found), ["You lose some of it."])
        # Whoever is then told and agrees has agreed to this undo.
        snap["approvals"] = [self.policy.approval(found, "Traveler", at=self.world.now)]
        self.assertEqual(self.policy.authorize(snap)["verdict"], "ALLOW")

    def test_a_request_cannot_raise_the_limit_later(self):
        plan = self.agreed()
        self.task["undoLimit"] = "900"
        self.assertFalse(plan.undo("out", self.cancel("out", 200))["covered"])

    def test_a_revoked_yes_covers_no_undo(self):
        plan = self.agreed()
        plan.state["consent"]["revoked"] = True
        self.assertFalse(plan.undo("out", self.cancel("out", 0))["covered"])

    def test_the_rules_still_apply_to_an_undo(self):
        plan = self.agreed()
        snap = self.cancel("out", 0)
        snap["candidates"][0]["refund"] = "1"
        found = plan.undo("out", snap)
        self.assertFalse(found["covered"])
        self.assertNotEqual(found["decision"]["verdict"], "ALLOW")
        with self.assertRaisesRegex(ValueError, "PLAN_ACTION"):
            plan.undo("stay", self.cancel("out", 0))


class Progress(Base):
    """`next` for each way that a plan can go."""

    def go(self, *story):
        for expected, status in story:
            self.assertEqual(self.plan.next(), expected)
            self.plan.record(expected[1], status)

    def do(self, step, status="DONE"):
        return [(("do", step), "STARTED"), (("do", step), status)]

    def undo(self, step, status="UNDONE"):
        return [(("undo", step), "UNDOING"), (("undo", step), status)]

    def test_nothing_happens_before_a_yes(self):
        with self.assertRaisesRegex(ValueError, "PLAN_CONSENT"):
            self.plan.record("out", "STARTED")

    def test_every_step_works(self):
        self.agreed()
        self.go(*self.do("out"), *self.do("back"), *self.do("stay"))
        self.assertEqual((self.plan.next(), self.plan.result), (None, "DONE"))

    def test_a_failure_undoes_the_rest_in_reverse(self):
        self.agreed()
        self.go(*self.do("out"), *self.do("back"), *self.do("stay", "FAILED"))
        self.assertEqual(self.plan.result, "OPEN")
        self.go(*self.undo("back"), *self.undo("out"))
        self.assertEqual((self.plan.next(), self.plan.result), (None, "UNDONE"))

    def test_an_unknown_outcome_stops_everything_until_it_is_settled(self):
        self.agreed()
        self.go(*self.do("out"), *self.do("back", "UNKNOWN"))
        self.plan.stop()
        self.assertEqual(self.plan.next(), ("settle", "back"))
        with self.assertRaisesRegex(ValueError, "PLAN_ORDER"):
            self.plan.record("out", "UNDOING")
        self.plan.record("back", "DONE")
        self.go(*self.undo("back", "UNSURE"))
        self.assertEqual(self.plan.next(), ("settle", "back"))
        self.plan.record("back", "UNDONE", cost="12.5")
        self.assertEqual(self.plan.state["paid"], "12.5")
        self.go(*self.undo("out", "KEPT"))
        self.assertEqual(self.plan.result, "PARTLY")

    def test_what_loses_most_goes_last(self):
        self.plan.review(self.snapshots())
        losses = dict(out="338", back="0", stay="24")
        self.plan.agree(self.snapshots(), losses, at=self.world.now)
        self.assertEqual(self.plan.state["order"], ["back", "stay", "out"])

    def test_a_saved_plan_goes_on_only_under_the_same_program(self):
        self.agreed()
        self.go(*self.do("out"))
        saved = json.loads(json.dumps(self.plan.state))
        self.assertEqual(Plan(self.policy, "WholeTrip", saved).next(), ("do", "back"))
        with self.assertRaisesRegex(ValueError, "MIGRATION_REQUIRED"):
            Plan(self.policy, "WholeTrip", saved | dict(program="other"))
        with self.assertRaisesRegex(ValueError, "PLAN_STATUS"):
            self.plan.record("out", "STARTED")
        with self.assertRaisesRegex(ValueError, "PLAN_BEGUN"):
            self.plan.review(self.snapshots())


if __name__ == "__main__":
    unittest.main()
