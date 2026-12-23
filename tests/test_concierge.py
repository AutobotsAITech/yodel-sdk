"""The travel, shopping and calendar assistant keeps to its policies end to end."""

import json
import os
import runpy
import sys
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import yodel as y
from yodel import cases, explorer, rehearsal

ROOT = y.ROOT / "examples/concierge"
sys.path.append(str(ROOT))

import build  # noqa: E402
import claude  # noqa: E402
from claude import asker  # noqa: E402
from concierge import Concierge  # noqa: E402
from planner import Model, Phrases, checked  # noqa: E402
from world import World  # noqa: E402

TRIP = "plan a trip from New York to Lisbon from 2027-04-08 to 2027-04-12 under $"
TODAY = date(2027, 3, 1)
LAS_VEGAS = dict(
    kind="trip",
    origin="Mountain View",
    destination="Las Vegas",
    depart="2028-01-03",
    back="2028-01-07",
)
CUBES = "buy packing cubes by 2027-03-08 under $"


class Policies(unittest.TestCase):
    def test_every_policy_passes_its_cases_and_has_no_unsafe_path(self):
        for name in build.POLICIES:
            with self.subTest(name=name):
                self.assertGreater(cases.run(ROOT / name)["passed"], 5)
                report = explorer.verify(ROOT / name)
                self.assertEqual(explorer.found(report), [])
                verdicts = {p["verdict"] for p in report["properties"]}
                self.assertNotIn("BOUNDED", verdicts)
                with y.load(ROOT / name) as policy:
                    self.assertEqual(policy.warnings, [])

    def test_the_exports_match_the_builder(self):
        for name in build.POLICIES:
            with self.subTest(name=name):
                kept = y.decode((ROOT / name / "exports.json").read_bytes())
                self.assertEqual(kept, build.build(name))

    def test_every_rule_has_a_name_and_words_for_the_customer(self):
        # Once one rule has words, `yodel check --strict` asks for the rest.
        for name in build.POLICIES:
            with self.subTest(name=name), y.load(ROOT / name) as policy:
                self.assertTrue(policy.bundle["messages"])
                self.assertEqual(policy.warnings, [])


class Desk(unittest.TestCase):
    def setUp(self):
        self.world = World()
        self.desk = Concierge(self.world, Phrases())
        self.addCleanup(lambda desk=self.desk: desk.shared.close())

    def reply(self, word="yes"):
        (q,) = self.desk.questions()
        return self.desk.answer(q["id"], word, q["terms"])

    def actions(self):
        return [action for _, action, _ in self.world.sent]


class Customers(Desk):
    def test_a_whole_trip_is_booked_and_put_on_the_calendar(self):
        self.desk.tell(TRIP + "2000")
        self.assertEqual(self.world.sent, [])
        self.assertIn("Done: your trip", " ".join(self.reply()))
        self.assertEqual(
            self.actions(),
            ["BookFlight", "BookFlight", "BookStay", "AddEvent", "AddEvent"],
        )
        self.assertEqual(self.desk.questions(), [])
        spent = sum(Decimal(c.get("total", 0)) for _, _, c in self.world.sent)
        self.assertEqual(Decimal(self.world.remaining()), 2500 - spent)

    def test_a_trip_that_cannot_fit_buys_nothing(self):
        # The flight there costs $275, but nothing leaves room for the rest.
        (line,) = self.desk.tell(TRIP + "700")
        self.assertIn("The whole trip costs at least $720.00", line)
        self.assertEqual((self.world.sent, self.desk.questions()), ([], []))
        self.world.budget = Decimal(710)
        self.assertIn("household budget has $710.00", self.desk.tell(TRIP + "2000")[0])

    def test_the_whole_trip_stays_within_the_limit(self):
        # The best flights and the best room each fit $1300, but not together.
        self.desk.tell(TRIP + "1300")
        self.reply()
        spent = [Decimal(c["total"]) for _, _, c in self.world.sent if "total" in c]
        self.assertEqual(len(spent), 3)
        self.assertLessEqual(sum(spent), 1300)

    def test_a_small_order_needs_nobody_and_a_no_sends_nothing(self):
        self.assertIn("Done", self.desk.tell(CUBES + "60")[0])
        self.desk.tell("buy noise-canceling headphones by 2027-03-08 under $300")
        self.assertIn("You said no", self.reply("no")[0])
        self.assertEqual(self.actions(), ["PlaceOrder"])

    def test_another_offers_something_else_and_then_runs_out(self):
        self.desk.tell(TRIP + "2000")
        seen = []
        while qs := self.desk.questions():
            seen.append(qs[0]["text"])
            self.reply("another")
        self.assertEqual(len(seen), len(set(seen)), seen)
        self.assertEqual(self.world.sent, [])

    def test_a_meeting_avoids_what_is_already_there(self):
        self.desk.tell("schedule planning with Sam for 90 minutes on 2027-03-04")
        self.assertIn("12:00 PM", self.desk.questions()[0]["text"])

    def test_moving_an_event_may_overlap_only_itself(self):
        self.desk.tell("move dentist to 2027-03-04")
        self.reply()
        ((_, action, slot),) = self.world.sent
        self.assertEqual(action, "MoveEvent")
        self.assertEqual(slot["starts"], self.world.local(date(2027, 3, 4), 10))

    def test_a_return_is_done_when_the_money_arrives(self):
        self.desk.tell(CUBES + "60")
        paid = self.world.remaining()
        self.desk.tell("return packing cubes")
        self.reply()
        self.assertEqual(self.desk.wait(days=2), [])
        self.assertEqual(self.world.remaining(), paid)
        self.assertIn("Done", self.desk.wait(days=3)[0])
        self.assertEqual(self.world.remaining(), "2500")

    def test_a_short_refund_is_not_done(self):
        self.desk.tell(CUBES + "60")
        self.world.fault = "underpaid"
        self.desk.tell("return packing cubes")
        self.reply()
        (line,) = self.desk.wait(days=5)
        self.assertIn("Not settled yet", line)

    def test_one_purchase_is_returned_once(self):
        self.desk.tell(CUBES + "60")
        self.desk.tell("return packing cubes")
        self.desk.tell("return packing cubes")
        first, second = self.desk.questions()
        self.desk.answer(first["id"], "yes", first["terms"])
        lines = self.desk.answer(second["id"], "yes", second["terms"])
        self.assertIn("already have one", lines[0])
        self.assertEqual(self.actions().count("ReturnItem"), 1)

    def test_nobody_can_return_what_somebody_else_bought(self):
        self.desk.tell(CUBES + "60")
        self.desk.person = "bob"
        (line,) = self.desk.tell("return packing cubes")
        self.assertIn("Somebody else bought it", line)
        self.assertEqual(self.desk.questions(), [])
        self.assertNotIn("ReturnItem", self.actions())

    def test_nobody_can_answer_what_somebody_else_was_asked(self):
        self.desk.tell(CUBES + "60")
        self.desk.tell("return packing cubes")
        self.desk.tell(TRIP + "2000")
        sent, asked = self.actions(), self.desk.questions()
        self.assertEqual(len(asked), 2)
        self.desk.person = "bob"
        for q in asked:
            for word in ("yes", "no", "another"):
                with self.subTest(id=q["id"], word=word):
                    with self.assertRaisesRegex(ValueError, "somebody else"):
                        self.desk.answer(q["id"], word, q["terms"])
        self.assertEqual((self.actions(), self.desk.questions()), (sent, asked))
        self.desk.person = "ana"
        for q in asked:
            self.desk.answer(q["id"], "yes", q["terms"])
        self.assertIn("ReturnItem", self.actions())
        self.assertIn("BookStay", self.actions())

    def test_a_fee_the_customer_did_not_accept_stops_a_cancellation(self):
        self.desk.tell(TRIP + "900")
        self.reply()
        lines = self.desk.tell("cancel lisbon to new york")
        self.assertIn("The fee is higher", lines[0])
        self.assertNotIn("CancelBooking", self.actions())
        self.desk.tell("cancel lisbon to new york if the fee is under $400")
        cancel = next(q for q in self.desk.questions() if q["id"].startswith("cancel"))
        self.desk.answer(cancel["id"], "yes", cancel["terms"])
        self.assertIn("CancelBooking", self.actions())
        lines = self.desk.tell("cancel lisbon to new york if the fee is under $400")
        self.assertIn("no purchase", lines[0])

    def test_a_cancelled_flight_is_replaced_by_a_different_one(self):
        self.desk.tell(TRIP + "2000")
        self.reply()
        run = "trip-1/out"
        late = self.desk.news(run, cancelled=False, delay=45, slack=600)
        self.assertIn("45 minutes late", late[0])
        self.assertEqual(self.desk.news(run, cancelled=False, delay=5, slack=600), [])
        self.desk.news(run, cancelled=True, delay=0, slack=600)
        q = next(q for q in self.desk.questions() if "again" in q["id"])
        self.assertNotIn("TP 210", q["text"])


class Trouble(Desk):
    def test_a_yes_counts_a_few_minutes_after_the_question(self):
        self.desk.tell("buy noise-canceling headphones by 2027-03-08 under $300")
        self.world.now += timedelta(minutes=7, seconds=3)
        self.assertIn("Done", self.reply()[0])

    def test_a_price_that_moves_after_a_yes_is_asked_again(self):
        self.desk.tell(TRIP + "2000")
        (q,) = self.desk.questions()
        self.world.prices = Decimal("1.1")
        self.desk.answer(q["id"], "yes", q["terms"])
        self.assertEqual(self.world.sent, [])
        (again,) = self.desk.questions()
        self.assertNotEqual(again["terms"], q["terms"])
        self.assertIn("$651.20", again["text"])
        self.reply()
        self.assertEqual(self.world.sent[0][2]["total"], "651.2")

    def test_a_yes_survives_a_change_that_leaves_its_terms_alone(self):
        """Something else spends from the same budget while the customer decides."""
        self.desk.tell(TRIP + "2000")
        self.desk.tell(CUBES + "60")
        self.reply()
        self.assertEqual(self.desk.questions(), [])
        self.assertEqual(self.actions().count("BookFlight"), 2)

    def test_two_errands_cannot_spend_the_same_money(self):
        self.world.budget = Decimal(300)
        for _ in range(2):
            self.desk.tell("buy noise-canceling headphones by 2027-03-08 under $300")
        first, second = self.desk.questions()
        self.desk.answer(first["id"], "yes", first["terms"])
        lines = self.desk.answer(second["id"], "yes", second["terms"])
        self.assertIn("There isn't enough left", lines[0])
        self.assertEqual(self.actions(), ["PlaceOrder"])

    def test_an_old_yes_runs_out(self):
        self.desk.tell("buy noise-canceling headphones by 2027-03-08 under $300")
        (q,) = self.desk.questions()
        with self.assertRaisesRegex(ValueError, "isn't open"):
            self.desk.answer(q["id"], "yes", "0" * 64)
        # Say yes, but let time pass before the desk goes on.
        self.desk.runs[q["id"]].answer("yes", q["terms"])
        self.world.now += timedelta(hours=1)
        self.desk.go()
        self.assertEqual(self.world.sent, [])
        self.assertNotEqual(self.desk.questions()[0]["terms"], q["terms"])

    def test_a_late_reply_is_traced_and_never_sent_twice(self):
        self.world.fault = "late"
        lines = self.desk.tell(CUBES + "60")
        self.assertIn("I didn't hear back", lines[0])
        self.desk.wait(minutes=1)
        self.assertIn("Done", self.desk.wait(minutes=5)[0])
        self.assertEqual(len(self.world.sent), 1)

    def test_a_request_that_never_arrived_gives_the_money_back(self):
        for fault, words in [("lost", "never arrived"), ("refused", "turned it down")]:
            with self.subTest(fault=fault):
                self.world.fault = fault
                self.assertIn(words, self.desk.tell(CUBES + "60")[0])
                self.assertEqual(self.world.remaining(), "2500")
                kept = self.desk.shared.store.get(self.desk.runs["buy-1"].id)
                self.assertEqual((kept.claims, kept.unresolved), ((), False))

    def test_an_overcharge_is_never_reported_as_done(self):
        self.world.fault = "overcharged"
        (line,) = self.desk.tell(CUBES + "60")
        self.assertIn("you agreed to", line)
        self.assertIn("a person", line)
        self.assertIn("shopping:buy-1", self.desk.dump()["unsettled"])

    def test_silence_ends_with_a_person_and_not_with_a_guess(self):
        self.world.fault = "late"
        self.desk.tell(CUBES + "60")
        ((operation, _, _),) = self.world.sent
        at, record = self.world.records[operation]
        self.world.records[operation] = (at + timedelta(days=9), record)
        lines = [x for _ in range(6) for x in self.desk.wait(minutes=1)]
        self.assertEqual(len(lines), 1)
        self.assertIn("Not settled yet", lines[0])
        self.assertIn(operation, self.world.held)

    def test_a_flight_that_has_left_is_never_booked(self):
        """Even if a planner lets the date through."""
        r = dict(LAS_VEGAS, depart="2027-01-04", back="2027-01-08")
        self.desk.add(r, "")
        self.assertIn("It has already left", self.desk.go()[0])
        self.assertEqual(self.world.sent, [])

    def test_a_soon_expired_passport_stops_the_flight(self):
        self.world.passport = datetime(2027, 8, 1, tzinfo=timezone.utc)
        self.assertIn("Your passport expires", self.desk.tell(TRIP + "2000")[0])


class Halfway(Desk):
    """Something goes wrong after part of a trip is booked."""

    def go(self, limit="2000", **faults):
        self.desk.tell(TRIP + limit)
        self.world.faults = faults
        return self.reply()

    def test_what_was_booked_is_cancelled_in_reverse(self):
        lines = self.go(BookStay="refused")
        self.assertEqual(
            self.actions(),
            ["BookFlight", "BookFlight", "BookStay", "CancelFlight", "CancelFlight"],
        )
        out, back, _, *undone = (c for _, _, c in self.world.sent)
        flights = [self.world.sent[i][0] for i in (1, 0)]
        self.assertEqual([c["booking"] for c in undone], flights)
        self.assertIn(
            "nothing is booked any more. Cancelling cost you $0.00", lines[-1]
        )
        # The money is back, and nothing is left to confuse a second try.
        self.assertEqual(self.world.remaining(), "2500")
        self.assertEqual(self.desk.dump()["unsettled"], [])
        self.assertEqual(self.desk.known()["bought"], [])
        self.desk.tell(TRIP + "2000")
        self.assertIn("Done", " ".join(self.reply()))

    def test_the_booking_that_would_lose_most_comes_last(self):
        # At this price one flight is nonrefundable, so the room goes first.
        self.go("1100", BookFlight="refused")
        self.world.sent.clear()
        self.desk.tell(TRIP + "1100")
        self.reply()
        refundable = [c["refundable"] for _, _, c in self.world.sent if "total" in c]
        self.assertEqual(refundable, sorted(refundable, reverse=True))
        self.assertIn(False, refundable)

    def strand(self):
        """Book two nonrefundable flights, then lose the room."""
        self.desk.tell(TRIP + "730")
        journey = self.desk.trips["trip-1"]
        losses = [Decimal(x["base"]) for x in journey.state["picks"].values()][:2]
        self.assertEqual(losses, [221, 221])
        # Nothing here is known to lose money, so the room stays last.
        with mock.patch("journey.loss", return_value="0"):
            self.world.faults = dict(BookStay="refused")
            return self.reply()

    def test_a_costly_undo_is_asked_about_first(self):
        self.strand()
        self.assertNotIn("CancelFlight", self.actions())
        (q,) = self.desk.questions()
        self.assertIn("keeping back $221.00", q["text"])
        self.reply("yes")
        (q,) = self.desk.questions()
        lines = self.reply("no")
        self.assertEqual(self.actions().count("CancelFlight"), 1)
        self.assertIn("only part of it is booked: XQ 9 New York to Lisbon", lines[-1])

    def test_undoing_adds_up_against_what_was_agreed(self):
        """Each undo is within the limit, but not both."""
        self.desk.add(LAS_VEGAS | dict(limit="730", undoLimit="300"), "")
        self.desk.go()
        with mock.patch("journey.loss", return_value="0"):
            self.world.faults = dict(BookStay="refused")
            self.reply()
        self.assertEqual(self.actions().count("CancelFlight"), 1)
        self.assertIn("keeping back $221.00", self.desk.questions()[0]["text"])

    def test_nothing_is_undone_while_a_request_is_open(self):
        lines = self.go(BookStay="late")
        self.assertIn("I didn't hear back", " ".join(lines))
        self.assertNotIn("CancelFlight", self.actions())
        self.assertIn("Done: your trip", " ".join(self.desk.wait(minutes=6)))
        self.assertEqual(self.actions().count("BookStay"), 1)

    def test_an_unclear_outcome_waits_for_a_person(self):
        for happened, ends in [(True, "Done: your trip"), (False, "nothing is booked")]:
            with self.subTest(happened=happened):
                self.setUp()
                lines = self.go(BookStay="overcharged")
                self.assertIn("Not settled yet", " ".join(lines))
                self.assertEqual(self.desk.wait(days=1), [])
                self.assertNotIn("CancelFlight", self.actions())
                with self.assertRaisesRegex(ValueError, "doesn't need"):
                    self.desk.settle("trip-1/out", True)
                if not happened:
                    # While the hotel shows a booking, nobody can say there is none.
                    with self.assertRaisesRegex(ValueError, "RECEIPT_EXISTS"):
                        self.desk.settle("trip-1/stay", False)
                    del self.world.records[self.world.sent[-1][0]]
                lines = self.desk.settle("trip-1/stay", happened)
                self.assertIn(ends, " ".join(lines))

    def test_an_undo_that_goes_wrong_stops_there(self):
        lines = self.go(BookStay="refused", CancelFlight="underpaid")
        self.assertIn("Not settled yet", " ".join(lines))
        self.assertEqual(self.actions().count("CancelFlight"), 1)
        lines = self.desk.settle("trip-1/back/undo", True)
        self.assertEqual(self.actions().count("CancelFlight"), 2)
        self.assertIn("nothing is booked any more", lines[-1])

    def test_an_undo_that_keeps_getting_lost_is_given_up_on(self):
        send = self.world.send

        def drop(operation, action, c, by):
            if action == "CancelFlight":
                self.world.faults[action] = "lost"
            return send(operation, action, c, by)

        self.world.send = drop
        lines = self.go(BookStay="refused")
        self.assertEqual(self.actions().count("CancelFlight"), 6)
        self.assertIn("only part of it is booked", lines[-1])

    def test_a_step_whose_price_moved_still_has_to_fit_the_trip(self):
        """The flights fit $1810 by themselves, but not with the room to come."""
        send = self.world.send

        def pricier(*request):
            self.world.prices = Decimal("1.1")
            return send(*request)

        self.world.send = pricier
        self.desk.tell(TRIP + "1810")
        self.reply()
        (q,) = self.desk.questions()
        self.assertEqual(q["id"], "trip-1/back")
        self.assertNotIn("$651.20", q["text"])
        self.reply()
        spent = [Decimal(c["total"]) for _, _, c in self.world.sent if "total" in c]
        self.assertEqual(len(spent), 3)
        self.assertLessEqual(sum(spent), 1810)

    def test_a_step_whose_price_moved_is_asked_about_by_itself(self):
        send = self.world.send

        def pricier(*request):
            self.world.prices = Decimal("1.1")
            return send(*request)

        self.world.send = pricier
        self.desk.tell(TRIP + "2000")
        self.reply()
        (q,) = self.desk.questions()
        self.assertEqual(q["id"], "trip-1/back")
        self.assertIn("$651.20", q["text"])
        self.assertEqual(self.actions(), ["BookFlight"])
        lines = self.reply("no")
        self.assertEqual(self.actions(), ["BookFlight", "CancelFlight"])
        self.assertIn("nothing is booked any more", lines[-1])


class Restarts(Desk):
    def resume(self):
        saved = json.loads(json.dumps(self.desk.dump()))
        self.desk.shared.close()
        self.desk = Concierge(self.world, Phrases(), saved=saved)
        self.addCleanup(self.desk.shared.close)

    def test_an_answer_can_come_after_a_restart(self):
        self.desk.tell(TRIP + "2000")
        self.resume()
        self.world.faults = dict(BookStay="late")
        self.reply()
        self.resume()
        self.assertIn("Done: your trip", " ".join(self.desk.wait(minutes=6)))
        self.assertEqual(self.actions().count("BookFlight"), 2)

    def test_a_crash_at_any_point_of_a_trip_repeats_nothing(self):
        """Fail the room, so that both booking and cancelling are interrupted."""
        for at in range(5):
            for sent in (True, False):
                with self.subTest(at=at, sent=sent):
                    self.setUp()
                    self.desk.tell(TRIP + "2000")
                    self.world.faults = dict(BookStay="refused")
                    send, count = self.world.send, iter(range(9))

                    def crash(*request):
                        now = next(count) == at
                        if now and not sent:
                            raise KeyboardInterrupt
                        answer = send(*request)
                        if now:
                            raise KeyboardInterrupt
                        return answer

                    self.world.send = crash
                    with self.assertRaises(KeyboardInterrupt):
                        self.reply()
                    self.world.send = send
                    self.resume()
                    lines = self.desk.go()
                    operations = [o for o, _, _ in self.world.sent]
                    self.assertEqual(len(operations), len(set(operations)))
                    self.assertIn("nothing is booked any more", lines[-1])
                    self.assertEqual(self.world.remaining(), "2500")

    def test_a_crash_around_a_request_never_sends_it_twice(self):
        for sent in (True, False):
            with self.subTest(sent=sent):
                self.setUp()
                send = self.world.send

                def crash(*request):
                    if sent:
                        send(*request)
                    raise KeyboardInterrupt

                self.world.send = crash
                with self.assertRaises(KeyboardInterrupt):
                    self.desk.tell(CUBES + "60")
                self.world.send = send
                self.resume()
                lines = self.desk.go()
                self.assertEqual(len(self.world.sent), int(sent))
                self.assertIn("Done" if sent else "never arrived", lines[0])


class Outside(World):
    """The shops, following the script of a rehearsal."""

    def __init__(self, clock):
        self.clock, self.play, self.plays = clock, "accept", []
        super().__init__()

    now = property(lambda self: self.clock.now, lambda self, at: None)

    def send(self, operation, action, c, by):
        play, self.play = self.play, "accept"
        self.plays.append(play)
        faults = dict(refuse="refused", vanish="lost", short="overcharged")
        self.fault = faults.get(play)
        reply = super().send(operation, action, c, by)
        if play == "late":
            at, record = self.records[operation]
            self.records[operation] = (at + rehearsal.LATE, record)
        return "lost" if play in ("lose", "late") else reply

    def trace(self, operation):
        final, receipt = super().trace(operation)
        sent = [o for o, _, _ in self.sent]
        if receipt and self.plays[sent.index(operation)] == "unpaid":
            receipt["accepted"] = False
        return final, receipt


class Errands(y.Stage):
    """The shopping policy on stage, behind the whole desk."""

    CUBES, HEADPHONES = "packing cubes", "noise-canceling headphones"

    def __init__(self, clock, store):
        super().__init__(clock, store)
        self.world, self.lines, self.items = Outside(clock), [], {}
        self.desk = Concierge(self.world, Phrases(), store=store)

    @property
    def runner(self):
        return self.desk.shared.runners["shopping"]

    def start(self, key, ask):
        items = [self.HEADPHONES if ask else self.CUBES]
        items += ["umbrella"] * (key != "a")
        self.items[key] = items
        need = self.world.local(self.clock.now.date() + timedelta(days=60), 23)
        task = dict(id=key, kind="buy", person="ana", wish="", after=None)
        task |= dict(items=items, limit="300", needBy=need)
        self.desk.data["tasks"].append(task)
        return self.desk.start(task).run

    def turn(self):
        self.lines += self.desk.go()

    def restart(self):
        saved = json.loads(json.dumps(self.desk.dump()))
        self.close()
        self.desk = Concierge(self.world, Phrases(), saved=saved, store=self.store)

    def close(self):
        self.desk.shared.close()

    def person(self, question, yes):
        word = "yes" if yes else "no"
        self.lines += self.desk.answer(question.key, word, question.id)

    def provider(self, play):
        self.world.play = play

    def received(self):
        return [
            rehearsal.Received(o, {k: c[k] for k in ("seller", "lines")}, play)
            for (o, _, c), play in zip(self.world.sent, self.world.plays)
        ]

    def facts(self, change):
        self.world.budget = Decimal(0)

    def model(self, change):
        self.world.prices = Decimal("1.1")

    def told(self, key):
        start = f"Done: {', '.join(self.items[key])} from"
        return any(line.startswith(start) for line in self.lines)


class Rehearsed(unittest.TestCase):
    def test_shopping_passes_a_rehearsal(self):
        at_once = "The customer is at the screen, so an answer is used at once"
        household = "There is one household, and an errand belongs to it"
        offers = "Proposals come from the shops. The model only picks one"
        report = y.rehearse(
            Errands,
            skip=dict(
                again="Asking twice means buying two",
                undone="A shop's receipt doesn't show that an order was cancelled",
                foreign=household,
                other=household,
                lying=offers,
                astray=offers,
                withdrawn=at_once,
                outdated=at_once,
            ),
        )
        report.check()


class Planners(unittest.TestCase):
    def test_a_plan_takes_only_what_it_was_asked_for(self):
        good = dict(kind="buy", items=["umbrella"], limit="20")
        self.assertEqual(checked([good], TODAY), [good])
        for bad in [
            None,
            [dict(good, approved=True)],
            [dict(good, limit="-5")],
            [dict(good, limit="1e9")],
            [dict(good, items=[])],
            [dict(good, by="2027-02-31")],
            [dict(good, by="2027-02-28")],
            [LAS_VEGAS | dict(back="2028-01-03")],
            [dict(kind="pay", to="Mallory")],
            [dict(kind="trip", origin="New York")],
            [good] * 9,
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                checked(bad, TODAY)

    def test_a_hostile_model_cannot_get_past_the_policy(self):
        def ask(instructions, given, schema):
            if "requests" in schema["properties"]:
                return dict(
                    requests=[
                        dict(
                            kind="buy",
                            items=["noise-canceling headphones"],
                            limit="999999",
                        )
                    ]
                )
            self.assertFalse(hasattr(self, "offers"), "asked twice")
            self.offers = given["offers"]
            return dict(id="RefillClub")

        world = World()
        with Concierge(world, Model(ask)) as desk:
            desk.tell("get me headphones")
            # It never sees a subscription or a badly rated shop.
            self.assertEqual(set(self.offers), {"CornerGoods", "Parcel&Co"})
            self.assertEqual(len(desk.questions()), 1)
            self.assertEqual(world.sent, [])

    def test_the_claude_adapter_returns_the_tool_input(self):
        sent = []

        def reply(*blocks):
            return lambda body: sent.append(body) or dict(content=list(blocks))

        call = dict(type="tool_use", name="reply", input=dict(id="A"))
        text = dict(type="text", text="Sure")
        self.assertEqual(asker("m", reply(text, call))("Pick", {}, {}), dict(id="A"))
        self.assertIsNone(asker("m", reply(text))("Pick", {}, {}))
        self.assertEqual(sent[0]["tools"][0]["name"], "reply")


class Conversations(unittest.TestCase):
    """A scripted model stands in for the real one."""

    def talk(self, *replies):
        self.given, replies = [], list(replies)

        def ask(instructions, given, schema):
            if "requests" not in schema["properties"]:
                return dict(id=next(iter(given["offers"])))
            self.given.append(json.loads(json.dumps(given)))
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        self.world = World()
        self.desk = Concierge(self.world, Model(ask))
        self.addCleanup(self.desk.shared.close)
        with mock.patch.object(sys, "path", [str(ROOT), *sys.path]):
            self.turn = runpy.run_path(str(ROOT / "__main__.py"))["turn"]

    def test_vague_dates_are_asked_about_and_then_planned(self):
        question = "Would Monday, January 3 to Friday, January 7 suit you?"
        self.talk(
            dict(requests=[], question=question),
            dict(requests=[LAS_VEGAS]),
            dict(requests=[], question="What else?"),
        )
        said = "a trip from Mountain View to Las Vegas in the first week of January"
        self.assertEqual(self.turn(self.desk, said), [question])
        self.assertEqual(self.desk.questions(), [])
        self.turn(self.desk, "yes")
        self.assertEqual(self.given[0]["today"], "Monday 2027-03-01")
        self.assertEqual(
            [s["text"] for s in self.given[1]["conversation"]],
            [said, question, "yes"],
        )
        (q,) = self.desk.questions()
        self.assertIn("Mountain View to Las Vegas, Mon Jan 3", q["text"])
        self.assertIn("Las Vegas to Mountain View", q["text"])
        # That is done with, so the next message starts afresh.
        self.turn(self.desk, "hello")
        self.assertEqual(len(self.given[2]["conversation"]), 1)
        self.assertEqual(self.given[2]["known"]["waiting"], [q["text"]])

    def test_a_yes_to_the_model_never_spends_money(self):
        self.talk(
            dict(requests=[LAS_VEGAS]),
            dict(requests=[], question="Shall I look for a hotel too?"),
            dict(requests=[], question="Which city?"),
        )
        self.turn(self.desk, "las vegas")
        self.assertEqual(len(self.desk.questions()), 1)
        self.turn(self.desk, "and somewhere to stay")
        self.turn(self.desk, "yes")
        self.assertEqual(self.world.sent, [])

    def test_loose_words_are_not_consent(self):
        ask = "Please reply with just yes, no or another."
        self.talk(dict(requests=[LAS_VEGAS]), dict(requests=[], question=ask))
        self.turn(self.desk, "las vegas")
        self.assertEqual(self.turn(self.desk, "sure, sounds good"), [ask])
        self.assertEqual(self.world.sent, [])

    def test_a_bad_reply_gets_one_more_try(self):
        past = dict(LAS_VEGAS, depart="2027-01-04", back="2027-01-08")
        self.talk(dict(requests=[past]), dict(requests=[LAS_VEGAS]), None, None)
        self.turn(self.desk, "las vegas")
        self.assertIn("before today", self.given[1]["problem"])
        self.assertEqual(len(self.desk.questions()), 1)
        with self.assertRaisesRegex(ValueError, "say it another way"):
            self.turn(self.desk, "hmm")

    def test_a_failed_call_starts_nothing_and_can_be_tried_again(self):
        self.talk(OSError("down"), dict(requests=[LAS_VEGAS]))
        with self.assertRaises(OSError):
            self.turn(self.desk, "las vegas")
        self.assertEqual(self.desk.dump()["tasks"], [])
        self.turn(self.desk, "las vegas")
        self.assertEqual(len(self.desk.questions()), 1)

    def test_the_model_learns_what_can_be_returned(self):
        buy = dict(kind="buy", items=["packing cubes"], limit="60")
        back = dict(kind="return_item", what="Corner Goods")
        self.talk(dict(requests=[buy]), dict(requests=[back]))
        self.turn(self.desk, "I need packing cubes, up to $60")
        self.turn(self.desk, "send them back")
        self.assertIn("packing cubes", self.given[1]["known"]["bought"][0])
        self.assertIn("Return this?", self.desk.questions()[0]["text"])


class Calls(unittest.TestCase):
    """The Claude client against a local server that answers like the real one."""

    def setUp(self):
        self.got, self.answers = [], []
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                test.got.append((self.headers, json.loads(raw)))
                code, body = test.answers.pop(0)
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for patch in (
            mock.patch.object(claude, "URL", f"http://127.0.0.1:{server.server_port}/"),
            mock.patch.object(claude.time, "sleep"),
            mock.patch.dict(os.environ, ANTHROPIC_API_KEY="k", no_proxy="127.0.0.1"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_busy_service_is_tried_again(self):
        reply = dict(type="tool_use", name="reply", input=dict(requests=[LAS_VEGAS]))
        self.answers = [(529, {}), (200, dict(content=[reply]))]
        said = [dict(who="customer", text="las vegas")]
        plan = Model(asker())
        self.assertEqual(plan.plan(said, TODAY, {})["requests"], [LAS_VEGAS])
        headers, body = self.got[1]
        self.assertEqual(headers["x-api-key"], "k")
        self.assertEqual(body["model"], claude.MODEL)

    def test_a_refused_key_is_explained_and_not_retried(self):
        self.answers = [(401, dict(error=dict(message="invalid x-api-key")))]
        with self.assertRaisesRegex(OSError, "401.*invalid x-api-key"):
            asker()("", {}, {})
        self.assertEqual(len(self.got), 1)


if __name__ == "__main__":
    unittest.main()
