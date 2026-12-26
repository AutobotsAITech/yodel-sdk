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
SHOPPING = y.ROOT / "examples/concierge/shopping"
AFTERCARE = y.ROOT / "examples/concierge/aftercare"
TRIP = y.ROOT / "examples/concierge/trip"
INQUIRY = y.ROOT / "fixtures/inquiry"
OWNER = 'require sameOwner: r.owner == t.owner because "Somebody else bought it."\n'
AFFORDABLE = """require affordable: c.total <= Wallet(t.buyer).remaining
            because "There isn't enough left in the household budget."
"""
APPROVAL = "    approval Buyer when p.total > $100 { expires 30m }\n"
CURRENT = "    require p == Current(p.intent)\n"
FRESH = "fresh(Current(p.intent), 15m)"
QUOTED = f"    require {FRESH}\n"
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
        # What was left out, where the question comes up and what it is about.
        charged = ("o.accepted and o.charged == c.total", "o.accepted")
        for root, edit, where, names, record in [
            (AFTERCARE, (OWNER, "\n"), "UndoPurchase", "owner", "Request"),
            (AFTERCARE, (OWNER, "\n"), "ReturnItem", "owner", "Reversal"),
            (SHOPPING, (AFFORDABLE, "\n"), "Wallet", "remaining", "Money"),
            (SHOPPING, charged, "PlaceOrder", "charged", "Order"),
            (PURCHASE, ("require p.quantity == 1\n", "\n"), "PlaceOrder", "quantity", "Offer"),
        ]:  # fmt: skip
            with self.subTest(where=where, names=names, record=record):
                self.asks(warned(root, edit), where, names, record)
        for root in (AFTERCARE, SHOPPING, PURCHASE):
            self.assertEqual(warned(root), {})

    def test_a_forgotten_refund_rule_leaves_a_field_that_nothing_reads(self):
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
        for name in ("refund", "inquiry"):
            with self.subTest(name=name):
                checks = y.compile(name)["checks"]
                self.assertNotIn("WARNING", {c["result"] for c in checks})
        self.assertEqual(warned(PURCHASE), {})

    def test_fields_that_no_rule_ever_read_are_asked_about(self):
        # Removing the documented exception should restore each warning.
        for name, action, fields in [
            ("dinner", "ReserveTable", "restaurant, slot of TableOffer"),
            ("shopping", "Checkout", "item, quote, seller, stock of DeliveredPrice"),
            ("returns", "OpenReturn", "order of ReturnOption"),
        ]:
            with self.subTest(name=name):
                y.require_clean(y.compile(name))
                original = y.inputs(name)["source"].partition("\nrecord ")[0]
                checks = y.compile(name, original)["checks"]
                asked = [c for c in checks if c["result"] == "WARNING"]
                self.assertEqual([c["rule"] for c in asked], [f"{name}.{action}"])
                self.assertIn(f"No rule reads {fields}.", asked[0]["detail"])

    def test_looking_up_a_row_by_a_field_does_not_check_the_field(self):
        # `p.intent` still finds the fact and the claim.
        rule = "        require p.intent == t.subject\n"
        self.asks(warned(PURCHASE, (rule, "")), "PlaceOrder", "intent", "Offer")

    def test_a_receipt_checks_a_proposal_only_if_it_was_quoted(self):
        rule = "        require p.item == t.item\n"
        self.assertNotIn(("UNREAD", "PlaceOrder"), warned(PURCHASE, (rule, "")))
        self.assertNotIn(
            ("UNREAD", "PlaceOrder"), warned(PURCHASE, (rule, ""), (CURRENT, QUOTED))
        )
        found = warned(PURCHASE, (rule, ""), (CURRENT, ""))
        self.asks(found, "PlaceOrder", "item", "Offer")

    def test_comparing_a_whole_proposal_leaves_out_its_key(self):
        def add(exports):
            exports["records"]["Order"]["offer"] = "Offer"

        proof = "    require e matches p on intent, item\n"
        whole = (proof, "    require (e matches p on intent, item) and e.offer == p\n")
        self.assertEqual(warned(PURCHASE, whole, change=add), {})
        item = ("        require p.item == t.item\n", "")
        self.assertNotIn(
            ("UNREAD", "PlaceOrder"), warned(PURCHASE, whole, item, change=add)
        )
        key = ("        require p.intent == t.subject\n", "")
        self.asks(
            warned(PURCHASE, whole, key, change=add), "PlaceOrder", "intent", "Offer"
        )

    def test_a_budget_reads_the_amount_it_limits(self):
        def add(exports):
            exports["records"]["Offer"]["charge"] = "USD"
            exports["connectors"]["Shop"]["amounts"]["spend"] = "charge"

        self.assertEqual(warned(PURCHASE, change=add), {})
        free = ("writes: 1 spend: $300", "writes: 1")
        found = warned(PURCHASE, free, change=add)
        self.asks(found, "PlaceOrder", "charge", "Offer")
        prefer = "        prefer p.delivery <= 3d\n"
        own = (prefer, prefer + "        budget { spend: $300 }\n")
        self.assertEqual(warned(PURCHASE, free, own, change=add), {})

    def test_a_plan_reads_the_amounts_it_limits(self):
        def add(exports):
            exports["records"]["Fare"]["charge"] = "USD"
            exports["records"]["Reversal"]["loss"] = "USD"
            for connector in exports["connectors"].values():
                for meter, field in connector.get("amounts", {}).items():
                    if field == "total" and "flight" in connector["permittedFields"]:
                        connector["amounts"][meter] = "charge"
                    if field == "fee":
                        connector["amounts"][meter] = "loss"

        # Leave only the plan's own limits.
        budget = "        budget { spend: MostSpent }\n"
        given = [(budget, ""), ("const MostSpent = $3000\n", "")]
        self.assertEqual(warned(TRIP, *given, change=add), {})
        plan = ("    budget { spend: t.limit }\n", "")
        undo = ("    undo within t.undoLimit\n", "")
        found = warned(TRIP, *given, plan, change=add)
        self.asks(found, "BookFlight", "charge", "Fare")
        found = warned(TRIP, *given, undo, change=add)
        self.asks(found, "CancelFlight", "loss", "Reversal")

    def test_a_connector_sum_checks_its_total_and_its_parts(self):
        def add(exports):
            exports["records"]["Offer"] |= dict(base="USD", fee="USD", sum="USD")

        def check(exports):
            add(exports)
            exports["connectors"]["Shop"]["sums"] = dict(sum=["base", "fee"])

        self.asks(warned(PURCHASE, change=add), "PlaceOrder", "base, fee, sum", "Offer")
        self.assertEqual(warned(PURCHASE, change=check), {})

    def test_a_host_function_reads_only_the_issuers_it_depends_on(self):
        def add(exports):
            exports["issuers"]["OtherCatalog"] = "OfferSnapshot"

        fresh = "    require fresh(CurrentOffer(p.listing), offerMaxAge)\n"
        found = warned(
            INQUIRY,
            (fresh, fresh + "    require fresh(Other(p.listing), 1h)\n"),
            extra="\nfact Other for listing: ListingRef returns OfferSnapshot from OtherCatalog\n",
            change=add,
        )
        asked = [rule.split(".")[-1] for code, rule in found if code == "UNREAD"]
        self.assertEqual(asked, ["Other"])

    def test_a_quote_counts_wherever_it_always_holds(self):
        item = ("        require p.item == t.item\n", "")
        limit = "        require p.total <= $300\n"
        moved = [item, (CURRENT, ""), (limit, limit + f"        require {FRESH}\n")]
        self.assertNotIn(("UNREAD", "PlaceOrder"), warned(PURCHASE, *moved))
        for rule, asked in [
            (f"{FRESH} and p.quantity == 1", False),
            (f"{FRESH} or p.quantity == 1", True),
            (f"{FRESH} when p.total > $50", True),
        ]:
            with self.subTest(rule=rule):
                found = warned(PURCHASE, item, (CURRENT, f"    require {rule}\n"))
                self.assertEqual(("UNREAD", "PlaceOrder") in found, asked)

    def test_the_condition_of_an_approval_reads_a_field(self):
        def add(exports):
            exports["records"]["Offer"]["fee"] = "USD"

        self.asks(warned(PURCHASE, change=add), "PlaceOrder", "fee", "Offer")
        own = ("when p.total > $100", "when p.total > $100 or p.fee > $5")
        self.assertEqual(warned(PURCHASE, own, change=add), {})

    def test_a_forgotten_receipt_rule_leaves_a_field_that_nothing_reads(self):
        proof = "    require e.accepted and e.charged == p.total\n"
        less = "    require e.charged == p.total\n"
        self.asks(warned(PURCHASE, (proof, less)), "PlaceOrder", "accepted", "Order")

    def test_a_whole_row_reads_every_field(self):
        row = "Wallet(t.buyer)"
        found = warned(SHOPPING, (AFFORDABLE, f"require {row} == {row}\n"))
        self.assertNotIn(("UNREAD", "Wallet"), found)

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
        schema = json.loads((y.ROOT / "schemas/ir-2.1.json").read_text())
        jsonschema.Draft202012Validator(schema).validate(built)

    def test_it_cannot_ask_somebody_and_nobody(self):
        for source in (NOBODY + APPROVAL, APPROVAL + NOBODY):
            with self.assertRaisesRegex(ValueError, "APPROVAL_NONE"):
                compiled(PURCHASE, (APPROVAL, source))
        for bad in ("approval none\n", 'approval none because " "\n', NOBODY * 2):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compiled(PURCHASE, (APPROVAL, bad))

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
            require=("fresh(Current(p.intent), 15m)",),
            acquire="Once(p.intent)",
            confirm="Placed",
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
