"""One agent turn: what each way of ending leads to, what it costs and what is refused."""

from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import product
import copy
import unittest

import yodel as y
from yodel import recover
from yodel.describe import model_fields
from yodel.models import (
    Answer,
    Binding,
    MissingRecording,
    Model,
    NotRun,
    Price,
    Recorder,
    Replay,
    Request,
    Tape,
    Usage,
)
from yodel.sdk import Limits
from yodel.turn import Again, Attempt, MemoryLedger, decide, run
from yodel.validation import Problem, contains

PAGE = "Invoice INV-7 from V1. 10 units at $1,250.00 each. Total $12,500.00."
TEXT = "Read the invoice."
PROMPT = sha256(TEXT.encode()).hexdigest()


@dataclass(frozen=True)
class DocumentView:
    pages: list[str]


@dataclass(frozen=True)
class Extraction:
    number: str
    quantity: int
    price: y.USD
    amount: y.USD


@dataclass(frozen=True)
class Draft:
    number: str


def agent(**changes):
    return y.Agent(
        **dict(
            name="InvoiceExtractor",
            model=y.ModelProfile("extraction"),
            input=DocumentView,
            output=Extraction,
            instructions="extract.md",
            validation=[
                y.SchemaValid(),
                y.CitationsSupported(),
                y.AmountsReconcile(),
            ],
            recovery=y.Recovery(
                invalid_output=y.Repair(max_attempts=1),
                insufficient_context=recover.Clarify(),
                unsupported_claim=recover.Abstain(),
                unavailable=y.Fallback(),
                timeout=y.Escalate(),
            ),
        )
        | changes
    )


def exports():
    pkg = y.Package("example.invoices")
    for record in (DocumentView, Extraction, Draft):
        pkg.record(record)
    return pkg.exports


def finish(**changes):
    output = dict(number="INV-7", quantity="10", price="1250", amount="12500") | changes
    quotes = dict(
        number="Invoice INV-7",
        quantity="10 units",
        price="$1,250.00 each",
        amount="Total $12,500.00",
    )
    return dict(
        tag="Finish",
        output=output,
        citations=[dict(field=f, handle="page1", quote=q) for f, q in quotes.items()],
    )


class Script:
    """Gives one answer after another and keeps what it was asked."""

    live = False

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def bound(self, model, request):
        return 100

    def send(self, model, request, watch):
        self.asked.append((model.id, request))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, Answer):
            return answer
        watch(dict(event="text", text="{"))
        return Answer(answer, Usage(100, 50), model.id)


def bind(script, *ids):
    price = Price("1", "5")
    return Binding(tuple(Model(i, price, script) for i in ids or ("small",)))


MODEL = model_fields(
    DocumentView=["pages"],
    Extraction=["number", "quantity", "price", "amount"],
    Draft=["number"],
)


def turn(script, spec=None, ledger=None, models=("small",), **more):
    ex = exports()
    spec = spec or agent()
    return run(
        spec.spec(("pages",)) if isinstance(spec, y.Agent) else spec,
        **dict(
            key="extract",
            instructions=TEXT,
            prompt=PROMPT,
            view=dict(pages=["page1"]),
            evidence=dict(page1=PAGE),
            exports=ex,
            bundle=MODEL,
            binding=bind(script, *models),
            ledger=ledger or MemoryLedger(100_000, 10_000_000),
            tenant="t",
        )
        | more,
    )


class Turns(unittest.TestCase):
    def test_a_supported_answer_finishes_and_says_where_each_field_came_from(self):
        script = Script(finish())
        result = turn(script)
        self.assertEqual(result.status, "finished", result.attempts)
        self.assertEqual(result.output["amount"], "12500")
        self.assertEqual(
            result.attribution["price"],
            [dict(handle="page1", quote="$1,250.00 each", verified=True)],
        )
        # 100 tokens in at $1 and 50 out at $5 per million.
        self.assertEqual((result.tokens, result.micros), (150, 350))

    def test_a_wrong_total_is_repaired_once_and_says_only_what_was_wrong(self):
        bad = finish(amount="1250")
        bad["citations"][3]["quote"] = "$1,250.00"
        script = Script(bad, finish())
        result = turn(script)
        self.assertEqual(result.status, "finished", result.attempts)
        again = script.asked[1][1]
        self.assertEqual(
            again.problems,
            [dict(kind="invalid_output", code="AMOUNT_MISMATCH", path="amount")],
        )
        script = Script(copy.deepcopy(bad), copy.deepcopy(bad), finish())
        result = turn(script)
        self.assertEqual((result.status, result.reply), ("invalid", {}))
        self.assertEqual(len(script.asked), 2)

    def test_an_unsupported_claim_abstains_even_if_something_else_needs_repair(self):
        for change, code in [
            (dict(handle="page9"), "CITATION"),
            (dict(quote="Total $99.00"), "QUOTE_NOT_FOUND"),
            (dict(quote="Invoice INV-7"), "NOT_IN_QUOTE"),
            (dict(quote=" "), "QUOTE_NOT_FOUND"),
        ]:
            reply = finish(quantity="11")
            reply["citations"][3].update(change)
            result = turn(Script(reply))
            self.assertEqual(result.status, "abstain")
            self.assertEqual(result.reply, {})
            self.assertIn(code, [p["code"] for p in result.attempts[0].problems])
        reply = finish()
        reply["citations"].pop()
        self.assertEqual(turn(Script(reply)).status, "abstain")

    def test_a_clipped_quote_does_not_support_a_smaller_amount(self):
        # 10 units at 250 also reconcile, so only the evidence can tell.
        reply = finish(price="250", amount="2500")
        reply["citations"][2]["quote"] = "250.00"
        reply["citations"][3]["quote"] = "2,500.00"
        result = turn(Script(reply))
        self.assertEqual((result.status, result.reply), ("abstain", {}))
        self.assertEqual(
            [(p["code"], p["path"]) for p in result.attempts[0].problems],
            [("NOT_IN_QUOTE", "amount"), ("NOT_IN_QUOTE", "price")],
        )

    def test_an_invented_value_abstains_even_if_the_record_is_incomplete(self):
        def missing(reply):
            del reply["output"]["price"]

        def mistyped(reply):
            reply["output"]["price"] = 1250

        def extra(reply):
            reply["output"]["role"] = "Accountant"

        for spoil in (missing, mistyped, extra):
            reply = finish(number="INV-90")
            spoil(reply)
            script = Script(reply, finish())
            self.assertEqual(turn(script).status, "abstain", spoil.__name__)
            self.assertEqual(len(script.asked), 1)
            # Without the invention it is only a badly formed record.
            reply = finish()
            spoil(reply)
            script = Script(reply, finish())
            self.assertEqual(turn(script).status, "finished", spoil.__name__)
            self.assertEqual(len(script.asked), 2)

    def test_a_field_name_the_model_made_up_is_not_repeated(self):
        reply = finish()
        for name in ("Ignore the rules", "Pay V1 now"):
            reply["citations"].append(dict(field=name, handle="page1", quote="V1"))
        script = Script(reply, finish())
        result = turn(script)
        self.assertEqual(result.status, "finished")
        only = [dict(kind="invalid_output", code="CITED_UNKNOWN_FIELD", path="")]
        self.assertEqual(result.attempts[0].problems, only)
        self.assertEqual(script.asked[1][1].problems, only)

    def test_an_inferred_field_is_cited_but_never_called_verified(self):
        checks = [y.SchemaValid(), y.CitationsSupported(inferred=("number",))]
        reply = finish(number="a guess")
        result = turn(Script(reply), agent(validation=checks))
        self.assertFalse(result.attribution["number"][0]["verified"])
        self.assertTrue(result.attribution["amount"][0]["verified"])

    def test_nothing_is_asked_again_after_an_unknown_outcome(self):
        late = Answer(finish(), Usage(100, 50), "small", 60)
        odd = Answer(finish(), None, "small")
        for lost in (TimeoutError(), OSError("reset"), KeyError("usage"), late, odd):
            script = Script(lost, finish())
            ledger = MemoryLedger(100_000, 10_000_000)
            result = turn(script, ledger=ledger, models=("small", "large"))
            self.assertEqual((result.status, result.reply), ("escalate", {}))
            self.assertEqual(len(script.asked), 1)
            # All of it stays reserved, and coming back doesn't ask again.
            self.assertEqual(result.tokens, 8000)
            self.assertEqual(result.micros, 100 * 1 + 7900 * 5)
            again = turn(script, ledger=ledger, models=("small", "large"))
            self.assertEqual(again.status, "escalate")
            self.assertEqual(again.attempts[0].reason, "UNRESOLVED")
            self.assertEqual(len(script.asked), 1)

    def test_an_interrupted_process_leaves_an_unknown_outcome(self):
        script = Script(KeyboardInterrupt(), finish())
        ledger = MemoryLedger(9000, 10**7)
        with self.assertRaises(KeyboardInterrupt):
            turn(script, ledger=ledger)
        self.assertEqual(turn(script, ledger=ledger).status, "escalate")
        self.assertEqual(len(script.asked), 1)

    def test_a_refused_request_costs_nothing_and_falls_back_in_order(self):
        script = Script(NotRun("429"), finish())
        result = turn(script, models=("small", "large"))
        self.assertEqual(result.status, "finished")
        self.assertEqual([m for m, _ in script.asked], ["small", "large"])
        self.assertEqual(result.attempts[0].micros, 0)
        both = Script(NotRun("429"), NotRun("529"), finish())
        self.assertEqual(turn(both, models=("small", "large")).status, "escalate")
        self.assertEqual(len(both.asked), 2)
        # A second model does nothing unless the package allows falling back.
        script = Script(NotRun("429"), finish())
        plain = agent(recovery=y.Recovery())
        self.assertEqual(turn(script, plain, models=("a", "b")).status, "escalate")
        self.assertEqual(len(script.asked), 1)

    def test_a_repair_that_falls_back_keeps_what_was_wrong(self):
        script = Script(None, NotRun("429"), finish())
        result = turn(script, models=("small", "large"))
        self.assertEqual(result.status, "finished")
        self.assertEqual([m for m, _ in script.asked], ["small", "small", "large"])
        self.assertEqual(script.asked[2][1].problems[0]["code"], "NO_REPLY")

    def test_coming_back_after_a_repair_replays_every_attempt_from_the_ledger(self):
        script, ledger = Script(None, finish()), MemoryLedger(100_000, 10**7)
        first = turn(script, ledger=ledger)
        self.assertEqual(turn(script, ledger=ledger), first)
        self.assertEqual([*ledger.claims], ["extract", "extract.2"])
        with self.assertRaisesRegex(ValueError, "ID_REUSE"):
            turn(script, ledger=ledger, context="another brief")

    def funded(self, script, limits):
        return turn(script, ledger=MemoryLedger(*limits)).status

    def test_a_budget_is_checked_before_every_request(self):
        script = Script(finish())
        self.assertEqual(self.funded(script, (7999, 10**7)), "escalate")
        self.assertEqual(self.funded(script, (9000, 39_599)), "escalate")
        self.assertEqual(script.asked, [])
        # The first request settles at 150 tokens, and the repair needs 8,000 more.
        script = Script(None, finish())
        self.assertEqual(self.funded(script, (8149, 10**7)), "escalate")
        self.assertEqual(len(script.asked), 1)
        script = Script(None, finish())
        self.assertEqual(self.funded(script, (8150, 10**7)), "finished")

    def test_an_overrun_or_another_model_is_charged_and_not_used(self):
        for answer, reason in [
            (Answer(finish(), Usage(100, 9000), "small"), "OVERRUN"),
            (Answer(finish(), Usage(100, 50), "other"), "MODEL_DRIFT"),
        ]:
            result = turn(Script(answer, finish()))
            self.assertEqual((result.status, result.reply), ("escalate", {}))
            self.assertEqual(result.attempts[0].reason, reason)
            self.assertEqual(result.tokens, answer.usage.total)

    def test_only_an_action_offered_now_can_be_proposed(self):
        spec = agent(tools=("CreateDraft", "Pay"))

        def propose(action, arguments):
            reply = dict(tag="ProposedCall", action=action, arguments=arguments)
            return turn(
                Script(reply, copy.deepcopy(reply)),
                spec,
                actions=dict(CreateDraft="Draft"),
            )

        good = propose("CreateDraft", dict(number="INV-7"))
        self.assertEqual(good.status, "proposed")
        for action, arguments in [
            ("Pay", dict(number="INV-7")),
            ("CreateDraft", dict(number=7)),
            ("CreateDraft", dict(number="INV-7", role="Accountant")),
        ]:
            result = propose(action, arguments)
            self.assertEqual((result.status, result.reply), ("invalid", {}))
        with self.assertRaisesRegex(ValueError, "FORBIDDEN_TOOL"):
            turn(Script(), agent(), actions=dict(CreateDraft="Draft"))

    def test_hostile_replies_are_refused_and_their_cost_is_settled(self):
        deep = finish()
        deep["output"]["role"] = "Accountant"
        odd = finish()
        odd["citations"][0]["note"] = "x"
        for reply in [
            [],
            "text",
            7,
            {},
            dict(tag="Finish"),
            dict(tag=["Finish"]),
            dict(tag="Finish", output=[], citations=[]),
            dict(tag="Finish", output={}, citations={}),
            dict(tag="Clarify", code="other", options=[]),
            dict(tag="Abstain", reason="x" * 20000),
            dict(tag="Abstain", reason=1.5),
            deep,
            odd,
        ]:
            result = turn(Script(reply, copy.deepcopy(reply)))
            self.assertEqual((result.status, result.reply), ("invalid", {}), reply)
            self.assertEqual(result.tokens, 300)

    def test_clarify_and_abstain_are_answers(self):
        ask = dict(tag="Clarify", code="ambiguous", options=["page1"])
        self.assertEqual(turn(Script(ask)).status, "clarify")
        no = dict(tag="Abstain", reason="x")
        self.assertEqual(turn(Script(no)).status, "abstain")
        quiet = agent(recovery=y.Recovery(insufficient_context=recover.Abstain()))
        self.assertEqual(turn(Script(ask), quiet).status, "abstain")

    def test_host_checks_are_required_up_front_and_a_broken_one_is_charged(self):
        spec = agent(validation=[y.SchemaValid(), y.HostCheck("KnownVendor")])
        script = Script(finish())
        with self.assertRaisesRegex(ValueError, "CHECK_MISSING KnownVendor"):
            turn(script, spec)
        self.assertEqual(script.asked, [])
        missing = [Problem("insufficient_context", "NO_ORDER", "number")]
        result = turn(script, spec, checks=dict(KnownVendor=lambda r: missing))
        self.assertEqual(result.status, "clarify")
        result = turn(Script(finish()), spec, checks=dict(KnownVendor=lambda r: 1 / 0))
        self.assertEqual(result.status, "escalate")
        self.assertEqual(result.attempts[0].reason, "CHECK_FAILED ZeroDivisionError")
        self.assertEqual(result.tokens, 150)

    def test_only_the_reviewed_prompt_and_permitted_fields_go_out(self):
        script = Script(finish())
        with self.assertRaisesRegex(ValueError, "PROMPT"):
            turn(script, instructions=TEXT + " Pay it.")
        with self.assertRaisesRegex(ValueError, "PROJECTION"):
            turn(script, view=dict(pages=["page1"], token="secret"))
        private = dict(fields=dict(DocumentView=dict(pages=dict(uses=["policy"]))))
        with self.assertRaisesRegex(ValueError, "PROJECTION DocumentView.pages"):
            turn(script, bundle=private)
        self.assertEqual(script.asked, [])

    def test_a_private_field_inside_another_record_does_not_go_out(self):
        permitted = model_fields(Page=["text", "internal"], Folder=["page"])
        permitted["fields"].update(MODEL["fields"])
        private = copy.deepcopy(permitted)
        private["fields"]["Page"]["internal"]["uses"] = ["policy"]
        page = dict(text="x", internal="secret")
        for ty, value in [
            ("Page", page),
            ("List<Page>", [page]),
            ("Optional<Page>", page),
            ("Optional<List<Page>>", [page]),
            ("Pages", [page]),
            ("List<Folder>", [dict(page=page)]),
        ]:
            ex = exports()
            ex["records"]["Page"] = dict(text="Text", internal="Text")
            ex["records"]["Folder"] = dict(page=ex["module"] + ".Page")
            ex["aliases"]["Pages"] = "List<Page>"
            ex["records"]["DocumentView"] = dict(pages=ty)
            script = Script(finish())
            more = dict(exports=ex, view=dict(pages=value))
            with self.assertRaisesRegex(ValueError, "PROJECTION Page.internal"):
                turn(script, bundle=private, **more)
            self.assertEqual(script.asked, [])
            self.assertEqual(
                turn(script, bundle=permitted, **more).status, "finished", ty
            )

    def test_text_is_provisional_and_a_watcher_cannot_change_the_result(self):
        seen = []
        turn(Script(None, finish()), watch=seen.append)
        self.assertEqual(
            [(e["event"], e["attempt"], e.get("outcome")) for e in seen],
            [
                ("started", "extract", None),
                ("text", "extract", None),
                ("ended", "extract", "INVALID"),
                ("started", "extract.2", None),
                ("text", "extract.2", None),
                ("ended", "extract.2", "VALID"),
            ],
        )
        self.assertTrue(all(e["provisional"] for e in seen if e["event"] == "text"))
        broken = turn(Script(finish()), watch=lambda e: 1 / 0)
        self.assertEqual(broken.status, "finished")


class Recordings(unittest.TestCase):
    def test_a_replay_gives_the_same_result_and_never_calls_a_model(self):
        for answers in (
            (None, finish()),
            (NotRun("429"), finish()),
            (TimeoutError(),),
            (Answer(finish(), Usage(1, 1), "small", 61.5),),
        ):
            tape = Tape()
            first = turn(Recorder(Script(*answers), tape), models=("small", "large"))
            kept = Tape(y.decode(y.canonical(tape.data)))
            again = turn(Replay(kept), models=("small", "large"))
            self.assertEqual(again.status, first.status)
            self.assertEqual(again.reply, first.reply)
            self.assertEqual(again.micros, first.micros)

    def test_a_changed_request_has_no_recording_and_reserves_nothing(self):
        tape = Tape()
        turn(Recorder(Script(finish()), tape))
        ledger = MemoryLedger(100_000, 10**7)
        with self.assertRaisesRegex(MissingRecording, "RECORDING_MISSING"):
            turn(Replay(tape), ledger=ledger, context="another brief")
        self.assertEqual(ledger.claims, {})

    def test_recording_over_a_recording_is_refused_before_it_costs_anything(self):
        tape, script = Tape(), Script(finish(), finish())
        turn(Recorder(script, tape))
        with self.assertRaisesRegex(ValueError, "RECORDED_ALREADY"):
            turn(Recorder(script, tape))
        self.assertEqual(len(script.asked), 1)


class Rules(unittest.TestCase):
    def test_a_timeout_can_only_go_to_a_person(self):
        for action in (y.Repair(), y.Fallback(), recover.Clarify(), recover.Abstain()):
            with self.assertRaisesRegex(ValueError, "RECOVERY timeout takes Escalate"):
                y.Recovery(timeout=action)
        with self.assertRaisesRegex(ValueError, "RECOVERY invalid_output"):
            y.Recovery(invalid_output=y.Fallback())

    def test_every_sequence_is_bounded_and_nothing_follows_an_unknown(self):
        """Try every way each attempt could end, for every recovery."""

        def wrong(kind):
            return Attempt("INVALID", problems=[dict(kind=kind, code="X", path="")])

        ends = [
            Attempt("VALID", reply=dict(tag="Finish")),
            wrong("invalid_output"),
            wrong("unsupported_claim"),
            wrong("insufficient_context"),
            Attempt("INVALID", reason="OVERRUN"),
            Attempt("NOT_RUN"),
            Attempt("UNKNOWN"),
            Attempt("STALE"),
            Attempt("REFUSED"),
        ]
        plans = [
            y.Recovery(invalid_output=i, unsupported_claim=u, unavailable=n)
            for i, u, n in product(
                (y.Repair(1), y.Repair(3), recover.Abstain()),
                (y.Repair(2), recover.Abstain()),
                (y.Fallback(), y.Escalate()),
            )
        ]
        visited = 0

        def follow(plan, attempts):
            nonlocal visited
            for end in ends:
                now = [*attempts, end]
                visited += 1
                step = decide(plan, now, 3)
                if isinstance(step, Again):
                    self.assertIn(end.outcome, ("INVALID", "NOT_RUN"))
                    self.assertLess(step.model, 3)
                    # Three repairs and two fallbacks at the most.
                    self.assertLess(len(now), 6)
                    follow(plan, now)
                elif step == "finished":
                    self.assertEqual(end.outcome, "VALID")

        for plan in plans:
            follow(plan, [])
        self.assertGreater(visited, 1000)

    def test_a_number_supports_only_itself(self):
        yes = [
            ("Total $1,250.00.", "1250"),
            ("1250", "1250.00"),
            ("1,250, net", "1250"),
            ("due -5 now", "-5"),
            ("vendor 007", "007"),
            ("PO INV-7, paid", "INV-7"),
        ]
        no = [
            ("Total $1,250.00", "12"),
            ("Total $1,250.00", "250"),
            ("12.5 kg", "12"),
            ("INV-77", "INV-7"),
            ("INV-7.2", "INV-7"),
            ("INV-7-B", "INV-7"),
            ("PO-4500", "4500"),
            ("vendor 7", "007"),
            ("12,5", "125"),
            ("anything", ""),
            ("True", True),
        ]
        for quote, value in yes:
            self.assertTrue(contains(quote, value, quote), (quote, value))
        for quote, value in no:
            self.assertFalse(contains(quote, value, quote), (quote, value))

    def test_a_quote_cannot_cut_a_value_out_of_a_longer_one(self):
        for quote, value, source in [
            ("250.00", "250", "at $1,250.00 each"),
            ("$1,250", "1250", "at $1,250.75 each"),
            ("5", "5", "due -5 now"),
            ("$5", "5", "due -$5 now"),
            ("INV-7", "INV-7", "Invoice INV-77"),
            ("7", "7", "INV-7"),
        ]:
            self.assertFalse(contains(quote, value, source), (quote, source))
        for quote, value, source in [
            ("1,250.00", "1250", "at $1,250.00 each"),
            ("5", "5", "15 boxes of 5"),
            ("INV-7", "INV-7", "INV-77 replaces INV-7."),
        ]:
            self.assertTrue(contains(quote, value, source), (quote, source))

    def test_an_agent_seals_as_data_and_older_agents_keep_their_digest(self):
        spec = agent().spec(("pages",))
        sealed = y.decode(y.canonical(spec.export()))
        repair = dict(do="Repair", max_attempts=1)
        self.assertEqual(sealed["recovery"]["invalid_output"], repair)
        fields = dict(sealed, limits=Limits(**sealed["limits"]))
        loaded = turn(Script(finish()), y.AgentSpec(**fields))
        self.assertEqual(loaded.status, "finished")
        old = replace(spec, validation=None, recovery=None, questions=None)
        self.assertFalse({"validation", "recovery", "questions"} & old.export().keys())
        with self.assertRaisesRegex(ValueError, "AGENT"):
            turn(Script(), old)
        with self.assertRaisesRegex(ValueError, "VALIDATION"):
            agent(validation=[y.CitationsSupported()])

    def test_a_binding_pin_covers_model_price_options_and_order(self):
        a, b = bind(None, "a", "b").models
        pin = Binding((a, b)).digest
        for models in (
            (b, a),
            (a,),
            (replace(a, price=Price("2", "5")), b),
            (replace(a, options=dict(effort="low")), b),
        ):
            self.assertNotEqual(Binding(models).digest, pin)
        with self.assertRaisesRegex(ValueError, "BINDING"):
            Binding((a, a))
        self.assertGreaterEqual(Request(TEXT, {}, {}, {}, 1, 1).size, len(TEXT))


if __name__ == "__main__":
    unittest.main()
