"""Values that a policy lets its project set, and how far."""

import json
import unittest

import yodel as y
from yodel import builder, review
from yodel.sdk import pin
from sources import EXAMPLE, SOURCE, Case, build, change, contract

THRESHOLD = "param ApprovalThreshold = $100 within [$0 .. $300]"
LIFETIME = "param QuoteLifetime = 15m within [1m .. 30m]"


def total(value):
    return {"candidates.0.total": value}


def param(line):
    return change(SOURCE, (LIFETIME, LIFETIME + "\n" + line))


class Values(Case):
    def test_the_threshold_moves_with_the_setting(self):
        default, higher = self.policy(), self.policy(ApprovalThreshold="125")
        for value, first, second in [
            ("100", "ALLOW", "ALLOW"),
            ("100.01", "NEEDS_APPROVAL", "ALLOW"),
            ("125", "NEEDS_APPROVAL", "ALLOW"),
            ("125.01", "NEEDS_APPROVAL", "NEEDS_APPROVAL"),
        ]:
            with self.subTest(value):
                self.assertEqual(self.verdict(default, total(value)), first)
                self.assertEqual(self.verdict(higher, total(value)), second)

    def test_both_ends_of_a_range_are_allowed(self):
        for value in ("0", "300"):
            build(ApprovalThreshold=value)
        for value in ("300.01", "-0.01"):
            self.refused("PARAM_RANGE", ApprovalThreshold=value)

    def test_a_setting_has_to_have_the_declared_type(self):
        for name, value in [
            ("ApprovalThreshold", "1.001"),
            ("ApprovalThreshold", "$125"),
            ("ApprovalThreshold", True),
            ("ApprovalThreshold", 125),
            ("ApprovalThreshold", None),
            ("QuoteLifetime", "10m"),
            ("QuoteLifetime", "0.5"),
        ]:
            with self.subTest(name, value=value):
                self.refused("PARAM_TYPE", **{name: value})
        self.refused("PARAM_RANGE", QuoteLifetime="0")
        self.assertIn("Approval", self.refused("PARAM_UNKNOWN", Approval="1"))

    def test_a_bad_default_is_refused_even_if_it_is_never_used(self):
        for new, code in [
            ("$400 within [$0 .. $300]", "PARAM_RANGE"),
            ("15m within [$0 .. $300]", "PARAM_TYPE"),
            ("$100 within [$300 .. $0]", "PARAM_RANGE"),
            ("$100 within [0 .. $300]", "PARAM_TYPE"),
            ("$50 + $50", "EXPECTED"),
            ("QuoteLifetime", "PARAM_LITERAL"),
            ("none", "PARAM_LITERAL"),
        ]:
            source = change(SOURCE, (THRESHOLD, f"param ApprovalThreshold = {new}"))
            with self.subTest(new):
                if code == "EXPECTED":
                    with self.assertRaises(ValueError):
                        build(source, ApprovalThreshold="100")
                else:
                    self.refused(code, source, ApprovalThreshold="100")

    def test_text_and_bool_have_no_order(self):
        self.refused("PARAM_RANGE", param('param Shop = "a" within ["a" .. "b"]'))
        build(param("param Strict = true"), Strict=False)

    def test_names_are_declared_once(self):
        self.refused("DUPLICATE", param("param QuoteLifetime = 5m"))
        self.refused("DUPLICATE", param("const QuoteLifetime = 5m"))

    def test_the_default_says_what_type_it_is(self):
        for text, ty in [
            ("true", "Bool"),
            ('"a"', "Text"),
            ("1", "Int64"),
            ("1.5", "Decimal"),
            ("$1", "USD"),
            ("1h", "Duration"),
        ]:
            made = build(param(f"param Spare = {text}"))["semantic"]["parameters"]
            self.assertEqual(made["purchase.Spare"]["type"], ty)

    def test_one_goes_wherever_a_constant_can(self):
        for old, new in [
            ("expires 30m", "expires QuoteLifetime"),
            ("suppress 24h", "suppress QuoteLifetime"),
            ("budget { writes: 1", "budget { elapsed: QuoteLifetime writes: 1"),
            ("budget { writes: 1", "budget { writes: Spare"),
        ]:
            source = change(param("param Spare = 1 within [1 .. 3]"), (old, new))
            fixed = source.replace(
                "param QuoteLifetime = 15m within [1m .. 30m]",
                "const QuoteLifetime = 15m",
            )
            with self.subTest(new):
                build(fixed)
                build(source, QuoteLifetime="600000", Spare="2")
        source = change(SOURCE, ("expires 30m", "expires QuoteLifetime"))
        ends = [
            build(source, QuoteLifetime=v)["semantic"]["decls"]["purchase.PlaceOrder"][
                "approval"
            ][0]["expires"]
            for v in ("600000", "1200000")
        ]
        self.assertNotEqual(*ends)

    def test_a_budget_and_a_declared_freshness_can_use_one(self):
        source = change(
            param("param Most = $300 within [$1 .. $300]"),
            ("spend: $300", "spend: Most"),
            ("Offer from Catalog", "Offer from Catalog fresh QuoteLifetime"),
        )
        self.assertEqual(self.verdict(self.policy(source)), "ALLOW")
        tight = self.policy(source, Most="50")
        self.assertEqual(self.verdict(tight), "BUDGET_EXHAUSTED")

    def test_a_policy_without_parameters_takes_none(self):
        plain = y.ROOT / "examples/purchase"
        found = y.gather(plain, "purchase", None, "module.yodel")
        with self.assertRaisesRegex(ValueError, "PARAM_UNKNOWN"):
            y.call("compile", **found, parameters=dict(ApprovalThreshold="1"))
        plain = y.call("compile", **found)
        self.assertEqual(y.call("compile", **found, parameters={}), plain)


class Digests(Case):
    def test_order_does_not_matter_and_every_value_does(self):
        a = build(ApprovalThreshold="125", QuoteLifetime="600000")
        b = build(QuoteLifetime="600000", ApprovalThreshold="125")
        self.assertEqual(y.canonical(a), y.canonical(b))
        self.assertNotEqual(a["semanticDigest"], build()["semanticDigest"])

    def test_the_default_written_out_changes_only_where_it_came_from(self):
        plain, same = build(), build(ApprovalThreshold="100")
        self.assertEqual(plain["semanticDigest"], same["semanticDigest"])
        id = "purchase.ApprovalThreshold"
        self.assertEqual(plain["parameterSources"][id]["source"], "default")
        self.assertEqual(same["parameterSources"][id]["source"], "override")
        self.assertTrue(y.diff(plain, same)["reviewRequired"])

    def test_an_unused_parameter_counts_and_is_warned_about(self):
        source = param("param Spare = 1 within [1 .. 3]")
        plain = build(source)
        self.assertNotEqual(
            plain["semanticDigest"], build(source, Spare="2")["semanticDigest"]
        )
        warned = {c["rule"] for c in plain["checks"] if c["result"] == "WARNING"}
        self.assertEqual(warned, {"purchase.Spare"})
        wider = change(source, ("[1 .. 3]", "[1 .. 4]"))
        self.assertNotEqual(plain["semanticDigest"], build(wider)["semanticDigest"])

    def test_a_yes_does_not_outlive_a_changed_value(self):
        for bind, source in dict(all=SOURCE, contract=contract()).items():
            old = self.policy(source)
            snapshot = self.snapshot(old, total("150"))
            result = old.evaluate(snapshot)
            yes = old.approval(result, "Buyer", at=snapshot["instant"])
            snapshot["approvals"] = [yes]
            self.assertEqual(old.authorize(snapshot)["verdict"], "ALLOW")
            for name, value in [
                ("ApprovalThreshold", "125"),
                ("QuoteLifetime", "600000"),
            ]:
                with self.subTest(bind, name=name):
                    new = self.policy(source, **{name: value})
                    self.assertEqual(
                        new.authorize(snapshot)["verdict"], "NEEDS_APPROVAL"
                    )

    def test_the_engine_refuses_values_no_compiler_wrote(self):
        policy = self.policy()
        snapshot = self.snapshot(policy)
        id = "purchase.ApprovalThreshold"
        for edit in (
            lambda p: p["parameters"][id].update(value="301"),
            lambda p: p["parameters"][id].update(type="Offer"),
            lambda p: p["parameters"][id].pop("bounds"),
            lambda p: p["parameters"].clear(),
            lambda p: p.pop("parameters"),
            lambda p: p["features"].remove("parameters"),
            lambda p: p.update(language="2.0"),
            lambda p: p.update(language="2.0", ir="2.0", minimum="2.0"),
            lambda p: p.update(language="2.2", ir="2.2", minimum="2.2"),
        ):
            bundle = y.decode(y.canonical(policy.bundle))
            edit(bundle["semantic"])
            with self.assertRaises(ValueError):
                y.evaluate((bundle, policy.exports), snapshot)


class Sealed(Case):
    def test_a_sealed_policy_runs_only_with_its_own_values(self):
        exports, _ = y.closure(EXAMPLE)
        values = dict(ApprovalThreshold="125")
        exports["outcomes"]["BuyItem"] |= dict(
            sourceDigest=y.digest(SOURCE), parametersDigest=y.digest(values)
        )
        sources = dict(
            module="purchase", source=SOURCE, file="module.yodel", exports=exports
        )
        lock = pin(exports)
        sealed = y.compile_sealed(dict(sources, parameters=values), lock)
        id = "purchase.ApprovalThreshold"
        self.assertEqual(sealed["semantic"]["parameters"][id]["value"], "125")
        for more in ({}, dict(parameters=dict(ApprovalThreshold="126"))):
            with self.assertRaisesRegex(ValueError, "PARAMETER_LOCK"):
                y.compile_sealed(sources | more, lock)

    def test_a_folder_with_a_seal_is_held_to_it(self):
        root = self.project(toml='\n[parameters]\nApprovalThreshold = "125"\n')
        exports = json.loads((root / "exports.json").read_text())
        exports["outcomes"]["BuyItem"] |= dict(
            sourceDigest=y.digest(SOURCE),
            parametersDigest=y.digest(dict(ApprovalThreshold="125")),
        )
        (root / "exports.json").write_text(json.dumps(exports))
        self.cli("lock", root)
        self.cli("check", root)
        toml = root / "yodel.toml"
        toml.write_text(toml.read_text().replace("125", "150"))
        self.assertIn("PARAMETER_LOCK", self.cli("check", root, ok=False))


class Projects(Case):
    def test_yodel_toml_sets_them(self):
        root = self.project(toml='\n[parameters]\nApprovalThreshold = "125"\n')
        with y.load(root) as policy:
            self.assertEqual(self.verdict(policy, total("125")), "ALLOW")

    def test_a_number_in_yodel_toml_is_refused(self):
        root = self.project(toml="\n[parameters]\nApprovalThreshold = 125\n")
        self.assertIn("PARAM_TYPE", self.cli("check", root, ok=False))

    def test_the_review_says_which_way_a_value_moved(self):
        for toml, effect in [
            ('ApprovalThreshold = "125"', "Looser"),
            ('ApprovalThreshold = "75"', "Tighter"),
            ('QuoteLifetime = "600000"', "Tighter"),
            ('QuoteLifetime = "1200000"', "Looser"),
            ('ApprovalThreshold = "100"', "Wording"),
        ]:
            with self.subTest(toml):
                root = self.project(toml=f"\n[parameters]\n{toml}\n")
                said = self.cli("diff", EXAMPLE, root)
                self.assertTrue(said.startswith(effect), said)
                self.assertIn("affects purchase.PlaceOrder", said)
                self.assertIn("set in yodel.toml", said)

    def test_new_bounds_are_for_a_person_to_judge(self):
        root = self.project(("[$0 .. $300]", "[$0 .. $200]"))
        self.assertTrue(self.cli("diff", EXAMPLE, root).startswith("Unclear (1)"))

    def test_review_compares_two_builds(self):
        exports, _ = y.closure(EXAMPLE)
        old, new = build(), build(ApprovalThreshold="125")
        sides = [review.Side(b, SOURCE, exports) for b in (old, new)]
        rows = {r["rule"]: r["effect"] for r in review.compare(*sides)}
        self.assertEqual(rows["purchase.ApprovalThreshold"], "looser")


class Builders(unittest.TestCase):
    def test_a_parameter_renders_as_it_is_written(self):
        made = builder.Param("ApprovalThreshold", "$100", ("$0", "$300"))
        self.assertEqual(made.render(), THRESHOLD)
        self.assertEqual(
            builder.Param("Strict", "true").render(),
            "param Strict = true",
        )


if __name__ == "__main__":
    unittest.main()
