"""The compiler asks what each field is for and whether anybody agrees to a write."""

import json
import unittest

import jsonschema
import yodel as y
from yodel import describe, review
from yodel.builder import Action, Approval, Field, Record
from yodel.policy import sources

REFUND = y.ROOT / "benchmarks/safety_mutations/yodel_arm/policy"
PURCHASE = y.ROOT / "examples/purchase"
APPROVAL = """    approval Buyer when p.total > $100 {
        bind all
        expires 30m uses 1
    }
"""
NOBODY = '    approval none because "It is a small shop."\n'


def compiled(root, *edits, extra="", change=None):
    given = sources(root)
    for old, new in edits:
        if old not in given["source"]:
            raise ValueError("The policy changed: " + old)
        given["source"] = given["source"].replace(old, new)
    given["source"] += extra
    if change:
        change(given["exports"])
        module = given["exports"]["module"]
        given["lock"][module]["semanticDigest"] = y.digest(given["exports"])
    return y.call("compile", **given), given


def warned(root, *edits, **more):
    checks = compiled(root, *edits, **more)[0]["checks"]
    return {
        (c["code"], c["rule"].split(".", 1)[1]): c["detail"]
        for c in checks
        if c["result"] == "WARNING"
    }


class Fields(unittest.TestCase):
    def asks(self, found, rule, names, record):
        self.assertIn(f"No rule reads {names} of {record}.", found["UNREAD", rule])

    def test_a_forgotten_rule_leaves_a_field_that_nothing_reads(self):
        # What each rule was, where the question comes up and what it is about.
        for rule, where, names, record in [
            ("require line.owner == t.customer", "RefundLine", "customer", "Request"),
            ("require line.owner == t.customer", "Order", "owner", "LineRecord"),
            (
                "require p.amount <= line.paid - line.refunded",
                "Order",
                "paid, refunded",
                "LineRecord",
            ),
            (
                "require context.businessInstant <= line.delivered + 30d",
                "Order",
                "delivered",
                "LineRecord",
            ),
            ("require p.payment == line.payment", "IssueRefund", "payment", "Credit"),
            ("require r.amount == p.amount", "IssueRefund", "amount", "Receipt"),
        ]:
            with self.subTest(rule=rule, record=record):
                found = warned(REFUND, (rule + "\n", "\n"))
                self.asks(found, where, names, record)
        self.assertEqual(warned(REFUND), {})

    def test_policies_that_read_everything_are_asked_nothing(self):
        for name in ("dinner", "shopping", "returns", "refund", "inquiry"):
            with self.subTest(name=name):
                checks = y.compile(name)["checks"]
                self.assertNotIn("WARNING", {c["result"] for c in checks})
        self.assertEqual(warned(PURCHASE), {})

    def test_looking_up_a_row_by_a_field_does_not_check_the_field(self):
        # `p.intent` still finds the fact and the claim.
        rule = "        require p.intent == t.subject\n"
        self.asks(warned(PURCHASE, (rule, "")), "PlaceOrder", "intent", "Offer")

    def test_a_receipt_checks_a_proposal_only_if_it_was_quoted(self):
        rule = "        require p.item == t.item\n"
        self.assertNotIn(("UNREAD", "PlaceOrder"), warned(PURCHASE, (rule, "")))
        quoted = "    require fresh(Current(p.intent), 15m)\n"
        found = warned(PURCHASE, (rule, ""), (quoted, ""))
        self.asks(found, "PlaceOrder", "item", "Offer")

    def test_a_quote_counts_wherever_it_always_holds(self):
        item = ("        require p.item == t.item\n", "")
        old = "    require fresh(Current(p.intent), 15m)\n"
        fresh = "fresh(Current(p.intent), 15m)"
        limit = "        require p.total <= $300\n"
        moved = [item, (old, ""), (limit, limit + f"        require {fresh}\n")]
        self.assertNotIn(("UNREAD", "PlaceOrder"), warned(PURCHASE, *moved))
        for rule, asked in [
            (f"{fresh} and p.quantity == 1", False),
            (f"{fresh} or p.quantity == 1", True),
            (f"{fresh} when p.total > $50", True),
        ]:
            with self.subTest(rule=rule):
                found = warned(PURCHASE, item, (old, f"    require {rule}\n"))
                self.assertEqual(("UNREAD", "PlaceOrder") in found, asked)

    def test_the_condition_of_an_approval_reads_a_field(self):
        def add(exports):
            exports["records"]["Offer"]["fee"] = "USD"

        self.asks(warned(PURCHASE, change=add), "PlaceOrder", "fee", "Offer")
        own = ("when p.total > $100", "when p.total > $100 or p.fee > $5")
        self.assertEqual(warned(PURCHASE, own, change=add), {})
        policy = (
            "policy Limits {\n",
            "policy Limits {\n    approval Buyer before PlaceOrder when candidate.fee > $5\n",
        )
        self.assertEqual(warned(PURCHASE, policy, change=add), {})

    def test_an_action_can_read_its_receipt_itself(self):
        proof = "    confirm e.accepted and e.charged == p.total\n"
        less = "    confirm e.charged == p.total\n"
        self.asks(warned(PURCHASE, (proof, less)), "PlaceOrder", "accepted", "Order")
        both = ("confirm Placed(p, e)", "confirm Placed(p, e) and e.accepted")
        self.assertEqual(warned(PURCHASE, (proof, less), both), {})

    def test_a_whole_row_reads_every_field(self):
        line = ("Order(p.line)\n", "Order(p.line)\n        require {}\n")
        owner = ("        require line.owner == t.customer\n", "")
        for rule, asked in [("line == Order(t.line)", False), ("known(line)", True)]:
            with self.subTest(rule=rule):
                edit = (line[0], line[1].format(rule))
                found = warned(REFUND, owner, edit)
                self.assertEqual(("UNREAD", "Order") in found, asked)

    def test_a_reason_answers_and_stays_outside_the_program(self):
        def add(exports):
            exports["records"]["Offer"]["color"] = "Text"

        self.asks(warned(PURCHASE, change=add), "PlaceOrder", "color", "Offer")
        why = '\nrecord Offer {{ color unchecked "{}" }}\n'
        built, _ = compiled(PURCHASE, extra=why.format("Any will do."), change=add)
        self.assertNotIn("WARNING", {c["result"] for c in built["checks"]})
        self.assertEqual(built["fields"]["Offer"]["color"]["unchecked"], "Any will do.")
        self.assertIn("No rule reads it: Any will do.", describe.documentation(built))
        other, _ = compiled(PURCHASE, extra=why.format("Never mind."), change=add)
        self.assertEqual(built["semanticDigest"], other["semanticDigest"])
        self.assertTrue(y.diff(built, other)["reviewRequired"])

    def test_a_reason_nothing_needs_is_out_of_date(self):
        for record, field in [
            ("Offer", "total"),
            ("Offer", "id"),
            ("History", "clear"),
        ]:
            with self.subTest(record=record, field=field):
                extra = f'\nrecord {record} {{ {field} unchecked "Old." }}\n'
                self.assertIn(("STALE_ANSWER", record), warned(PURCHASE, extra=extra))


class Approvals(unittest.TestCase):
    def test_a_write_that_asks_nobody_needs_a_reason(self):
        self.assertIn(("UNASKED", "PlaceOrder"), warned(PURCHASE, (APPROVAL, "")))
        self.assertEqual(warned(PURCHASE, (APPROVAL, NOBODY)), {})

    def test_the_reason_is_published_but_changes_no_decision(self):
        built, _ = compiled(PURCHASE, (APPROVAL, NOBODY))
        plain, _ = compiled(PURCHASE, (APPROVAL, ""))
        why = {"purchase.PlaceOrder": "It is a small shop."}
        self.assertEqual(built["unasked"], why)
        self.assertNotIn("unasked", plain)
        # It is for a reviewer, so other rules need no words for a customer.
        self.assertNotIn("messages", built)
        self.assertEqual(built["semanticDigest"], plain["semanticDigest"])
        schema = json.loads((y.ROOT / "schemas/ir-2.0.json").read_text())
        jsonschema.Draft202012Validator(schema).validate(built)

    def test_it_cannot_ask_somebody_and_nobody(self):
        for source in (NOBODY + APPROVAL, APPROVAL + NOBODY):
            with self.assertRaisesRegex(ValueError, "APPROVAL_NONE"):
                compiled(PURCHASE, (APPROVAL, source))
        for bad in ("approval none\n", 'approval none because " "\n', NOBODY * 2):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compiled(PURCHASE, (APPROVAL, bad))

    def test_a_policy_can_ask_instead(self):
        # Inquiry's policy names who agrees, and its action what they agree to.
        checks = y.compile("inquiry")["checks"]
        self.assertNotIn("UNASKED", {c["code"] for c in checks})

    def test_a_review_shows_the_reason(self):
        def rows(old, new):
            sides = []
            for text in (old, new):
                bundle, given = compiled(PURCHASE, (APPROVAL, text))
                sides.append(review.Side(bundle, given["source"], given["exports"]))
            found = review.compare(*sides)
            return {r["rule"].split(".", 1)[1]: (r["effect"], r["new"]) for r in found}

        said = NOBODY.strip()
        found = rows(APPROVAL, NOBODY)
        self.assertEqual(found["PlaceOrder.approval.1"], ("looser", ""))
        self.assertEqual(found["PlaceOrder.approval.none"], ("wording", said))
        found = rows(NOBODY.replace("small", "large"), NOBODY)
        self.assertEqual(found, {"PlaceOrder.approval.none": ("wording", said)})
        bundles = [compiled(PURCHASE, (APPROVAL, t))[0] for t in ("", NOBODY)]
        self.assertTrue(y.diff(*bundles)["reviewRequired"])


class Builders(unittest.TestCase):
    def test_builders_write_both_reasons(self):
        action = Action(
            name="PlaceOrder",
            input="p: Offer",
            observes="e: Order",
            authority="Buy",
            require=("fresh(Current(p.intent), 15m)",),
            acquire="Once(p.intent)",
            confirm=("Placed(p, e)",),
            unasked="It is a small shop.",
        )
        self.assertIn(NOBODY.strip(), action.render())
        record = Record("Offer", dict(color=Field(unchecked="Any will do.")))
        self.assertEqual(
            record.render(), 'record Offer { color unchecked "Any will do." }'
        )
        self.assertNotIn("none", Approval("Buyer", "30m").render())


if __name__ == "__main__":
    unittest.main()
