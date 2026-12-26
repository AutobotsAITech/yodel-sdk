"""Every clause a policy states is enforced, and nothing is skipped quietly."""

import copy
import unittest

import yodel as y
from yodel.snapshot import starting_usage, trusted_parameters
from test_language import approval, compiled, evaluate, offered, package, shop

SECOND = """
goal Browse for t: PurchaseRequest {
    subject t.subject
    apply Protection
    allow Search
    allow Checkout as p { require p.quantity == 1 }
    confirm history.verified
}
"""
OTHER = """
evidence Counted for p: DeliveredPrice observes e: AcceptedOrder {
    issuer Merchant
    confirm e.quantity == 99
}
"""
CONFIRM = "    confirm Proof(p, e)\n"
FRESH = "    require fresh(Current(p.intent), 60m)\n"
APPROVE = "    acquire Once(p.intent)\n"


def verdict(built, snap):
    return evaluate(built, snap)["decision"]["verdict"]


def reasons(built, snap):
    return {tuple(r) for r in evaluate(built, snap)["decision"]["reasons"]}


class Case(unittest.TestCase):
    def refuses(self, code, *edits, **more):
        with self.assertRaisesRegex(ValueError, code):
            shop(*edits, **more)


class Goals(Case):
    def test_a_module_has_one_goal(self):
        self.refuses("GOAL_MULTIPLE", extra=SECOND)

    def test_an_action_is_allowed_once(self):
        lax = "    allow Checkout as p { require p.newItem }\n    confirm history.verified\n}\n\nstrategy"
        self.refuses(
            "ALLOW_DUPLICATE", ("    confirm history.verified\n}\n\nstrategy", lax)
        )

    def test_the_engine_refuses_a_program_with_two_goals(self):
        built, ex = shop()
        built = copy.deepcopy(built)
        goals = built["semantic"]["decls"]
        goals["shopping.Aaa"] = goals["shopping.BuyHeadphones"]
        with self.assertRaisesRegex(ValueError, "GOAL"):
            evaluate((built, ex), offered("BUY01"))

    def test_the_action_must_be_named_when_there_are_several(self):
        name = "accounting.ap"
        snap = y.decode((y.directory(name) / "vectors/AP01.json").read_bytes())[
            "snapshot"
        ]
        self.assertEqual(y.evaluate(name, snap)["decision"]["verdict"], "ALLOW")
        snap.pop("action")
        with self.assertRaisesRegex(ValueError, "ACTION_REQUIRED"):
            y.evaluate(name, snap)


class Evidence(Case):
    def verify(self, built):
        snap = y.Fixture("BUY01").run()["snapshots"][0]
        # The receipt answers the operation this version of the policy issued.
        operation = evaluate(built, offered("BUY01"))["operation"]
        receipt = dict(snap["receipt"], operation=operation)
        snap = dict(snap, receipt=receipt, evidence=[y.digest(receipt)])
        return y.call("verify", **trusted_parameters(*built, snap))["decision"]

    def test_every_evidence_block_named_must_hold(self):
        self.assertEqual(self.verify(shop())["verdict"], "ALLOW")
        for confirm in [
            "    confirm Proof(p, e) and Counted(p, e)\n",
            "    confirm Proof(p, e) confirm Counted(p, e)\n",
            "    confirm Counted(p, e) and Proof(p, e)\n",
        ]:
            with self.subTest(confirm=confirm):
                built = shop((CONFIRM, confirm), extra=OTHER)
                self.assertNotEqual(self.verify(built)["verdict"], "ALLOW")

    def test_evidence_cannot_be_optional_or_about_something_else(self):
        self.refuses(
            "PROOF",
            (CONFIRM, "    confirm Proof(p, e) or Counted(p, e)\n"),
            extra=OTHER,
        )
        self.refuses("PROOF|TYPE", (CONFIRM, "    confirm Proof(p, p)\n"))


class Facts(Case):
    def screened(self):
        def change(ex):
            ex["issuers"]["Sanctions"] = "Screening"
            ex["records"]["Screening"] = dict(seller="EntityRef<Seller>", clear="Bool")

        return shop(
            (
                FRESH,
                FRESH
                + "    require fresh(Screened(p.seller), 1m)\n"
                + "    require Screened(p.seller).clear\n",
            ),
            extra="\nfact Screened for s: EntityRef<Seller> returns Screening from Sanctions\n",
            change=change,
        )

    def test_a_fact_the_host_never_supplied_is_unknown(self):
        built, snap = self.screened(), offered("BUY01")
        self.assertEqual(verdict(built, snap), "NEEDS_EVIDENCE")
        self.assertEqual({code for _, code in reasons(built, snap)}, {"UNKNOWN"})

    def test_each_fact_has_its_own_issuer_age_and_rows(self):
        built, snap = self.screened(), offered("BUY01")
        seller = evaluate(built, snap)["selected"]["seller"]
        row = dict(seller=seller, clear=True)

        def screening(rows, observed=snap["instant"], issuer="Sanctions"):
            fact = dict(issuer="shopping.core." + issuer, observed=observed, rows=rows)
            return dict(snap, facts=dict(snap["facts"], Screened=fact))

        self.assertEqual(verdict(built, screening([row])), "ALLOW")
        self.assertEqual(verdict(built, screening([dict(row, clear=False)])), "DENY")
        late = screening([row], observed="2027-01-04T17:58:00.000Z")
        self.assertIn("STALE", {code for _, code in reasons(built, late)})
        for other in (
            screening([]),
            screening([row], issuer="Catalog"),
            screening([dict(row, seller=dict(seller, id="Other"))]),
        ):
            self.assertEqual(verdict(built, other), "NEEDS_EVIDENCE")

    def test_only_the_stale_fact_is_reported(self):
        # A packet from two minutes ago is within five minutes. A ledger read 73
        # seconds ago is past sixty seconds.
        name = "accounting.ap"
        snap = y.decode((y.directory(name) / "vectors/AP01.json").read_bytes())[
            "snapshot"
        ]
        snap["instant"] = snap["cutoff"] = "2027-01-04T19:00:00.000Z"
        snap["facts"]["Packet"]["observed"] = "2027-01-04T18:58:00.000Z"
        snap["facts"]["LedgerState"]["observed"] = "2027-01-04T18:58:47.000Z"
        found = y.evaluate(name, snap)["decision"]
        self.assertEqual(len(found["reasons"]), 1, found["reasons"])
        rule, code = found["reasons"][0]
        self.assertEqual(code, "STALE")
        source = y.compile(name)["semantic"]["decls"][rule.rsplit(".require.", 1)[0]]
        rules = dict(source["require"])
        self.assertIn("LedgerState", str(rules[rule]))

    def test_fresh_needs_a_declared_fact(self):
        self.refuses("FRESH_FACT", (FRESH, "    require fresh(p.intent, 60m)\n"))

    def test_undeclared_facts_are_refused(self):
        snap = offered("BUY01")
        snap["facts"] = dict(snap["facts"], Extra=snap["facts"]["Current"])
        with self.assertRaisesRegex(ValueError, "FACTS"):
            evaluate(shop(), snap)


class Budgets(Case):
    def test_missing_usage_blocks_every_declared_budget(self):
        built, snap = shop(), offered("BUY01")
        self.assertEqual(verdict(built, snap), "ALLOW")
        for meter in snap["usage"]:
            if meter == "candidateChecks":  # counted from the snapshot itself
                continue
            with self.subTest(meter=meter):
                usage = {k: v for k, v in snap["usage"].items() if k != meter}
                found = reasons(built, dict(snap, usage=usage))
                self.assertEqual(
                    found,
                    {(f"shopping.Protection.budget.{meter}", "USAGE_UNKNOWN")},
                )
        without = {k: v for k, v in snap.items() if k != "usage"}
        self.assertNotEqual(verdict(built, without), "ALLOW")

    def test_usage_counts_against_the_declared_limit(self):
        built, snap = shop(), offered("BUY01")
        for meter, used, expected in [
            ("writes", "1", "BUDGET_EXHAUSTED"),
            ("reads", "37", "ALLOW"),
            ("reads", "38", "BUDGET_EXHAUSTED"),
            ("elapsedSeconds", "7200", "ALLOW"),
            ("elapsedSeconds", "7201", "BUDGET_EXHAUSTED"),
            ("spend", "50", "ALLOW"),
            ("spend", "50.01", "BUDGET_EXHAUSTED"),
        ]:
            with self.subTest(meter=meter, used=used):
                usage = dict(snap["usage"], **{meter: used})
                self.assertEqual(verdict(built, dict(snap, usage=usage)), expected)

    def test_spend_covers_the_amount_of_this_action(self):
        built = shop(("spend: $300", "spend: $50"))
        self.assertEqual(verdict(built, offered("BUY01")), "BUDGET_EXHAUSTED")

    def test_a_money_budget_must_say_what_to_count(self):
        self.refuses(
            "BUDGET_UNMETERED",
            change=lambda ex: ex["connectors"]["Contract"].pop("amounts"),
        )
        self.refuses(
            "BUDGET_AMOUNT",
            change=lambda ex: ex["connectors"]["Contract"].update(
                amounts=dict(spend="brand")
            ),
        )

    def test_starting_usage_lists_every_meter(self):
        built = shop()
        usage = starting_usage(*built, reads=3)
        self.assertEqual(usage["reads"], "3")
        self.assertEqual(usage["spend"], "0")
        with self.assertRaisesRegex(ValueError, "USAGE"):
            starting_usage(*built, raeds=3)


class Approvals(Case):
    def two(self):
        block = "approval {0} when p.total > $250 {{ bind all expires 30m uses 1 }}\n"
        return shop(
            (APPROVE, "    " + block.format("Supervisor") + APPROVE),
            change=lambda ex: ex.update(roles=["Principal", "Supervisor"]),
        )

    def test_two_roles_can_both_approve(self):
        built, snap = self.two(), offered("BUY03")
        first = evaluate(built, snap)
        self.assertEqual(first["decision"]["verdict"], "NEEDS_APPROVAL")
        self.assertEqual(len(first["decision"]["reasons"]), 2)
        given = {
            role: approval(first, snap, f"shopping.core.{role}")
            for role in ("Principal", "Supervisor")
        }
        for role, a in given.items():
            found = evaluate(built, dict(snap, approvals=[a]))["decision"]
            self.assertEqual(found["verdict"], "NEEDS_APPROVAL")
            self.assertEqual(len(found["reasons"]), 1)
        both = [*given.values()]
        self.assertEqual(verdict(built, dict(snap, approvals=both)), "ALLOW")
        self.assertEqual(verdict(built, dict(snap, approvals=both[::-1])), "ALLOW")

    def test_one_no_outranks_any_yes_and_survives_new_terms(self):
        built, snap = self.two(), offered("BUY03")
        first = evaluate(built, snap)
        yes = [
            approval(first, snap, f"shopping.core.{r}")
            for r in ("Principal", "Supervisor")
        ]
        for no in (
            dict(yes[0], declined=True),
            dict(yes[0], declined=True, fingerprint="0" * 64),
        ):
            for given in ([*yes, no], [no, *yes]):
                self.assertEqual(verdict(built, dict(snap, approvals=given)), "DENY")

    def test_a_malformed_answer_is_refused_not_ignored(self):
        built, snap = shop(), offered("BUY03")
        good = approval(evaluate(built, snap), snap)
        args = trusted_parameters(*built, snap)
        for bad in (
            {k: v for k, v in good.items() if k != "declined"} | dict(declind=True),
            {k: v for k, v in good.items() if k != "revoked"},
            dict(good, declined="true"),
            dict(good, note="ok"),
        ):
            args["snapshot"] = dict(args["snapshot"], approvals=[bad])
            with self.assertRaisesRegex(ValueError, "APPROVAL_FIELDS"):
                y.call("evaluate", **args)

    def test_spent_revoked_and_expired_approvals_do_not_count(self):
        built, snap = shop(), offered("BUY03")
        good = approval(evaluate(built, snap), snap)
        for bad in (
            dict(used=True),
            dict(revoked=True),
            dict(issued="2027-01-04T17:30:00.000Z"),
            dict(fingerprint="0" * 64),
            dict(role="shopping.core.Other"),
        ):
            with self.subTest(bad=bad):
                old = dict(good, **bad)
                self.assertEqual(
                    verdict(built, dict(snap, approvals=[old])), "NEEDS_APPROVAL"
                )
                self.assertEqual(
                    verdict(built, dict(snap, approvals=[old, good])), "ALLOW"
                )


class Unknown(Case):
    """An older engine must not skip what a newer compiler wrote."""

    def altered(self, edit):
        built, ex = shop()
        built = copy.deepcopy(built)
        edit(built["semantic"])
        with self.assertRaisesRegex(ValueError, "PROGRAM"):
            evaluate((built, ex), offered("BUY01"))

    def test_policies_have_no_scope(self):
        self.refuses(
            "SCOPE_REMOVED", ("policy Protection", "policy Protection scope objective")
        )

    def test_unknown_clauses_and_versions_are_refused(self):
        decls = "shopping.Protection", "shopping.BuyHeadphones", "shopping.Checkout"
        for id in decls:
            with self.subTest(id=id):
                self.altered(lambda p: p["decls"][id].update(require2=[["r", []]]))
        self.altered(lambda p: p["decls"]["shopping.Protection"].update(require=[]))
        self.altered(lambda p: p["decls"].update({"shopping.X": dict(kind="rule")}))
        for key in ("ir", "language", "minimum"):
            for version in ("1.0", "2.1", "9.0"):
                self.altered(lambda p: p.update({key: version}))
        self.altered(lambda p: p.pop("minimum"))

    def test_unknown_snapshot_fields_are_refused(self):
        built, snap = shop(), offered("BUY01")
        for old in ("approval", "current", "aprovals"):
            with self.assertRaisesRegex(ValueError, "SNAPSHOT_FIELD"):
                evaluate(built, dict(snap, **{old: []}))
            args = trusted_parameters(*built, snap)
            args["snapshot"] = dict(args["snapshot"], **{old: []})
            with self.assertRaisesRegex(ValueError, "SNAPSHOT_FIELD"):
                y.call("evaluate", **args)

    def test_a_file_can_state_its_language(self):
        source = package()["source"].removeprefix("language 2.0\n")
        built, _ = compiled("language 2.0\n" + source)
        self.assertEqual(built["semanticDigest"], shop()[0]["semanticDigest"])
        self.assertEqual(
            compiled("language 2.1\n" + source)[0]["semantic"]["language"], "2.1"
        )
        for version in ("1.0", "2.2", "3.0"):
            with self.assertRaisesRegex(ValueError, "LANGUAGE_VERSION"):
                compiled(f"language {version}\n" + source)

    def test_exports_can_have_any_version(self):
        built, ex = shop(change=lambda ex: ex.update(version="2.3.1"))
        self.assertEqual(verdict((built, ex), offered("BUY01")), "ALLOW")
        for version, valid in [("1.0", True), ("2.3.1", True), ("latest", False)]:
            raw = y.canonical(dict(ex, version=version))
            if valid:
                self.assertEqual(y.parse_exports(raw)["version"], version)
            else:
                with self.assertRaises(ValueError):
                    y.parse_exports(raw)


if __name__ == "__main__":
    unittest.main()
