"""A runner sends each request once, on current consent, and never says done early."""

import json
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yodel as y
from yodel.plan import Plan
from yodel.project import relock
from yodel.runner import Accepted, Application, Final, NotSeen, Refused, Runner
from yodel.runs import Conflict, MemoryStore, Record

REFUNDS = y.ROOT / "benchmarks/safety_mutations/runner_arm/policy"
TRIP = y.ROOT / "examples/concierge/trip"
START = datetime(2027, 1, 4, 10, tzinfo=timezone.utc)


class Crash(BaseException):
    """The process ended here."""


def ref(kind, id, catalog="shop"):
    return dict(id=id, type=kind, tenant="acme", catalog=catalog)


class Shop(Application):
    """An order system, a manager's inbox and a payment provider that keeps records."""

    def __init__(self):
        self.now = START
        self.refunded, self.amount, self.payment = "0", "90", "card"
        self.asked, self.sent, self.traced = [], [], 0
        self.reply = Accepted()
        self.pays, self.posted, self.arrives = True, True, START
        self.receipt = {}
        self.before = lambda what: None

    def look(self, fact, key):
        self.before("look")
        return [
            dict(
                line=key,
                owner=ref("Customer", "ana"),
                paid="400",
                refunded=self.refunded,
                payment="card",
                delivered="2027-01-02T10:00:00.000Z",
            )
        ]

    def propose(self, request, facts):
        amounts = self.amount if isinstance(self.amount, list) else [self.amount]
        return [
            dict(
                id=f"{request.key}-{a}",
                line=request["line"],
                amount=a,
                payment=self.payment,
            )
            for a in amounts
        ]

    def describe(self, proposal):
        return f"Refund ${proposal['amount']}?"

    def ask(self, question):
        self.before("ask")
        self.asked.append(question)

    def send(self, order):
        self.before("send")
        self.sent.append(order)
        self.before("sent")
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def trace(self, operation):
        self.before("trace")
        self.traced += 1
        found = [o for o in self.sent if o.operation == operation]
        if not found or not self.pays or self.now < self.arrives:
            return NotSeen()
        p = found[0].proposal
        kept = {k: p[k] for k in ("line", "amount", "payment")}
        return dict(operation=operation, posted=self.posted, reversed=False) | (
            kept | self.receipt
        )


class Breaking(MemoryStore):
    """Ends the process before or after the nth write."""

    def __init__(self, data=None, at=None, after=False):
        super().__init__(data)
        self.at, self.after, self.writes = at, after, 0

    def write(self, record):
        self.writes += 1
        if self.writes == self.at and not self.after:
            raise Crash
        kept = super().write(record)
        if self.writes == self.at:
            raise Crash
        return kept


class Desk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = y.load(REFUNDS)
        cls.addClassCleanup(cls.policy.close)

    def setUp(self):
        self.shop, self.store = Shop(), MemoryStore()
        self.runner = self.make()

    def make(self, store=None, **more):
        return Runner(
            self.policy,
            self.shop,
            store or self.store,
            clock=lambda: self.shop.now,
            **more,
        )

    def start(self, key="a", line="L1", runner=None):
        request = dict(line=ref("Line", line), customer=ref("Customer", "ana"))
        return (runner or self.runner).start(request, key, by="ana")

    def go(self, run, **later):
        self.shop.now += timedelta(**later)
        self.runner.work()
        return self.runner.read(run)

    def yes(self, run, **more):
        (q,) = self.runner.read(run).questions
        return self.runner.answer(
            q, **dict(yes=True, by="dana", at=self.shop.now) | more
        )


class Outcomes(Desk):
    def test_a_receipt_the_policy_accepts_is_the_only_way_to_done(self):
        self.shop.posted = False
        run = self.go(self.start())
        self.assertEqual((run.status, run.waits_for), ("WAITING", "receipt"))
        self.assertEqual(self.go(run, seconds=5).receipt["posted"], False)
        self.shop.posted = True
        self.assertEqual(self.go(run, seconds=1).status, "WAITING")
        run = self.go(run, seconds=5)
        self.assertEqual(run.status, "DONE")
        self.assertEqual(len(self.shop.sent), 1)
        self.assertEqual(self.runner.work(), [])

    def test_a_lost_reply_is_traced_and_then_handed_over(self):
        self.shop.reply, self.shop.pays = TimeoutError(), False
        with self.assertLogs("yodel.runner"):
            run = self.go(self.start())
        self.assertEqual(run.waits_for, "reply")
        for _ in range(9):
            run = self.go(run, days=1)
        self.assertEqual((run.status, self.shop.traced), ("HANDED_OVER", 5))
        self.assertEqual(len(self.shop.sent), 1)
        # Neither age nor the end of the claim's window lets another one through.
        self.shop.now += timedelta(days=5)
        other = self.go(self.start("b"))
        self.assertEqual(other.status, "STOPPED")
        self.assertEqual(other.reasons[0]["rule"], "refunds.RefundLine.require.1")

    def test_a_reply_of_any_other_kind_is_lost(self):
        for reply in (None, True, "accepted", dict(ok=True)):
            with self.subTest(reply=reply):
                self.setUp()
                self.shop.reply, self.shop.pays = reply, False
                self.assertEqual(self.go(self.start()).waits_for, "reply")

    def test_a_refusal_stops_the_run_and_frees_the_claim(self):
        self.shop.reply, self.shop.pays = Refused("Card closed"), False
        run = self.go(self.start())
        self.assertEqual(run.status, "STOPPED")
        self.assertEqual(run.reasons[0]["because"], "Card closed")
        self.shop.reply, self.shop.pays = Accepted(), True
        self.assertEqual(self.go(self.start("b")).status, "DONE")

    def test_a_refusal_is_not_believed_if_the_provider_has_a_receipt(self):
        self.shop.reply = Refused()
        with self.assertLogs("yodel.runner"):
            self.assertEqual(self.go(self.start()).status, "DONE")

    def test_a_final_receipt_that_proves_nothing_goes_to_a_person_at_once(self):
        trace = self.shop.trace
        self.shop.receipt = dict(amount="40")
        self.shop.trace = lambda operation: Final(trace(operation))
        run = self.go(self.start())
        self.assertEqual((run.status, self.shop.traced), ("HANDED_OVER", 1))
        self.assertTrue(run.reasons)

    def test_a_malformed_receipt_proves_nothing(self):
        self.shop.receipt = dict(posted="yes")
        with self.assertLogs("yodel.runner"):
            self.assertEqual(self.go(self.start()).status, "WAITING")

    def test_an_order_is_what_was_checked(self):
        def meddle(what):
            if what == "send":
                self.shop.amount = "400"

        self.shop.before = meddle
        self.go(self.start())
        self.assertEqual(self.shop.sent[0].proposal["amount"], "90")

    def test_a_malformed_proposal_does_not_discard_valid_alternatives(self):
        self.shop.amount = ["80", "invalid", "70", "invalid"]
        preview = self.runner.preview(
            dict(line=ref("Line", "L1"), customer=ref("Customer", "ana")), by="ana"
        )
        self.assertEqual([p["amount"] for p in preview.passing], ["70", "80"])
        self.assertEqual(preview.reasons[0]["code"], "TYPE USD")
        self.assertEqual(preview.reasons[0]["count"], 2)
        self.go(self.start())
        self.assertEqual(self.shop.sent[0].proposal["amount"], "70")

    def test_filtering_malformed_offers_does_not_ignore_conflicting_facts(self):
        self.shop.amount = ["80", "invalid", "70"]
        look = self.shop.look

        def conflicting(fact, key):
            (row,) = look(fact, key)
            return [row, dict(row, paid="450")]

        self.shop.look = conflicting
        run = self.go(self.start())
        self.assertEqual(run.status, "STOPPED")
        self.assertIn("CONFLICTED", {reason["code"] for reason in run.reasons})
        self.assertEqual(self.shop.sent, [])

    def test_the_best_proposal_the_policy_accepts_is_used(self):
        self.shop.amount = ["450", "80", "70"]
        self.go(self.start())
        self.assertEqual(self.shop.sent[0].proposal["amount"], "70")
        self.setUp()
        self.shop.amount = ["450", "80", "70"]
        # A choice has to be one of those that passed.
        self.shop.choose = lambda request, passing: dict(passing[0], amount="450")
        self.go(self.start())
        self.assertEqual(self.shop.sent[0].proposal["amount"], "70")


class People(Desk):
    def setUp(self):
        super().setUp()
        self.shop.amount = "300"

    def test_nothing_is_sent_before_a_yes_and_everything_is_checked_after_it(self):
        run = self.go(self.start())
        self.assertEqual((run.waits_for, self.shop.sent), ("answer", []))
        self.assertEqual(self.shop.asked[0].text, "Refund $300?")
        self.assertEqual(self.go(run, minutes=5).waits_for, "answer")
        self.assertEqual(len(self.shop.asked), 1)
        self.yes(run)
        self.shop.refunded = "400"
        run = self.go(run)
        self.assertEqual((run.status, self.shop.sent), ("STOPPED", []))

    def test_a_no_stops_it(self):
        run = self.go(self.start())
        self.yes(run, yes=False)
        run = self.go(run)
        self.assertEqual((run.status, self.shop.sent), ("STOPPED", []))
        self.assertEqual(run.reasons[0]["code"], "DECLINED")

    def test_a_yes_counts_from_when_it_was_given(self):
        run = self.go(self.start())
        given = self.shop.now + timedelta(minutes=1)
        self.shop.now += timedelta(hours=2)
        self.yes(run, at=given)
        run = self.go(run)
        self.assertEqual((run.waits_for, self.shop.sent), ("answer", []))
        self.yes(run)
        self.assertEqual(self.go(run).status, "DONE")

    def test_a_yes_can_be_taken_back_until_the_request_goes_out(self):
        run = self.go(self.start())
        (q,) = run.questions
        self.yes(run)
        self.runner.revoke(q, by="dana")
        run = self.go(run)
        self.assertEqual((run.waits_for, self.shop.sent), ("answer", []))
        (again,) = run.questions
        self.yes(run)
        self.assertEqual(self.go(run).status, "DONE")
        with self.assertRaisesRegex(ValueError, "TOO_LATE"):
            self.runner.revoke(again, by="dana")
        self.assertEqual([h["what"] for h in run.history], ["yes", "revoked"])

    def test_a_yes_taken_back_during_the_last_look_still_counts(self):
        run = self.go(self.start())
        (q,) = run.questions
        self.yes(run)

        def withdraw(what):
            self.shop.before = lambda what: None
            self.runner.revoke(q, by="dana")

        self.shop.before = withdraw
        self.assertEqual(self.go(run).waits_for, "answer")
        self.assertEqual(self.shop.sent, [])

    def test_an_answer_has_to_fit_an_open_question(self):
        run = self.go(self.start())
        (q,) = run.questions
        for more, code in [
            (dict(yes="no"), "ANSWER"),
            (dict(at=START - timedelta(minutes=1)), "ANSWER_TIME"),
            (dict(at=START + timedelta(minutes=1)), "ANSWER_TIME"),
        ]:
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, code):
                self.yes(run, **more)
        self.yes(run)
        with self.assertRaisesRegex(ValueError, "QUESTION_CLOSED"):
            self.runner.answer(q, yes=True, by="eve", at=START)

    def test_other_terms_are_another_question(self):
        run = self.go(self.start())
        (q,) = run.questions
        self.yes(run)
        self.shop.amount = "350"
        self.runner.reconsider(run, by="ana")
        run = self.go(run)
        self.assertEqual(run.proposal["amount"], "350")
        self.assertNotEqual(run.questions[0].id, q.id)
        self.assertEqual(self.shop.sent, [])

    def test_a_declined_proposal_is_not_offered_again(self):
        self.shop.amount = ["300", "310"]
        run = self.go(self.start())
        self.assertEqual(run.proposal["amount"], "300")
        self.runner.reconsider(run, by="ana", decline=True)
        run = self.go(run)
        self.assertEqual(run.proposal["amount"], "310")
        self.runner.reconsider(run, by="ana", decline=True)
        self.assertEqual(self.go(run).status, "STOPPED")

    def test_a_question_nobody_answers_expires(self):
        run = self.go(self.start())
        self.assertEqual(self.go(run, days=31).reasons[0]["code"], "EXPIRED")

    def test_a_person_settles_what_tracing_could_not(self):
        self.shop.amount, self.shop.receipt = "90", dict(amount="40")

        def handed(key):
            run = self.go(self.start(key, line=key))
            for _ in range(9):
                run = self.go(run, hours=3)
            self.assertEqual(run.status, "HANDED_OVER")
            return run

        run = handed("a")
        with self.assertRaisesRegex(ValueError, "RECEIPT_EXISTS"):
            self.runner.settle(run, Refused(), by="dana")
        with self.assertRaisesRegex(ValueError, "NOT_PROVEN"):
            self.runner.settle(run, run.receipt, by="dana")
        found = self.runner.settle(run, run.receipt, by="dana", because="Paid rest")
        self.assertEqual(found.status, "SETTLED")
        proof = run.receipt | dict(amount="90")
        run = handed("b")
        found = self.runner.settle(
            run, proof | dict(line=ref("Line", "b"), operation=run.operation), by="dana"
        )
        self.assertEqual(found.status, "DONE")
        run = handed("c")
        self.shop.pays = False
        found = self.runner.settle(run, Refused("Never arrived"), by="dana")
        self.assertEqual(found.status, "STOPPED")
        with self.assertRaisesRegex(ValueError, "NOT_HANDED_OVER"):
            self.runner.settle(run, Refused(), by="dana")

    def test_a_change_of_mind_during_the_last_look_counts(self):
        self.shop.amount, looks = "90", []

        def change(what):
            looks.append(what)
            if looks.count("look") == 2 and what == "look":
                self.shop.amount = "80"
                self.runner.reconsider(run, by="ana")

        self.shop.before = change
        run = self.start()
        self.assertEqual(self.go(run).status, "DONE")
        self.assertEqual([o.proposal["amount"] for o in self.shop.sent], ["80"])


class Requests(Desk):
    def test_the_same_key_is_the_same_run(self):
        run = self.go(self.start())
        self.assertEqual(self.start(), run)
        self.assertEqual(self.runner.find("a", "acme"), run)
        self.assertEqual(len(self.shop.sent), 1)
        with self.assertRaisesRegex(ValueError, "KEY_REUSED"):
            self.start(line="L2")

    def test_a_request_needs_a_subject_and_no_other_fields(self):
        good = dict(line=ref("Line", "L1"), customer=ref("Customer", "ana"))
        for bad in ({}, good | dict(admin=True), good | dict(line=None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.runner.start(bad, "x", by="ana")

    def test_a_claim_lasts_for_its_window(self):
        self.go(self.start())
        later = self.go(self.start("b"), hours=47)
        self.assertEqual(later.reasons[0]["code"], "CLAIM_HELD")
        self.assertEqual(self.go(self.start("c"), hours=2).status, "DONE")

    def test_a_finished_run_can_give_its_claim_back(self):
        run = self.start()
        with self.assertRaisesRegex(ValueError, "NOT_FINISHED"):
            self.runner.release(run, by="dana", because="?")
        self.go(run)
        self.runner.release(run, by="dana", because="The bank sent it back")
        self.assertEqual(self.go(self.start("b")).status, "DONE")

    def test_the_same_operation_goes_out_again_only_if_it_was_refused(self):
        propose = self.shop.propose
        self.shop.propose = lambda request, facts: [
            dict(p, id="same") for p in propose(request, facts)
        ]
        self.shop.reply, self.shop.pays = Refused(), False
        self.go(self.start())
        self.shop.reply, self.shop.pays = Accepted(), True
        self.assertEqual(self.go(self.start("b")).status, "DONE")
        # The provider would take this for the one before and pay nothing.
        self.shop.now += timedelta(days=5)
        self.assertEqual(self.go(self.start("c")).reasons[0]["code"], "ALREADY_DONE")

    def test_a_failing_application_is_tried_again_and_blocks_nobody(self):
        def broken(what):
            if what == "look":
                raise OSError("down")

        self.shop.before = broken
        run = self.start()
        with self.assertLogs("yodel.runner"):
            self.assertEqual("OSError", self.go(run).problem)
        self.shop.before = lambda what: None
        self.assertEqual(self.go(run, seconds=1).status, "WAITING")
        run = self.go(run, seconds=10)
        self.assertEqual((run.status, run.problem), ("DONE", None))

    def test_only_a_policy_it_can_carry_out(self):
        for folder, code in [
            (y.ROOT / "examples/purchase", "RUNNER_WORKFLOW"),
            (y.ROOT / "packages/returns", "RUNNER_WORKFLOW"),
        ]:
            with self.subTest(code=code), y.load(folder) as policy:
                with self.assertRaisesRegex(ValueError, code):
                    Runner(policy, self.shop)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "refunds"
            root.mkdir()
            for file in REFUNDS.iterdir():
                (root / file.name).write_bytes(file.read_bytes())
            module = root / "module.yodel"
            text = module.read_text().replace("writes: 1", "writes: 1 contacts: 2")
            module.write_text(text)
            with y.load(root) as policy:
                with self.assertRaisesRegex(ValueError, "RUNNER_METER.*contacts"):
                    Runner(policy, self.shop)

    def test_nobody_can_change_the_steps(self):
        with self.assertRaises(TypeError):
            type("Mine", (Runner,), dict(refresh=lambda self: None))


class Crashes(Desk):
    def play(self, at=None, after=False, stop=None):
        """Go from a request to its end, starting again after a crash."""
        self.setUp()
        self.shop.amount = "300"
        store, crashed = Breaking(at=at, after=after), []

        def end(what):
            if what == stop and not crashed:
                crashed.append(what)
                raise Crash

        self.shop.before = end
        runner = self.make(store)
        for _ in range(40):
            try:
                run = self.start(runner=runner)
                runner.work()
                run = runner.read(run)
                for q in run.questions:
                    runner.answer(q, yes=True, by="dana", at=self.shop.now)
                if run.status != "WAITING":
                    break
            except Crash:
                crashed.append(at)
                store = Breaking(json.loads(json.dumps(store.dump())))
                runner = self.make(store)
            self.shop.now += timedelta(minutes=1)
        return run, crashed, store.writes

    def test_the_end_of_the_process_at_any_write_sends_nothing_twice(self):
        run, _, writes = self.play()
        self.assertEqual(run.status, "DONE")
        self.assertGreater(writes, 8)
        for at in range(1, writes + 1):
            for after in (False, True):
                with self.subTest(at=at, after=after):
                    run, crashed, _ = self.play(at, after)
                    self.assertTrue(crashed)
                    self.assertLessEqual(len(self.shop.sent), 1)
                    # It either paid and knows, or never sent and says so.
                    ends = "DONE" if self.shop.sent else "HANDED_OVER"
                    self.assertEqual(run.status, ends)

    def test_the_end_of_the_process_around_any_call_sends_nothing_twice(self):
        for stop in ("look", "ask", "send", "sent", "trace"):
            with self.subTest(stop=stop):
                run, crashed, _ = self.play(stop=stop)
                self.assertEqual(crashed[0], stop)
                self.assertEqual(len(self.shop.sent), 0 if stop == "send" else 1)
                ends = "DONE" if self.shop.sent else "HANDED_OVER"
                self.assertEqual(run.status, ends)

    def test_a_crash_between_two_questions_does_not_delay_the_second(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "refunds"
            root.mkdir()
            for file in REFUNDS.iterdir():
                (root / file.name).write_bytes(file.read_bytes())
            module = root / "module.yodel"
            rule = "    approval Manager when p.amount > AskAbove "
            text = module.read_text()
            self.assertIn(rule, text)
            both = rule + "{ expires 30m }\n"
            both += rule.replace("Manager", "Finance")
            module.write_text(text.replace(rule, both))
            exports = root / "exports.json"
            names = json.loads(exports.read_text())
            names["roles"].append("Finance")
            exports.write_text(json.dumps(names))
            relock(root)
            with y.load(root) as policy:
                self.check_second_question(policy)

    def check_second_question(self, policy):
        def make(store):
            return Runner(policy, self.shop, store, clock=lambda: self.shop.now)

        def end(what):
            if what == "ask" and self.shop.asked:
                raise Crash

        self.shop.amount, self.shop.before = "300", end
        runner = make(self.store)
        run = self.start(runner=runner)
        with self.assertRaises(Crash):
            runner.work()
        self.assertEqual([q.role for q in self.shop.asked], ["Manager"])

        # The first role hasn't answered, and the deadline is a month away.
        self.shop.before = lambda what: None
        store = MemoryStore(json.loads(json.dumps(self.store.dump())))
        runner = make(store)
        self.shop.now += timedelta(minutes=1)
        runner.work()
        self.assertEqual([q.role for q in self.shop.asked], ["Manager", "Finance"])

        # With both delivered, there is nothing to do until somebody answers.
        kept = store.get(run.id)
        self.assertEqual(kept.due, kept.state["deadline"])
        self.assertEqual(runner.work(), [])
        for q in runner.read(run).questions:
            runner.answer(q, yes=True, by="dana", at=self.shop.now)
        runner.work()
        self.assertEqual(runner.read(run).status, "DONE")
        self.assertEqual((len(self.shop.asked), len(self.shop.sent)), (2, 1))


class Races(Desk):
    def crowd(self, jobs):
        """Run every job at once, as far apart as the threads happen to be."""
        gate, errors = threading.Barrier(len(jobs)), []

        def go(job):
            try:
                gate.wait()
                job()
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=go, args=(j,)) for j in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])

    def test_many_workers_on_one_run_send_once(self):
        for _ in range(5):
            self.setUp()
            run = self.start()
            self.crowd([self.make().work for _ in range(8)])
            self.assertEqual(self.go(run, minutes=1).status, "DONE")
            self.assertEqual(len(self.shop.sent), 1)

    def test_many_runs_for_one_claim_send_once(self):
        for _ in range(5):
            self.setUp()
            runs = [self.start(str(n)) for n in range(8)]
            self.crowd([self.make().work for _ in range(8)])
            for _ in range(9):
                self.go(runs[0], minutes=1)
            ends = [self.runner.read(r).status for r in runs]
            self.assertEqual(sorted(ends), ["DONE", *["STOPPED"] * 7])
            self.assertEqual(len(self.shop.sent), 1)

    def test_a_worker_that_lost_its_lease_does_not_send(self):
        run = self.start()
        slow = self.make(lease=0)
        slow.work()
        self.assertEqual(self.shop.sent, [])
        self.assertEqual(self.runner.read(run).waits_for, "reply")

    def test_a_reply_survives_somebody_else_touching_the_run(self):
        def touch(what):
            if what == "sent":
                kept = self.store.get(run.id)
                self.store.save(kept)

        self.shop.before = touch
        self.shop.reply, self.shop.pays = Refused("No"), False
        run = self.start()
        self.assertEqual(self.go(run).reasons[0]["because"], "No")

    def test_a_store_refuses_an_old_version(self):
        kept = self.store.get(self.start().id)
        self.store.save(kept)
        with self.assertRaises(Conflict):
            self.store.save(kept)


class Stores(unittest.TestCase):
    """What any store has to promise. Another one can run these with its own `make`."""

    NOW, LATER = "2027-01-04T10:00:00.000Z", "2027-01-06T10:00:00.000Z"

    def make(self):
        return MemoryStore()

    def setUp(self):
        self.store = self.make()

    def add(self, id, subject="s", **more):
        kept = self.store.add(Record(id, "m", subject, dict(n=1), due=self.NOW))
        self.assertTrue(self.store.lease(id, "w", 60))
        return replace(kept, **more)

    def commit(self, record, clear=True):
        return self.store.commit(replace(record, unresolved=True), "w", self.NOW, clear)

    def test_a_claim_is_taken_once_and_held_while_the_outcome_is_unknown(self):
        first = self.commit(self.add("a", claims=("k",), operation="1"))
        second = self.add("b", "t", claims=("j", "k"), operation="2")
        with self.assertRaises(Conflict):
            self.commit(second)
        self.assertTrue(self.store.taken(second, ["k"], "2099-01-01T00:00:00.000Z"))
        self.store.save(replace(first, unresolved=False, held=self.LATER), "w")
        self.assertTrue(self.store.taken(second, ["k"], self.NOW))
        self.assertFalse(self.store.taken(second, ["k"], self.LATER))

    def test_an_operation_is_committed_once(self):
        self.commit(self.add("a", operation="1"))
        with self.assertRaises(Conflict):
            self.commit(self.add("b", "t", operation="1"))

    def test_a_commit_fails_if_the_subject_is_no_longer_clear(self):
        waiting = self.add("b", operation="2")
        self.commit(self.add("a", operation="1"))
        self.assertFalse(self.store.clear(waiting))
        with self.assertRaises(Conflict):
            self.commit(waiting)

    def test_a_failed_commit_leaves_nothing_behind(self):
        self.commit(self.add("a", claims=("k",), operation="1"))
        with self.assertRaises(Conflict):
            self.commit(self.add("b", "t", claims=("j", "k"), operation="2"))
        self.commit(self.add("c", "u", claims=("j",), operation="2"))

    def test_one_worker_at_a_time(self):
        kept = self.add("a")
        self.assertFalse(self.store.lease("a", "x", 60))
        with self.assertRaises(Conflict):
            self.store.save(kept, "x")
        self.store.free("a", "x")
        self.assertFalse(self.store.lease("a", "x", 60))
        self.store.free("a", "w")
        self.assertTrue(self.store.lease("a", "x", 0))
        self.assertTrue(self.store.lease("a", "w", 60))

    def test_only_this_policys_due_runs_are_found_oldest_first(self):
        self.store.add(Record("b", "m", "s", {}, due=self.LATER))
        self.store.add(Record("a", "m", "s", {}, due=self.NOW))
        self.store.add(Record("c", "other", "s", {}, due=self.NOW))
        self.store.add(Record("d", "m", "s", {}))
        self.assertEqual(self.store.due("m", self.NOW), ["a"])
        self.assertEqual(self.store.due("m", self.LATER), ["a", "b"])

    def test_a_run_is_added_once_and_read_as_a_copy(self):
        self.store.add(Record("a", "m", "s", dict(n=1)))
        self.assertEqual(self.store.add(Record("a", "m", "s", {})).state, dict(n=1))
        self.store.get("a").state["n"] = 2
        self.assertEqual(self.store.get("a").state, dict(n=1))
        self.assertIsNone(self.store.get("z"))


class Trips(unittest.TestCase):
    """Several actions, and a plan whose one yes covers its steps."""

    def setUp(self):
        self.now = datetime(2027, 3, 1, 15, tzinfo=timezone.utc)
        self.policy = y.load(TRIP)
        self.addCleanup(self.policy.close)
        test = self
        self.sent = {}

        class Agency(Application):
            def look(self, fact, key):
                return test.rows(fact, key)

            def propose(self, request, facts):
                fact = dict(BookFlight="Fares", BookStay="Rooms")
                found = facts[fact.get(request.action, "Terms")]
                day = request.context.get("day")
                return [f for f in found if f.get("day") == day]

            def describe(self, proposal):
                return proposal["id"]

            def ask(self, question):
                test.asked = question

            def send(self, order):
                test.sent[order.operation] = order
                return Accepted()

            def trace(self, operation):
                p, trip = test.sent[operation].proposal, ref("Trip", "T", "c")
                if "refund" in p:
                    return dict(
                        operation=operation,
                        trip=trip,
                        booking=p["booking"],
                        net=p["refund"],
                        posted=True,
                    )
                return dict(
                    operation=operation,
                    trip=trip,
                    offer=p["id"],
                    charged=p["total"],
                    confirmed=True,
                )

        self.runner = Runner(self.policy, Agency(), clock=lambda: self.now)
        self.request = dict(
            trip=ref("Trip", "T", "c"),
            traveler=ref("Person", "ana", "c"),
            origin="NYC",
            destination="LIS",
            depart="2027-04-08",
            back="2027-04-12",
            travelers="1",
            limit="2000",
            undoLimit="100",
        )
        self.booked = None

    def rows(self, fact, key):
        if fact == "Wallet":
            return [dict(owner=key, remaining="2500")]
        if fact == "Profile":
            return [dict(person=key, expires="2031-01-01T00:00:00.000Z")]
        if fact == "Terms" and self.booked:
            return [
                dict(
                    id="terms",
                    trip=key,
                    booking=self.booked,
                    description="Flight",
                    paid="600",
                    fee="0",
                    refund="600",
                    until="2027-04-01T00:00:00.000Z",
                )
            ]
        if fact == "Rooms":
            return [
                dict(
                    id="room",
                    trip=key,
                    hotel="Rio",
                    city="LIS",
                    checkIn="2027-04-08",
                    checkOut="2027-04-12",
                    sleeps="2",
                    rating="4.6",
                    refundable=True,
                    base="500",
                    fees="0",
                    total="500",
                )
            ]
        if fact != "Fares":
            return []
        return [
            dict(
                id=day,
                trip=key,
                flight="TP 1",
                origin=a,
                destination=b,
                day=day,
                departs=day + "T10:00:00.000Z",
                arrives=day + "T18:00:00.000Z",
                stops="0",
                travelers="1",
                international=True,
                refundable=True,
                base="600",
                fees="0",
                total="600",
            )
            for day, a, b in [
                ("2027-04-08", "NYC", "LIS"),
                ("2027-04-12", "LIS", "NYC"),
            ]
        ]

    def test_delegated_approval_is_specific_to_the_action(self):
        self.booked = "booking"
        preview = self.runner.preview(self.request, by="ana", action="CancelFlight")
        snap = preview.snapshot(preview.passing[0])
        grant = dict(
            grantor="ana",
            grantee="desk",
            subject=snap["subject"],
            tenant=snap["tenant"],
            actions=["trip.CancelFlight", "trip.CancelStay"],
            expires="2027-04-01T00:00:00.000Z",
            revoked=False,
        )
        snap.update(actor="desk", delegation=[grant])
        found = self.policy.evaluate(snap)
        self.assertEqual(found["decision"]["verdict"], "NEEDS_APPROVAL")
        snap["approvals"] = [self.policy.approval(found, "Traveler", at=self.now)]
        self.assertEqual(self.policy.authorize(snap)["verdict"], "ALLOW")
        snap["action"] = "trip.CancelStay"
        self.assertEqual(self.policy.authorize(snap)["verdict"], "NEEDS_APPROVAL")

    def test_one_yes_covers_the_steps_and_taking_one_back(self):
        deadline = self.now + timedelta(days=2)
        steps = dict(
            out=("BookFlight", dict(day="2027-04-08")),
            back=("BookFlight", dict(day="2027-04-12")),
            stay=("BookStay", {}),
        )
        shown = {}
        for step, (action, context) in steps.items():
            found = self.runner.preview(
                self.request,
                by="ana",
                action=action,
                context=context,
                deadline=deadline,
            )
            shown[step] = found.snapshot(found.passing[0])
        plan = Plan(self.policy, "WholeTrip")
        plan.review(shown)
        with self.assertRaisesRegex(ValueError, "RUNNER_PLAN"):
            self.runner.start(self.request, "x", by="ana", action="BookStay", plan=plan)
        plan.agree(shown, at=self.now)
        plan.record("out", "STARTED")
        run = self.runner.start(
            self.request,
            "out",
            by="ana",
            action="BookFlight",
            context=steps["out"][1],
            deadline=deadline,
            plan=plan,
            step="out",
        )
        self.runner.work()
        run = self.runner.read(run)
        self.assertEqual(run.status, "DONE", run)
        plan.record("out", "DONE")
        plan.stop()
        plan.record("out", "UNDOING")
        self.booked = run.operation
        undo = self.runner.start(
            self.request,
            "out/undo",
            by="ana",
            action="CancelFlight",
            plan=plan,
            step="out",
            undo=True,
        )
        self.runner.work()
        self.assertEqual(self.runner.read(undo).status, "DONE")
        self.assertFalse(hasattr(self, "asked"))

    def test_an_action_has_to_be_named_if_there_are_several(self):
        with self.assertRaisesRegex(ValueError, "ACTION"):
            self.runner.start(self.request, "x", by="ana")


if __name__ == "__main__":
    unittest.main()


class IndependentReview(Desk):
    @classmethod
    def setUpClass(cls):
        from yodel.policy import sources

        found = sources(REFUNDS)
        found["source"] = found["source"].replace(
            "approval Manager when p.amount > AskAbove {",
            "approval large: Manager when p.amount > AskAbove { "
            "quorum 2 distinct people exclude principal, actor",
        )
        cls.policy = y.Policy(y.call("compile", **found), found["exports"])
        cls.addClassCleanup(cls.policy.close)

    def setUp(self):
        self.shop, self.store = Shop(), MemoryStore()
        self.shop.amount = "300"
        self.people = {"ana", "bob", "chris", "dana"}
        self.runner = self.make(eligible=self.eligible)

    def eligible(self, person, role, subject):
        return (
            person in self.people and role == "Manager" and subject["tenant"] == "acme"
        )

    def test_distinct_questions_survive_a_restart(self):
        run = self.go(self.start())
        first, second = run.questions
        for bad in ("ana", "nobody"):
            with self.assertRaisesRegex(ValueError, "APPROVAL"):
                self.runner.answer(first, yes=True, by=bad, at=START)
        self.runner.answer(first, yes=True, by="bob", at=START)
        self.assertEqual(self.go(run).waits_for, "answer")
        self.assertFalse(self.shop.sent)
        self.runner = self.make(eligible=self.eligible)
        with self.assertRaisesRegex(ValueError, "DUPLICATE"):
            self.runner.answer(second, yes=True, by="bob", at=START)
        self.runner.answer(second, yes=True, by="chris", at=START)
        self.assertEqual(self.go(run).status, "DONE")
        self.assertEqual(len(self.shop.sent), 1)
        self.assertTrue(all(a["used"] for a in self.store.get(run.id).state["answers"]))

    def test_no_partial_delivery_if_questions_would_break_the_budget(self):
        from yodel.policy import sources

        found = sources(REFUNDS)
        found["source"] = found["source"].replace(
            "approval Manager when p.amount > AskAbove {",
            "approval large: Manager when p.amount > AskAbove { quorum 5 distinct people",
        )
        with y.Policy(y.call("compile", **found), found["exports"]) as policy:
            self.policy = policy
            self.runner = self.make(eligible=self.eligible)
            self.assertEqual(self.go(self.start()).status, "STOPPED")
            self.assertEqual(self.shop.asked, [])
            self.assertEqual(self.shop.sent, [])

    def test_directory_unavailable_does_not_consume_a_question(self):
        run = self.go(self.start())
        self.runner = self.make(eligible=lambda *args: None)
        with self.assertRaisesRegex(ValueError, "APPROVAL_DIRECTORY"):
            self.runner.answer(run.questions[0], yes=True, by="bob", at=START)
        self.assertEqual(len(self.runner.read(run).questions), 2)

    def test_rotated_deployment_between_judgment_and_commit(self):
        generation = [self.policy.digest]
        self.runner = self.make(eligible=self.eligible, active=lambda: generation[0])
        run = self.go(self.start())
        for q, person in zip(run.questions, ["bob", "chris"]):
            self.runner.answer(q, yes=True, by=person, at=START)
        previous = self.store.repeated

        def rotate(record, operation):
            generation[0] = "next"
            return previous(record, operation)

        self.store.repeated = rotate
        with self.assertLogs(level="ERROR"):
            after = self.go(run)
        self.assertIn("RESTRICTION_CHANGED", after.problem)
        self.assertIsNone(after.operation)
        self.assertFalse(self.shop.sent)
        self.assertFalse(
            any(a.get("used") for a in self.store.get(run.id).state["answers"])
        )

    def test_membership_rechecked_at_admission(self):
        run = self.go(self.start())
        for q, person in zip(run.questions, ["bob", "chris"]):
            self.runner.answer(q, yes=True, by=person, at=START)
        self.people.remove("bob")
        current = self.go(run)
        self.assertFalse(self.shop.sent)
        (replacement,) = current.questions
        self.runner = self.make(eligible=self.eligible)
        with self.assertRaisesRegex(ValueError, "APPROVAL_DUPLICATE"):
            self.runner.answer(replacement, yes=True, by="chris", at=START)
        self.runner.answer(replacement, yes=True, by="dana", at=START)
        self.assertEqual(self.go(run).status, "DONE")
        answers = self.store.get(run.id).state["answers"]
        self.assertEqual({a["by"] for a in answers if a.get("used")}, {"chris", "dana"})

    def test_two_rules_for_the_same_role_get_separate_warnings(self):
        from yodel.policy import sources

        found = sources(REFUNDS)
        found["source"] = found["source"].replace(
            "approval Manager when p.amount > AskAbove { expires 30m }",
            """
            approval large: Manager when p.amount > AskAbove {
                mention value: "Verify amount." when p.amount > AskAbove
                quorum 1 distinct people expires 30m
            }
            approval method: Manager when p.amount > AskAbove {
                mention destination: "Verify card." when p.amount > AskAbove
                quorum 1 distinct people expires 30m
            }""",
        )
        with y.Policy(y.call("compile", **found), found["exports"]) as policy:
            self.policy = policy
            self.runner = self.make(eligible=self.eligible)
            run = self.go(self.start())
            prompts = {q.rule.rsplit(".", 1)[1]: q.text for q in run.questions}
            self.assertEqual(
                prompts,
                {
                    "large": "Refund $300? Verify amount.",
                    "method": "Refund $300? Verify card.",
                },
            )
