"""A rule can have a name that outlives edits and words for the customer it refuses."""

import json
import unittest

import jsonschema
import yodel as y
from yodel import review
from yodel.builder import Approval, rule

ROOT = y.ROOT / "examples/purchase"
SOURCE = (ROOT / "module.yodel").read_text()
LIMIT = "require p.total <= $300\n"
ITEM = "require p.item == t.item\n"
SPEND = "approval Buyer when p.total > $100 {"
TEXT = "That is more than you said to spend."
ID = "purchase.BuyItem.PlaceOrder.withinLimit"
NAMED = SOURCE.replace(
    LIMIT, f'require withinLimit: p.total <= $300 because "{TEXT}"\n'
)


def compiled(source):
    return y.call("compile", **y.gather(ROOT, "purchase", source, "module.yodel"))


def policy(source):
    return y.Policy(compiled(source), y.closure(ROOT)[0])


def snapshot(total="350", approvals=()):
    base = json.loads((ROOT / "cases.json").read_text())["base"]
    base["candidates"][0]["total"] = total
    with y.load(ROOT) as p:
        return p.snapshot(
            **base,
            usage=p.usage(),
            facts=dict(Current=p.fact("Current", base["candidates"], at=base["now"])),
            approvals=approvals,
        )


def compare(old, new):
    exports = y.closure(ROOT)[0]
    sides = [review.Side(compiled(s), s, exports) for s in (old, new)]
    rows = review.compare(*sides)
    return [(r["effect"], r["rule"], r["old"], r["new"]) for r in rows]


class Names(unittest.TestCase):
    def test_feedback_checks_each_suggestion_and_omits_pending_approval(self):
        with policy(NAMED) as p:
            denied = p.authorize(snapshot())
            choices = [
                ("large", snapshot()),
                ("pending", snapshot("120")),
                ("small", snapshot("90")),
            ]
            self.assertEqual(
                p.feedback(denied, alternatives=choices),
                dict(verdict="DENY", messages=[TEXT], alternatives=["small"]),
            )
            with self.assertRaisesRegex(ValueError, "EXPECTED_ONE_CANDIDATE"):
                p.feedback(
                    denied, alternatives=[("empty", dict(snapshot(), candidates=[]))]
                )
            self.assertEqual(
                p.feedback(p.authorize(snapshot("90")), alternatives=choices),
                dict(verdict="ALLOW", messages=[], alternatives=[]),
            )
            unknown = dict(verdict="BLOCKED", reasons=[[ID, "UNKNOWN"]])
            self.assertEqual(
                p.feedback(unknown, alternatives=choices),
                dict(verdict="BLOCKED", messages=[], alternatives=[]),
            )

    def test_a_refusal_carries_its_name_and_words(self):
        with policy(NAMED) as p:
            decision = p.authorize(snapshot())
            self.assertEqual(
                p.reasons(decision),
                [
                    dict(
                        rule="purchase.BuyItem.PlaceOrder.withinLimit",
                        code="REQUIREMENT_FAILED",
                        because=TEXT,
                    )
                ],
            )

    def test_a_name_survives_a_rule_added_above_it(self):
        more = NAMED.replace(ITEM, "require p.quantity <= 5\n        " + ITEM)
        for source in (NAMED, more):
            with self.subTest(source=source), policy(source) as p:
                (reason,) = p.reasons(p.authorize(snapshot()))
                self.assertTrue(reason["rule"].endswith("PlaceOrder.withinLimit"))
        with policy(SOURCE) as p:
            (reason,) = p.reasons(p.authorize(snapshot()))
        self.assertEqual(reason["rule"], "purchase.BuyItem.allow.1.require.4")
        self.assertIsNone(reason["because"])

    def test_names_are_optional_and_leave_other_ids_alone(self):
        ids = {r[0] for r in goal(compiled(NAMED))["allow"][0]["require"]}
        self.assertEqual(
            ids,
            {
                "purchase.BuyItem.allow.1.require.1",
                "purchase.BuyItem.allow.1.require.2",
                "purchase.BuyItem.allow.1.require.3",
                "purchase.BuyItem.PlaceOrder.withinLimit",
            },
        )

    def test_words_never_change_the_program_but_a_name_does(self):
        words = SOURCE.replace(LIMIT, f'{LIMIT[:-1]} because "{TEXT}"\n')
        plain = compiled(SOURCE)["semanticDigest"]
        self.assertEqual(compiled(words)["semanticDigest"], plain)
        self.assertNotEqual(compiled(NAMED)["semanticDigest"], plain)
        reworded = NAMED.replace(TEXT, "Too much.")
        self.assertEqual(
            compiled(reworded)["semanticDigest"], compiled(NAMED)["semanticDigest"]
        )

    def test_because_follows_a_condition(self):
        said = ITEM[:-1] + ' when p.quantity == 1 because "Wrong thing."\n'
        with policy(SOURCE.replace(ITEM, said)) as p:
            self.assertEqual(
                p.bundle["messages"],
                {"purchase.BuyItem.allow.1.require.2": "Wrong thing."},
            )

    def test_an_approval_can_be_named(self):
        named = SOURCE.replace(
            SPEND, 'approval big: Buyer when p.total > $100 because "It costs a lot." {'
        )
        with policy(named) as p:
            result = p.evaluate(snapshot("120"))
            self.assertEqual(
                p.reasons(result["decision"]),
                [
                    dict(
                        rule="purchase.PlaceOrder.big",
                        code="APPROVAL_REQUIRED",
                        because="It costs a lot.",
                    )
                ],
            )
            yes = p.approval(result, "Buyer", at=snapshot()["instant"])
            decision = p.authorize(snapshot("120", [yes]))
            self.assertEqual(decision["verdict"], "ALLOW")
            self.assertEqual(decision["approvals"], ["purchase.PlaceOrder.big"])

    def test_two_rules_cannot_share_a_name(self):
        twice = NAMED.replace(ITEM, "require withinLimit: p.item == t.item\n")
        with self.assertRaisesRegex(y.CompileError, "DUPLICATE"):
            compiled(twice)

    def test_a_named_preference_still_only_ranks(self):
        """A field no rule may decide on can still be read by a `prefer`."""
        record = "\nrecord Offer { delivery uses [ranking, approval, model] }\n"
        named = SOURCE.replace("prefer p.delivery", "prefer soon: p.delivery")
        compiled(named + record)
        broken = SOURCE.replace("prefer p.delivery", "require soon: p.delivery")
        with self.assertRaisesRegex(y.CompileError, "FIELD_USE"):
            compiled(broken + record)

    def test_strict_asks_for_the_rest_once_one_rule_has_words(self):
        self.assertEqual(warned(SOURCE), set())
        found = warned(NAMED)
        self.assertIn(("UNEXPLAINED", "purchase.BuyItem.allow.1.require.2"), found)
        self.assertIn(("UNNAMED", "purchase.BuyItem.allow.1.require.2"), found)
        self.assertNotIn("PlaceOrder.withinLimit", str(found))

    def test_the_schema_describes_names_and_words(self):
        schema = y.decode((y.ROOT / "schemas/ir-2.0.json").read_bytes())
        named = NAMED.replace(SPEND, SPEND.replace("Buyer", "big: Buyer"))
        if hasattr(jsonschema, "Draft202012Validator"):
            jsonschema.Draft202012Validator(schema).validate(compiled(named))
        self.assertIn("messages", schema["$defs"]["Bundle"]["properties"])

    def test_the_builder_writes_names_and_words(self):
        text = rule("p.total <= $300", "withinLimit", TEXT)
        self.assertIn(f"require {text}\n", NAMED)
        built = Approval("Buyer", "30m", "p.total > $100", name="big", because="Much.")
        head = 'approval big: Buyer when p.total > $100 because "Much." {'
        self.assertIn(head, built.render())


class Changes(unittest.TestCase):
    def test_new_words_are_reviewed_as_wording(self):
        ((effect, id, old, new),) = compare(NAMED, NAMED.replace(TEXT, "Too much."))
        self.assertEqual((effect, id), ("wording", ID))
        self.assertIn(TEXT, old)
        self.assertIn("Too much.", new)
        changed = y.diff(compiled(NAMED), compiled(NAMED.replace(TEXT, "Too much.")))
        self.assertTrue(changed["reviewRequired"])

    def test_naming_a_rule_is_wording_too(self):
        (row,) = compare(SOURCE, NAMED)
        self.assertEqual(row[:2], ("wording", ID))

    def test_words_follow_a_rule_that_moves(self):
        words = SOURCE.replace(LIMIT, f'{LIMIT[:-1]} because "{TEXT}"\n')
        more = words.replace(ITEM, "require p.quantity <= 5\n        " + ITEM)
        self.assertEqual([r[0] for r in compare(words, more)], ["tighter"])

    def test_a_looser_named_rule_is_still_looser(self):
        rows = compare(NAMED, NAMED.replace("p.total <= $300", "p.total <= $400"))
        self.assertEqual([r[0] for r in rows], ["looser"])
        named = SOURCE.replace(SPEND, SPEND.replace("Buyer", "big: Buyer"))
        rows = compare(named, named.replace("p.total > $100", "p.total > $200"))
        self.assertEqual([r[:2] for r in rows], [("looser", "purchase.PlaceOrder.big")])


def goal(bundle):
    return next(d for d in bundle["semantic"]["decls"].values() if d["kind"] == "goal")


def warned(source):
    checks = compiled(source)["checks"]
    return {(c["code"], c["rule"]) for c in checks if c["result"] == "WARNING"}


if __name__ == "__main__":
    unittest.main()
