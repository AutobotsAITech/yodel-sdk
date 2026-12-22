"""Named expressions, decision tables, approval binding and field descriptions."""

import copy
import json
import re
import subprocess
import unittest

import jsonschema
import yodel as y
from yodel import describe
from yodel.builder import (
    Approval,
    Constant,
    Contract,
    Decision,
    Field,
    Function,
    Record,
)
from yodel.sdk import pin
from yodel.snapshot import trusted_decide, trusted_parameters

SHOP = y.inputs("shopping")
RULES = SHOP["source"][
    SHOP["source"].index("require p.newItem") : SHOP["source"].index("prefer p.brand")
]
BIND = "bind all\n"
TENANT = "tenant"
STATE = dict(
    status="Pending",
    lookedUp=False,
    needed="2",
    price="10.05",
    votes=[],
    deadline="2027-01-01T00:00:00.000Z",
    note=None,
)
NEXT = """
decision NextAction for s: ReservationState {
    when s.status == New => Reserve
    when s.status == Pending and not s.lookedUp => Lookup
    when s.status == Pending => Wait
    when s.status == Reserved and quorum(s) => Commit
    when s.status == Reserved and impossible(s) => Release
    otherwise => Wait
}
function quorum(s: ReservationState) { count(v in s.votes, v.yes) >= s.needed }
function impossible(s: ReservationState) { count(v in s.votes, not v.yes) > size(s.votes) - s.needed }
"""


def package(source=None, change=None, extra=""):
    data = copy.deepcopy(SHOP)
    ex = data["exports"]
    ex["enums"].update(
        Status=["New", "Pending", "Reserved"],
        Command=["Reserve", "Lookup", "Wait", "Commit", "Release"],
    )
    ex["records"].update(
        Vote=dict(yes="Bool", weight="Int64", cost="USD"),
        ReservationState=dict(
            status="Status",
            lookedUp="Bool",
            needed="Int64",
            price="USD",
            votes="List<Vote>",
            deadline="Instant",
            note="Optional<Text>",
        ),
    )
    if change:
        change(ex)
    data["source"] = (source or data["source"]) + extra
    data["lock"] = pin(ex)
    return data


def compiled(source=None, change=None, extra=""):
    data = package(source, change, extra)
    return y.call("compile", **data), data["exports"]


def shop(*edits, extra="", change=None):
    source = SHOP["source"]
    for old, new in edits:
        assert old in source, old
        source = source.replace(old, new)
    return compiled(source, change, extra)


def offered(name):
    """A shopping snapshot from before anything was bought."""
    snap = y.Fixture(name).run()["snapshots"][0]
    return dict(snap, usage=dict.fromkeys(snap["usage"], "0"))


def seen(snap, *rows, **change):
    """The snapshot, with these rows as what the catalog says now."""
    return dict(
        snap,
        facts=dict(Current=dict(snap["facts"]["Current"], rows=list(rows), **change)),
    )


def evaluate(built, snap):
    return y.call("evaluate", **trusted_parameters(*built, snap))


def approval(result, snap, role="shopping.core.Principal", **change):
    return dict(
        dict(
            role=role,
            issued=snap["cutoff"],
            fingerprint=result["fingerprint"],
            declined=False,
            revoked=False,
            used=False,
        ),
        **change,
    )


def predicate(body, state=STATE):
    """Evaluate one condition over a state through a two-row decision."""
    built = compiled(
        extra=f"\ndecision D for s: ReservationState {{ when {body} => Yes otherwise => No }}"
    )
    return choose(built, "D", state)


def choose(built, name, state, instant="2026-12-01T00:00:00.000Z"):
    return trusted_decide(*built, name, state, instant=instant, tenant=TENANT)


def codes(built, result="WARNING"):
    return {
        (c["code"], c["rule"].removeprefix("shopping."))
        for c in built[0]["checks"]
        if c["result"] == result
    }


class Case(unittest.TestCase):
    def refuses(self, code, *args, **kwargs):
        with self.assertRaisesRegex(ValueError, code):
            shop(*args, **kwargs)

    def valid(self, built):
        schema = y.decode(y.read(y.ROOT / "schemas", "ir-2.0.json"))
        jsonschema.Draft202012Validator(schema).validate(built[0])


class Expressions(Case):
    def test_named_conditions_compile_to_the_same_program_as_repeated_ones(self):
        plain = shop()
        named = shop(
            (
                RULES,
                "let one = p.quantity require p.newItem require p.approved require p.inStock "
                "require p.noiseCanceling require single(one) require affordable(p) ",
            ),
            extra="""
const Limit = $300
function single(n: Int64) { n == 1 }
function affordable(p: DeliveredPrice) { p.total <= Limit }
""",
        )
        self.assertEqual(named[0]["semanticDigest"], plain[0]["semanticDigest"])
        self.assertIn("shopping.affordable", named[0]["sourceMap"])

    def test_builder_descriptors_render_the_same_language(self):
        source = "\n".join(
            d.render()
            for d in [
                Constant("Limit", "$300"),
                Function("cheap", ("p: DeliveredPrice",), "p.total <= Limit"),
                Function(
                    "goods", ("p: DeliveredPrice",), "a", "USD", (("a", "p.price"),)
                ),
                Contract("Terms", 3, "p: DeliveredPrice", ("p.total", "p.quantity")),
                Decision(
                    "Next",
                    "s: ReservationState",
                    (("s.status == New", "Reserve"), ("s.lookedUp", "Wait")),
                    otherwise="Lookup",
                    returns="Command",
                    waits=("Wait", "s.deadline", "Release"),
                ),
                Record(
                    "Vote",
                    dict(
                        yes=Field('Said "yes"'),
                        weight=Field(type="Int64"),
                    ),
                ),
            ]
        )
        self.valid(built := compiled(extra="\n" + source))
        self.assertEqual(built[0]["fields"]["Vote"]["yes"]["description"], 'Said "yes"')
        self.assertIn(
            "bind material { p.a p.b }",
            Approval("R", "1m", material=("p.a", "p.b")).render(),
        )
        self.assertIn("{ bind all expires", Approval("R", "1m").render())
        self.assertIn("bind contract T", Approval("R", "1m", contract="T").render())
        with self.assertRaisesRegex(ValueError, "BINDING"):
            Approval("R", "1m", material=("p.a",), contract="T").render()

    def test_invalid_names_and_types_have_specific_diagnostics(self):
        rule = "require p.newItem\n"
        for code, clause, extra in [
            ("LET_UNUSED spare", "let spare = p.total", ""),
            ("SHADOW", "let p = p.total require p", ""),
            ("SHADOW", "let t = p.total require t > $1", ""),
            ("FUNCTION_CYCLE", "require a(p)", "function a(p: DeliveredPrice) { b(p) } function b(p: DeliveredPrice) { a(p) }"),
            ("FUNCTION_CYCLE", "", "function a(p: DeliveredPrice) { a(p) }"),
            ("NAME_UNKNOWN", "", "function a(p: DeliveredPrice) { t.subject == p.intent }"),
            ("NAME_UNKNOWN", "", "function a(p: DeliveredPrice) { history.clear }"),
            ("TYPE", "require a(p.total)", "function a(p: DeliveredPrice) { p.newItem }"),
            ("ARITY", "require a(p, p)", "function a(p: DeliveredPrice) { p.newItem }"),
            ("TYPE", "", "function a(p: DeliveredPrice) { p.total }"),
            ("CONST", "", "const A = $1 + $2"),
            ("ARITHMETIC USD . Int64", "require p.total + 1 > $2", ""),
            ("ARITHMETIC USD . USD", "require p.total * p.tax > $2", ""),
            ("MATCH_MISSING true", "require match p.newItem { false => p.approved }", ""),
            ("MATCH_UNREACHABLE", "require match p.newItem { false => true, true => true, otherwise => true }", ""),
            ("MATCH_MISSING otherwise", "require match p.quantity { 1 => true }", ""),
            ("PATTERN", "require match p.quantity { p.quantity => true, otherwise => true }", ""),
            ("LIST", "require any(x in p.total, true)", ""),
            ("FIELD nope", "require Current(p.intent).nope == p.id", ""),
            ("RESERVED", "let _item0 = p.total require _item0 > $1", ""),
        ]:  # fmt: skip
            with self.subTest(code=code, clause=clause or extra):
                self.refuses(code, (rule, clause + "\n" + rule), extra="\n" + extra)

    def test_expansion_is_bounded(self):
        chain = "let a0 = p.quantity "
        chain += " ".join(f"let a{i} = a{i - 1} + a{i - 1}" for i in range(1, 30))
        self.refuses(
            "EXPANSION_LIMIT",
            ("require p.newItem\n", chain + " require a29 > 1 require p.newItem\n"),
        )
        nested = "function f0(n: Int64) { n > 0 } "
        nested += " ".join(
            f"function f{i}(n: Int64) {{ f{i - 1}(n + n) and f{i - 1}(n) }}"
            for i in range(1, 25)
        )
        self.refuses("EXPANSION_LIMIT|NESTING", extra="\n" + nested)

    def test_inlined_names_never_capture_the_callers(self):
        # Both bodies use x. The argument is the caller's x.
        body = "any(x in s.votes, heavier(s, x.weight))"
        extra = "\nfunction heavier(s: ReservationState, w: Int64) { any(x in s.votes, x.weight > w) }"
        built = compiled(
            extra=f"\ndecision D for s: ReservationState {{ when {body} => Yes otherwise => No }}{extra}"
        )
        vote = dict(yes=True, cost="1")
        for weights, outcome in [(("1", "2"), "Yes"), (("2", "2"), "No")]:
            votes = [dict(vote, weight=w) for w in weights]
            result = choose(built, "D", dict(STATE, votes=votes))
            self.assertEqual(result["outcome"], outcome)

    def test_operations_are_exact_and_keep_unknowns(self):
        votes = [
            dict(yes=True, weight="2", cost="0.1"),
            dict(yes=False, weight="3", cost="0.2"),
        ]
        state = dict(STATE, votes=votes)
        for body in [
            "sum(v in s.votes, v.cost) == $0.3",
            "sum(v in s.votes, v.weight) == 5",
            "count(v in s.votes, v.yes) == 1 and size(s.votes) == 2",
            "any(v in s.votes, v.yes) and not all(v in s.votes, v.yes)",
            "all(v in s.votes, any(w in s.votes, w.weight >= v.weight))",
            "s.price * 3 == $30.15 and s.price -5 * $1 == $5.05",
            "round(s.price * 0.5, 2) == $5.02 and round(s.price * 1.5, 2) == $15.08",
            "min(s.price, $3) == $3 and max(s.price, $3) == s.price",
            "abs($1 - $4) == $3 and s.needed - 5 == -3",
            's.deadline - 1h == instant "2026-12-31T23:00:00Z"',
            's.deadline - instant "2026-12-31T00:00:00Z" == 1d',
            "match s.status { New or Reserved => false, Pending => s.needed == 2 }",
            "match s.needed { 1 => $1, 2 => $2, otherwise => $3 } == $2",
        ]:
            with self.subTest(body=body):
                self.assertEqual(predicate(body, state)["outcome"], "Yes")
        big = dict(STATE, needed=str(2**63 - 1))
        for body, value, finding in [
            ("s.needed + 1 > 0", big, "ERROR"),
            ("s.needed * s.needed > 0", big, "ERROR"),
            ('value(s.note) == "x"', STATE, "UNKNOWN"),
            ("any(v in s.votes, v.yes)", dict(STATE, votes=votes * 129), "ERROR"),
        ]:
            with self.subTest(body=body):
                result = predicate(body, value)
                self.assertEqual(
                    (result["outcome"], result["finding"]), (None, finding)
                )
        self.assertEqual(predicate("all(v in s.votes, v.yes)")["outcome"], "Yes")

    def test_fact_fields_read_the_current_row(self):
        built = shop(
            (
                "require p.newItem\n",
                "let current = Current(p.intent) require p.id == current.id "
                "require p.version == current.version require p.newItem\n",
            )
        )
        self.valid(built)
        snap = offered("BUY01")
        self.assertEqual(evaluate(built, snap)["decision"]["verdict"], "ALLOW")
        chosen = evaluate(built, snap)["selected"]
        snap = seen(dict(snap, candidates=[chosen]), chosen)
        for change, verdict in [
            (dict(version="9"), "DENY"),
            (dict(id="other"), "DENY"),
        ]:
            moved = seen(snap, dict(chosen, **change))
            self.assertEqual(evaluate(built, moved)["decision"]["verdict"], verdict)
        for changed in (seen(snap), dict(snap, trusted=False), dict(snap, facts={})):
            verdict = evaluate(built, changed)["decision"]["verdict"]
            self.assertEqual(verdict, "NEEDS_EVIDENCE")
        twice = [chosen, dict(chosen, version="9")]
        verdict = evaluate(built, seen(snap, *twice))["decision"]["verdict"]
        self.assertEqual(verdict, "BLOCKED")


class Decisions(Case):
    def test_first_match_wins_and_risky_tables_are_reported(self):
        built = compiled(extra=NEXT)
        self.valid(built)
        yes, no = (dict(yes=v, weight="1", cost="1") for v in (True, False))
        for change, outcome in [
            (dict(status="New"), "Reserve"),
            (dict(), "Lookup"),
            (dict(lookedUp=True), "Wait"),
            (dict(status="Reserved", votes=[yes, yes]), "Commit"),
            (dict(status="Reserved", votes=[no, no, yes]), "Release"),
            (dict(status="Reserved", votes=[yes, no, yes, yes]), "Commit"),
            (dict(status="Reserved", votes=[yes, no, no, yes, yes]), "Commit"),
        ]:
            with self.subTest(change=change):
                result = choose(built, "NextAction", dict(STATE, **change))
                self.assertEqual(result["outcome"], outcome)
        warnings = codes(built)
        self.assertIn(("AMBIGUOUS_PRIORITY", "NextAction.when.5"), warnings)
        self.assertIn(("UNBOUNDED_WAIT", "NextAction"), warnings)
        self.assertIn(("OVERLAP", "NextAction.when.3"), codes(built, "PROVEN"))

    def test_dead_missing_and_overlapping_rows_are_rejected(self):
        for code, rows in [
            ("DECISION_UNREACHABLE shopping.D.when.2", "when s.status == Pending => A when s.status == Pending and s.lookedUp => B otherwise => C"),
            ("DECISION_UNREACHABLE shopping.D.when.1", "when s.needed > 3 and s.needed < 4 => A otherwise => C"),
            ("DECISION_UNREACHABLE shopping.D.when.1", "when s.needed < size(s.votes) and s.needed > size(s.votes) => A otherwise => C"),
            ("DECISION_UNREACHABLE otherwise", "when s.lookedUp => A when not s.lookedUp => B otherwise => C"),
            ("DECISION_MISSING_CASE when s.status is Reserved", "when s.status in [New, Pending] => A"),
            ("DECISION_MISSING_CASE when s.price is 5", "when s.price < $5 => A when s.price > $5 => B"),
            ("DECISION_IMPURE", "when s.lookedUp and verified(s) => A otherwise => B"),
            ("NAME_UNKNOWN", "when history.clear => A otherwise => B"),
            ("SYNTAX|DECISION_UNREACHABLE", "when s.lookedUp => A otherwise => B when s.lookedUp => C"),
        ]:  # fmt: skip
            with self.subTest(rows=rows):
                extra = f"\ndecision D for s: ReservationState {{ {rows} }}"
                self.refuses(code, extra=extra)
        self.refuses(
            "DECISION_OVERLAP .*when.1 and .*when.2 when",
            extra="\ndecision D for s: ReservationState exclusive { when s.lookedUp => A when s.status == New => B otherwise => C }",
        )

    def test_exhaustive_tables_need_no_fallback(self):
        for rows in [
            "when s.status == New => A when s.status == Pending => B when s.status == Reserved => C",
            "when s.price < $5 => A when s.price >= $5 => B",
            "when s.needed <= 3 => A when s.needed >= 4 => B",
            "when match s.status { New => s.lookedUp, otherwise => true } => A when s.status == New and not s.lookedUp => B",
        ]:
            with self.subTest(rows=rows):
                compiled(
                    extra=f"\ndecision D for s: ReservationState exclusive {{ {rows} }}"
                )

    def test_declared_outcomes_reveal_a_command_that_is_never_chosen(self):
        rows = (
            "when s.status == New => Reserve when s.lookedUp => Commit otherwise => {}"
        )
        head = "\ndecision D for s: ReservationState returns Command {{ {} }}"
        built = compiled(extra=head.format(rows.format("Lookup")))
        detail = [
            c["detail"] for c in built[0]["checks"] if c["code"] == "OUTCOME_UNUSED"
        ]
        self.assertEqual(detail, ["Never returns Wait, Release."])
        self.refuses("OUTCOME Halt", extra=head.format(rows.format("Halt")))

    def test_a_bounded_wait_escalates_at_its_deadline(self):
        built = compiled(
            extra="""
decision D for s: ReservationState {
    waits Wait until s.deadline => Release
    when value(s.note) == "go" => Commit
    otherwise => Wait
}"""
        )
        self.assertEqual(codes(built), set())
        for note, instant, outcome, expired in [
            ("go", STATE["deadline"], "Commit", False),
            ("no", "2026-12-31T23:59:59.999Z", "Wait", False),
            ("no", STATE["deadline"], "Release", True),
            (None, "2026-12-31T23:59:59.999Z", "Wait", False),
            (None, STATE["deadline"], "Release", True),
        ]:
            result = choose(built, "D", dict(STATE, note=note), instant)
            self.assertEqual((result["outcome"], result["expired"]), (outcome, expired))
        # Without the clause the same table is reported.
        built = compiled(
            extra='\ndecision D for s: ReservationState { when value(s.note) == "go" => Commit otherwise => Wait }'
        )
        self.assertEqual({c for c, _ in codes(built)}, {"UNBOUNDED_WAIT", "UNRESOLVED_INPUT"})  # fmt: skip


MATERIAL = "bind material { p.item p.seller p.quote p.quantity p.total }\n"


class Binding(Case):
    def approve(self, built, change=None, **override):
        """Approve the $250.01 order, then evaluate after `change`."""
        snap = offered("BUY03")
        chosen = evaluate(built, snap)["selected"]
        snap = seen(dict(snap, candidates=[chosen]), chosen)
        first = evaluate(built, snap)
        self.assertEqual(first["decision"]["verdict"], "NEEDS_APPROVAL")
        snap["approvals"] = [approval(first, snap)]
        self.assertEqual(evaluate(built, snap)["decision"]["verdict"], "ALLOW")
        moved = dict(chosen, **(change or {}))
        snap = dict(seen(snap, moved), candidates=[moved], **override)
        return evaluate(built, snap)["decision"]["verdict"]

    def test_only_material_changes_need_another_approval(self):
        full = shop()
        material = shop((BIND, MATERIAL))
        self.valid(material)
        self.assertEqual(self.approve(material), "ALLOW")
        self.assertEqual(self.approve(full, dict(version="7")), "NEEDS_APPROVAL")
        self.assertEqual(self.approve(material, dict(version="7")), "ALLOW")
        other = offered("BUY03")["candidates"][0]["seller"]
        for change in [
            dict(seller=dict(other, id="someone else")),
            dict(price="260.01", tax="0", shipping="0", total="260.01"),
        ]:
            self.assertEqual(self.approve(material, change), "NEEDS_APPROVAL")

    def test_an_approval_never_replaces_current_rules_budgets_or_authority(self):
        built = shop((BIND, MATERIAL))
        for change, override, verdict in [
            (dict(inStock=False), {}, "DENY"),
            (dict(approved=False), {}, "DENY"),
            ({}, dict(unentitled=True), "DENY"),
            ({}, dict(prohibited=True), "DENY"),
            ({}, dict(exhausted=True), "BUDGET_EXHAUSTED"),
            ({}, dict(spendCap="100"), "DENY"),
            ({}, dict(spendCap="290"), "NEEDS_APPROVAL"),
            ({}, dict(principal="someone else"), "NEEDS_APPROVAL"),
            ({}, dict(epoch="2"), "NEEDS_APPROVAL"),
            ({}, dict(trusted=False), "NEEDS_EVIDENCE"),
        ]:
            with self.subTest(change=change, override=override):
                self.assertEqual(self.approve(built, change, **override), verdict)

    def test_bind_all_covers_fields_no_rule_mentions(self):
        self.assertEqual(self.approve(shop(), dict(version="7")), "NEEDS_APPROVAL")

    def test_dropped_forms_are_rejected_rather_than_reinterpreted(self):
        for code, *edits in [
            ("BINDING", (BIND, "bind p.total\n")),
            ("BINDING", (BIND, "bind p.id bind p.total\n")),
            ("APPROVAL_USES", ("uses 1", "uses 2")),
            ("SYNTAX", ("suppress 2h", "scope tenant identity canonical conflicts overlap suppress 2h onUnknown retain")),
            ("SYNTAX", ("invariant history.clear", "require history.clear")),
        ]:  # fmt: skip
            with self.subTest(edits=edits):
                self.refuses(code, *edits)
        self.refuses(
            "DECLARATION", extra="\npredicate a(p: DeliveredPrice) { p.newItem }"
        )

    def test_the_host_reads_suppression_windows_from_the_policies(self):
        from host.sandbox import suppression

        self.assertEqual(
            suppression(),
            dict(dinner=14400, shopping=7200, returns=1209600, journal=172800),
        )

    def test_approvals_on_one_action_share_their_terms(self):
        second = "approval Principal when p.total > $290 {{ {} expires 30m uses 1 }} acquire Once(p.intent)"
        claim = "acquire Once(p.intent)"
        built = shop(
            (BIND, MATERIAL), (claim, second.format("bind material { p.version }"))
        )
        self.assertEqual(self.approve(built), "ALLOW")
        self.assertEqual(self.approve(built, dict(brand="other")), "ALLOW")
        # A term listed by either approval is covered by both.
        self.assertEqual(self.approve(built, dict(version="7")), "NEEDS_APPROVAL")
        self.refuses(
            "APPROVAL_MATERIAL omits p.quantity in",
            (BIND, MATERIAL.replace("p.quantity ", "")),
            (claim, second.format("bind material { p.version }")),
        )
        # One approval that binds everything covers everything for the action.
        built = shop(
            (BIND, "bind material { p.total }\n"), (claim, second.format("bind all"))
        )
        self.assertEqual(self.approve(built, dict(brand="other")), "NEEDS_APPROVAL")

    def test_material_terms_must_cover_the_effect(self):
        for omitted, source in [
            ("quote", "sent to the provider"),
            ("quantity", "sent to the provider"),
            ("total", "confirmed by the receipt"),
        ]:
            with self.subTest(omitted=omitted, why=source):
                self.refuses(
                    f"APPROVAL_MATERIAL omits p.{omitted}",
                    (BIND, MATERIAL.replace(f"p.{omitted} ", "")),
                )
        fields = SHOP["exports"]["records"]["DeliveredPrice"]
        rows = " ".join(
            f"{k}: {t}" + (" uses [effect, policy]" if k == "brand" else "")
            for k, t in fields.items()
        ).replace("brand: Text uses [effect, policy]", "brand: Text uses [effect, ranking]")  # fmt: skip
        self.refuses(
            "omits p.brand",
            (BIND, MATERIAL),
            extra=f"\nrecord DeliveredPrice {{ {rows} }}",
        )
        self.refuses("APPROVAL_TERM", (BIND, "bind material { subject.id }\n"))

    def test_contracts_are_versioned_and_survive_unrelated_edits(self):
        terms = "\ncontract Terms version {} for o: DeliveredPrice {{ o.item o.seller o.quote o.quantity o.total }}"
        edit = (BIND, "bind contract Terms\n")
        snap = offered("BUY03")

        def fingerprint(built):
            self.valid(built)
            return evaluate(built, snap)["fingerprint"]

        base = fingerprint(shop(edit, extra=terms.format(1)))
        self.assertEqual(self.approve(shop(edit, extra=terms.format(1)), dict(version="7")), "ALLOW")  # fmt: skip
        self.assertNotEqual(fingerprint(shop(edit, extra=terms.format(2))), base)
        stricter = ("p.total <= $300", "p.total <= $299")
        self.assertEqual(fingerprint(shop(edit, stricter, extra=terms.format(1))), base)
        longer = ("expires 30m", "expires 60m")
        self.assertNotEqual(fingerprint(shop(edit, longer, extra=terms.format(1))), base)  # fmt: skip
        # Inline terms stay tied to the whole program.
        inline = (BIND, MATERIAL)
        self.assertNotEqual(
            fingerprint(shop(inline)), fingerprint(shop(inline, stricter))
        )
        self.refuses("NAME_UNKNOWN contract", edit)
        self.refuses(
            "omits p.total", edit, extra=terms.format(1).replace(" o.total", "")
        )


VOTE = """
record Vote {{
    yes: Bool description "Agreed to the booking" example true
    weight: Int64
        description "Seats this | vote speaks for" unit "seats" example 2 counterexample 0
    cost: USD description "Internal margin" {}
}}
"""


class Fields(Case):
    def offer(self, **notes):
        fields = SHOP["exports"]["records"]["DeliveredPrice"]
        rows = " ".join(f"{k}: {t} {notes.get(k, '')}" for k, t in fields.items())
        return f"\nrecord DeliveredPrice {{ {rows} }}"

    def test_descriptions_stay_outside_the_program_but_show_in_a_diff(self):
        built = compiled(extra=VOTE.format(""))
        self.valid(built)
        self.assertEqual(built[0]["semanticDigest"], compiled()[0]["semanticDigest"])
        diff = y.diff(compiled()[0], built[0])
        self.assertTrue(diff["reviewRequired"])
        self.assertTrue(all(c.startswith("/fields") for c in diff["changes"]))

    def test_descriptions_feed_docs_completions_cases_and_model_context(self):
        built = compiled(extra=VOTE.format("uses [policy]") + NEXT)
        docs = describe.documentation(built[0])
        self.assertIn(r"Seats this \| vote speaks for. Unit: seats", docs)
        found = describe.completions(*built, "Vote.w")
        self.assertEqual([c["label"] for c in found], ["Vote.weight"])
        model = describe.model_context(*built, "Vote")
        self.assertEqual(set(model["properties"]), {"yes", "weight"})
        self.assertIn("Not 0", model["properties"]["weight"]["description"])
        nested = describe.model_context(*built, "ReservationState")
        self.assertNotIn("cost", json.dumps(nested))
        shown = compiled(extra=VOTE.format("uses [model]"))
        self.assertIn("cost", describe.model_context(*shown, "Vote")["properties"])
        cases = describe.cases(*built)
        limits = {c["value"] for c in cases if c["field"] == "total" and c["reason"] == "boundary"}  # fmt: skip
        self.assertEqual(limits, {"249.99", "250", "250.01", "299.99", "300", "300.01"})
        self.assertIn(("0", "counterexample"), [(c["value"], c["reason"]) for c in cases])  # fmt: skip

    def test_records_may_describe_some_fields_without_their_types(self):
        built = compiled(
            extra='\nrecord Vote { weight unit "seats" yes description "Agreed" }'
        )
        self.valid(built)
        self.assertEqual(
            built[0]["fields"]["Vote"],
            dict(
                weight=dict(type="Int64", unit="seats"),
                yes=dict(type="Bool", description="Agreed"),
            ),
        )
        self.assertIn("cost", describe.model_context(*built, "Vote")["properties"])

    def test_completions_list_every_standard_function(self):
        found = describe.completions(*compiled())
        names = {c["label"] for c in found if c["kind"] == "standard"}
        self.assertLessEqual({"verified", "complete", "fresh", "round", "sum"}, names)

    def test_records_must_match_the_exported_type(self):
        for code, extra in [
            ("RECORD_MISMATCH maybe", 'record Vote { maybe description "x" }'),
            ("EMPTY", "record Vote { yes }"),
            ("FIELD_ATTRIBUTE yes trust", "record Vote { yes trust provider }"),
            ("EMPTY", "record Vote { yes sensitivity restricted }"),
            ("RECORD_MISMATCH yes", "record Vote { yes: Text weight: Int64 cost: USD }"),
            ("TYPE_UNKNOWN", "record Ballot { yes: Bool }"),
            ("TYPE", "record Vote { yes: Bool weight: Int64 example $3 cost: USD }"),
            ("EXAMPLE weight", "record Vote { yes: Bool weight: Int64 example 3 counterexample 3 cost: USD }"),
            ("FIELD_ATTRIBUTE yes trust", "record Vote { yes: Bool trust maybe weight: Int64 cost: USD }"),
            ("NAME_UNKNOWN issuers", "record Vote { yes: Bool source Nobody weight: Int64 cost: USD }"),
            ("DUPLICATE", 'record Vote { yes: Bool unit "a" unit "b" weight: Int64 cost: USD }'),
        ]:  # fmt: skip
            with self.subTest(extra=extra):
                self.refuses(code, extra="\n" + extra)

    def test_attribute_words_can_still_name_fields(self):
        def change(ex):
            ex["records"]["Vote"].update(unit="Text", description="Text", uses="Int64")

        built = compiled(
            change=change,
            extra='\nrecord Vote { yes: Bool weight: Int64 cost: USD unit: Text unit "label" description: Text uses: Int64 }',
        )
        self.assertEqual(built[0]["fields"]["Vote"]["unit"]["unit"], "label")

    def test_rules_must_respect_trust_uses_freshness_and_disclosure(self):
        for code, notes in [
            ("FIELD_TRUST DeliveredPrice.approved", dict(approved="trust model")),
            ("FIELD_USE DeliveredPrice.total policy", dict(total="uses [approval]")),
            ("FIELD_USE DeliveredPrice.total approval", dict(total="uses [policy]")),
            ("FIELD_USE DeliveredPrice.brand ranking", dict(brand="uses [approval]")),
            ("FIELD_FRESHNESS DeliveredPrice.inStock", dict(inStock="freshness 5m")),
            ("FIELD_DISCLOSURE DeliveredPrice.quantity", dict(quantity="uses [policy, approval]")),
        ]:  # fmt: skip
            with self.subTest(notes=notes):
                self.refuses(code, extra=self.offer(**notes))
        shop(
            extra=self.offer(
                brand="trust model uses [ranking, approval]",
                total="uses [policy, approval]",
                inStock="freshness 60m source Catalog",
                quantity="uses [policy, approval, disclosure]",
            )
        )


class Guide(Case):
    def test_every_declaration_in_the_guide_compiles_and_can_be_used(self):
        guide = (y.ROOT / "LANGUAGE.md").read_text()
        blocks = re.findall(r"```yodel\n(.*?)```", guide, re.S)
        self.assertEqual(len(blocks), 4)
        uses = "require eligible(p) require withinBudget(p) "
        built = shop(
            (RULES, uses + RULES),
            (BIND, "bind contract CheckoutTerms\n"),
            extra="\n" + "\n".join(blocks),
        )
        self.valid(built)
        self.assertEqual(codes(built), set())
        snap = offered("BUY01")
        self.assertEqual(evaluate(built, snap)["decision"]["verdict"], "ALLOW")


class Shorter(Case):
    """Forms that leave out what the compiler already knows."""

    LONG = """    effect { commit disclose external irreversible write }
    execution { profile SingleAttempt maxAttempts 1 retries 0 onUnknown reconcile }
    requires AtomicGuard requires AuthoritativeProof requires IntentCoverage requires OperationLookup
"""

    def same(self, *edits, extra="", than=()):
        self.assertEqual(
            shop(*edits, extra=extra)[0]["semanticDigest"],
            shop(*than)[0]["semanticDigest"],
        )

    def test_the_manifest_supplies_what_an_action_leaves_out(self):
        self.same(("    authority Submit\n", self.LONG + "    authority Submit\n"))
        action = shop()[0]["semantic"]["decls"]["shopping.Checkout"]
        self.assertEqual(action["execution"]["onUnknown"], "reconcile")
        self.assertIn("irreversible", action["effect"])
        self.assertEqual(len(action["requires"]), 4)
        # Writing a clause out still has to agree with the manifest.
        for old, new in [
            ("commit disclose external", "disclose external"),
            ("requires AtomicGuard ", ""),
            ("maxAttempts 1", "maxAttempts 2"),
        ]:
            self.refuses(
                "CAPABILITY|COUNT|PROFILE",
                (
                    "    authority Submit\n",
                    self.LONG.replace(old, new) + "    authority Submit\n",
                ),
            )

    def test_two_manifests_need_a_binding(self):
        def second(ex):
            ex["connectors"]["Other"] = copy.deepcopy(ex["connectors"]["Contract"])

        self.refuses("BINDING_REQUIRED", change=second)
        bound = (
            "\nconnector Shop { manifest Contract }"
            "\nbinding Checkout { connector Shop implementation Synthetic }\n"
        )
        shop(extra=bound, change=second)

    def test_a_requirement_can_apply_only_sometimes(self):
        for clause in ("require", "invariant"):
            old = (
                "require p.inStock\n"
                if clause == "require"
                else "invariant history.clear"
            )
            what = "p.inStock" if clause == "require" else "history.clear"
            when = "p.quantity == 1" if clause == "require" else "history.complete"
            end = "\n" if clause == "require" else ""
            self.same(
                (old, f"{clause} {what} when {when}{end}"),
                than=[(old, f"{clause} not ({when}) or {what}{end}")],
            )
        self.same(
            ("e.complete and e.unique", "e.unique when e.complete or e.accepted"),
            than=[
                (
                    "e.complete and e.unique",
                    "not (e.complete or e.accepted) or e.unique",
                )
            ],
        )

    def test_match_takes_a_comparison_without_parentheses(self):
        rule = "require p.total <= match {} {{ true => $300, false => $100 }}\n"
        self.same(
            ("require p.total <= $300\n", rule.format("p.quantity >= 1 and p.newItem")),
            than=[
                (
                    "require p.total <= $300\n",
                    rule.format("(p.quantity >= 1 and p.newItem)"),
                )
            ],
        )

    def test_clauses_of_an_action_can_come_in_any_order(self):
        fresh = "    require fresh(Current(p.intent), 60m)\n"
        self.same(("    authority Submit\n" + fresh, fresh + "    authority Submit\n"))

    def test_the_compiler_warns_about_rules_that_say_something_odd(self):
        fresh = "    require fresh(Current(p.intent), 60m)\n"
        for rule, code, edits, extra in [
            (
                "BuyHeadphones.allow.3.require.8",
                "NEVER_ALLOWED",
                [("require p.total <= $300", "require p.total <= $300 require p.total > $300")],
                "",
            ),
            (
                "Checkout.approval.1",
                "APPROVAL_NEVER_ASKED",
                [("p.total > $250", "p.total > $300")],
                "",
            ),
            ("Checkout", "NOT_FRESH", [(fresh, "")], ""),
            ("Spare", "UNUSED", [], "\nconst Spare = $1\n"),
            ("Later", "UNUSED", [], "\nclaim Later(i: EntityRef<Intent>) { suppress 1h }\n"),
        ]:  # fmt: skip
            with self.subTest(code=code, rule=rule):
                self.assertIn((code, rule), codes(shop(*edits, extra=extra)))
        self.assertEqual(codes(shop()), set())
        self.assertEqual(codes(shop(("p.total > $250", "p.total > $299.99"))), set())

    def test_builders_can_leave_out_the_same_things(self):
        from yodel.builder import Action

        action = Action(
            name="Checkout",
            input="p: DeliveredPrice",
            observes="e: AcceptedOrder",
            authority="Submit",
            require=("fresh(Current(p.intent), 60m)",),
            approval=(Approval("Principal", "30m", when="p.total > $250"),),
            acquire="Once(p.intent)",
            confirm=("Proof(p, e)",),
        )
        source = SHOP["source"]
        start = source.index("action Checkout")
        built, _ = compiled(source[:start] + action.render())
        self.assertEqual(built["semanticDigest"], shop()[0]["semanticDigest"])


class CommandLine(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [y.ROOT / "yodel", *args], capture_output=True, text=True, check=True
        ).stdout

    def test_describe_and_strict_check(self):
        cases = json.loads(self.run_cli("describe", "shopping", "--format", "cases"))
        self.assertIn("300.01", [c["value"] for c in cases])
        found = json.loads(
            self.run_cli(
                "describe", "shopping", "--format", "completions", "--prefix", "rou"
            )
        )
        self.assertEqual([c["label"] for c in found], ["round"])
        self.assertIn("shopping", json.loads(self.run_cli("check", "--strict")))


if __name__ == "__main__":
    unittest.main()
