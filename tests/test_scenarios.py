"""Cases written in the policy's own notation."""

import json
import unittest
from unittest import mock

import yodel as y
from yodel import cases, scenarios
from sources import Case

PURCHASE = y.ROOT / "examples/purchase"
# Every case in examples/purchase/cases.json, in the same order.
MIRROR = """
test "a small order needs nobody" for BuyItem { given fixture("base") expect ALLOW }
test "an order at the approval line needs nobody" for BuyItem {
    given fixture("base") with { candidates[0].total = $100 }
    expect ALLOW
}
test "a cent more needs the buyer" for BuyItem {
    given fixture("base") with { candidates[0].total = $100.01 }
    expect NEEDS_APPROVAL
    expect rule PlaceOrder.approval.1 failed
    expect approval Buyer
}
test "the buyer can approve it" for BuyItem {
    given fixture("base") with { candidates[0].total = $100.01 }
    approve Buyer
    expect ALLOW
}
test "nobody can approve an order over the limit" for BuyItem {
    given fixture("base") with { candidates[0].total = $300.01 }
    approve Buyer
    expect DENY
    expect rule BuyItem.allow.1.require.4 failed
}
test "a different item is refused" for BuyItem {
    given fixture("base") with { candidates[0].item = "toaster" }
    expect DENY
    expect rule BuyItem.allow.1.require.2 failed
}
test "an old price is not good enough" for BuyItem {
    given fixture("base") with {
        facts.Current.observed = instant "2027-01-04T17:45:00.000Z"
    }
    expect NEEDS_EVIDENCE
    expect rule Current.fresh failed
    expect fact Current is STALE
    expect refresh Current
}
test "a second order is refused" for BuyItem {
    given fixture("base") with { usage.writes = 1 }
    expect BUDGET_EXHAUSTED
    expect rule BuyItem.budget.writes failed
}
"""


def one(patch="", then="expect ALLOW", title="T", goal="BuyItem", fixture="base"):
    patch = f"with {{ {patch} }}" if patch else ""
    return f'test "{title}" for {goal} {{ given fixture("{fixture}") {patch} {then} }}'


class Suites(Case):
    def suite(self, text, example=PURCHASE):
        root = self.project(example=example)
        (root / scenarios.FILE).write_text(text)
        return root

    def failed(self, text, example=PURCHASE):
        _, failed = scenarios.run(self.suite(text, example))
        return "\n".join(failed)

    def unread(self, text):
        with self.assertRaises(ValueError) as caught:
            scenarios.parse(self.suite(text))
        return str(caught.exception)

    def test_it_says_the_same_as_every_json_case(self):
        root = self.suite(MIRROR)
        data = json.loads((PURCHASE / "cases.json").read_text())
        tests = scenarios.parse(root)
        self.assertEqual(
            [t["title"] for t in tests], [c["name"] for c in data["cases"]]
        )
        self.assertEqual(scenarios.run(root), (len(tests), []))
        with y.load(root) as policy:
            for test, case in zip(tests, data["cases"]):
                changes = [
                    [(p["path"], p["value"]) for p in test["patches"]],
                    [(k.split("."), v) for k, v in case.get("change", {}).items()],
                ]
                a, b = [
                    cases.settle(
                        policy, cases.prepare(policy, data["base"], c), test["approve"]
                    )
                    for c in changes
                ]
                self.assertEqual(a, b)
                self.assertEqual(test["verdict"], case["expect"])
                rules = [x["name"] for x in test["assertions"] if x["kind"] == "rule"]
                self.assertEqual(rules, [case["rule"]] if "rule" in case else [])

    def test_a_wrong_expectation_fails_and_says_where(self):
        for text, said in [
            (one(then="expect DENY"), "expected DENY, got ALLOW"),
            (
                one(then="expect ALLOW expect rule PlaceOrder.require.1 failed"),
                "no rule",
            ),
            (one(then="expect ALLOW expect approval Buyer"), "nobody"),
            (one(then="expect ALLOW expect fact Current is STALE"), "got CURRENT"),
            (one(then="expect ALLOW expect refresh Current"), "got CURRENT"),
        ]:
            with self.subTest(text):
                found = self.failed("\n" + text)
                self.assertIn("scenarios.test:2: T: ", found)
                self.assertIn(said, found)

    def test_a_met_approval_is_not_outstanding(self):
        then = "approve Buyer expect ALLOW expect approval Buyer"
        self.assertIn("nobody", self.failed(one("candidates[0].total = $150", then)))

    def test_a_scenario_that_cannot_be_judged_fails(self):
        for text, code in [
            (one(goal="BuyThing"), "NAME_UNKNOWN goal"),
            (one(then="approve Seller expect ALLOW"), "NAME_UNKNOWN role"),
            (one(then="expect ALLOW expect approval Seller"), "NAME_UNKNOWN role"),
            (one(then="expect ALLOW expect rule PlaceOrder.require.9 failed"), "rule"),
            (one(then="expect ALLOW expect fact Now is STALE"), "NAME_UNKNOWN fact"),
            (one("candidates[0].total = 100"), "SCENARIO_TYPE"),
            (one('candidates[0].total = "100"'), "SCENARIO_TYPE"),
            (one("candidates[0].item = 3"), "SCENARIO_TYPE"),
            (one("request.item = true"), "SCENARIO_TYPE"),
            (one('candidates[0].itm = "x"'), "SCENARIO_PATH"),
            (one('candidates[1].item = "x"'), "index"),
            (one('nonsense = "x"'), "SCENARIO_PATH"),
            (one('facts.Current.version = "x"'), "SCENARIO_TYPE"),
            (one("facts.Current.version = 2"), "CASE_PATH"),
            (one("usage.reads = 2"), "CASE_PATH"),
            (one(fixture="other"), "SCENARIO_FIXTURE"),
            (one(fixture="../cases"), "SCENARIO_FIXTURE"),
        ]:
            with self.subTest(text):
                self.assertIn(code, self.failed(text))

    def test_a_candidate_has_the_type_of_the_action_the_scenario_chooses(self):
        with y.load(PURCHASE) as policy:
            suite = scenarios.Suite(policy)
            decls = policy.bundle["semantic"]["decls"]
            place, quote = "purchase.PlaceOrder", "purchase.Quote"
            decls[quote] = dict(decls[place], input=["q", "Estimate"])
            suite.exports = dict(
                suite.exports,
                records=suite.exports["records"] | dict(Estimate=dict(total="Decimal")),
            )

            def patch(path, ty, value):
                return dict(path=path, type=ty, value=value)

            total = ["candidates", 0, "total"]
            usd, plain = patch(total, "USD", "100"), patch(total, "Decimal", "100")
            # Only the types matter here, so stop before the decision.
            self.enterContext(
                mock.patch.object(scenarios, "prepare", side_effect=EOFError)
            )
            for start, chosen, right, wrong in [
                (quote, place, usd, plain),
                (place, quote, plain, usd),
            ]:
                self.enterContext(
                    mock.patch.object(
                        scenarios, "fixture", return_value=dict(action=start)
                    )
                )
                switch = patch(["action"], "Text", chosen)
                test = scenarios.parse(self.suite(one()))[0]
                for patches in ([switch, right], [right, switch]):
                    with self.subTest(patches), self.assertRaises(EOFError):
                        suite.run(PURCHASE, dict(test, patches=patches))
                for patches in ([switch, wrong], [wrong, switch], [right]):
                    with (
                        self.subTest(patches),
                        self.assertRaisesRegex(scenarios.Mistake, "SCENARIO_TYPE"),
                    ):
                        suite.run(PURCHASE, dict(test, patches=patches))
            unknown = [patch(["action"], "Text", "Nothing"), usd]
            with self.assertRaisesRegex(scenarios.Mistake, "NAME_UNKNOWN action"):
                suite.run(PURCHASE, dict(test, patches=unknown))

    def test_a_suite_that_cannot_be_read(self):
        for text, code in [
            ("", "EMPTY"),
            (one() + one(), "SCENARIO_DUPLICATE"),
            (one() + " extra", "EXPECTED"),
            (one("candidates[-1].total = $1"), "SCENARIO_INDEX"),
            (one("candidates[1.5].total = $1"), "SCENARIO_INDEX"),
            (one("candidates[0].total = $1, candidates[0].total = $2"), "OVERLAP"),
            (one('request = "x", request.item = "x"'), "OVERLAP"),
            (one("candidates[0].total = $50 + $50"), "EXPECTED"),
            (one("candidates[0].total = Limit"), "SCENARIO_LITERAL"),
            (one(then="expect PERHAPS"), "SCENARIO_VERDICT"),
            (one(then="expect ALLOW expect fact Current is OLD"), "SCENARIO_STATUS"),
            (one(then="expect ALLOW expect luck"), "SCENARIO_ASSERTION"),
            (one(then=""), "expect"),
            ("import os " + one(), "test"),
        ]:
            with self.subTest(text):
                self.assertRegex(self.unread(text), "(?i)" + code)

    def test_facts_follow_the_proposal_unless_a_patch_says_otherwise(self):
        self.assertEqual(self.failed(one("candidates[0].total = $90")), "")
        moved = "candidates[0].total = $90, facts.Current.rows[0].total = $80"
        then = "expect NEEDS_EVIDENCE expect fact Current is NO_ROW"
        self.assertEqual(self.failed(one(moved, then)), "")

    def test_named_fixtures_need_no_cases_json(self):
        root = self.suite(one(fixture="kettle"))
        base = json.loads((root / "cases.json").read_text())["base"]
        (root / "cases.json").unlink()
        (root / "fixtures").mkdir()
        (root / "fixtures/kettle.json").write_text(json.dumps(base))
        said = json.loads(self.cli("test", root))
        self.assertEqual(said, dict(passed=1, scenarios=1))
        (root / "elsewhere.json").write_text(json.dumps(base))
        (root / "fixtures/link.json").symlink_to(root / "elsewhere.json")
        (root / scenarios.FILE).write_text(one(fixture="link"))
        self.assertIn("PATH_ESCAPE", self.cli("test", root, ok=False))

    def test_the_command_runs_both_suites(self):
        plain = json.loads(self.cli("test", PURCHASE))
        self.assertNotIn("scenarios", plain)
        root = self.suite(MIRROR)
        both = json.loads(self.cli("test", root))
        self.assertEqual((both["passed"], both["scenarios"]), (16, 8))
        path = root / "cases.json"
        path.write_text(
            path.read_text().replace('"expect": "ALLOW"', '"expect": "DENY"', 1)
        )
        (root / scenarios.FILE).write_text(one(then="expect DENY"))
        said = self.cli("test", root, ok=False)
        self.assertIn("1 of 8 cases failed", said)
        self.assertIn("1 of the checks in 1 scenarios failed", said)

    def test_an_empty_list_of_cases_is_still_a_mistake(self):
        root = self.suite(MIRROR)
        data = json.loads((root / "cases.json").read_text())
        (root / "cases.json").write_text(json.dumps(dict(data, cases=[])))
        self.cli("test", root, ok=False)

    def test_one_scenario_by_its_exact_title(self):
        root = self.suite(MIRROR)
        said = self.cli("test", root, "--scenario", "a second order is refused")
        self.assertEqual(json.loads(said), dict(passed=1, scenarios=1))
        self.assertIn(
            "SCENARIO_UNKNOWN",
            self.cli("test", root, "--scenario", "a second", ok=False),
        )
        self.cli("test", PURCHASE, "--scenario", "a second order is refused", ok=False)
        self.cli("test", root, "--scenario", "T", "--list", ok=False)

    def test_a_suite_is_not_part_of_the_policy(self):
        root = self.suite(MIRROR)
        with y.load(root) as policy:
            before = policy.bundle
        (root / scenarios.FILE).write_text(one())
        with y.load(root) as policy:
            self.assertEqual(policy.bundle, before)


if __name__ == "__main__":
    unittest.main()
