"""Evidence requirements: which facts permit an action, and what to do without them."""

import itertools
import json
import re
import time
import unittest

import jsonschema

import yodel as y
from yodel import builder
from yodel.facts import current, explain, options, refreshes
from yodel.plan import Plan
from yodel.snapshot import trusted_parameters
import test_plan
from sources import EXAMPLE, FIRST, GROUP, SECOND, SOURCE, Case, build, change, contract

SWAPPED = change(SOURCE, (FIRST, "FIRST"), (SECOND, FIRST), ("FIRST", SECOND))
ID = "purchase.PlaceOrder.CurrentQuote"
NOW = "2027-01-04T18:00:00.000Z"
OLD = "2027-01-04T17:00:00.000Z"


def only(*lines, more=""):
    """The policy with another requirement in place of the example's."""
    body = "\n".join(lines)
    return change(
        SOURCE,
        (GROUP, f"requirement CurrentQuote for p: Offer {{ {body} }}\n{more}\n"),
    )


class Groups(Case):
    def seen(self, policy, state, name):
        """What one catalog said, in the state that a test asks for."""
        issuer = {"Current": "Catalog", "Backup": "BackupCatalog"}[name]
        row = self.snapshot(policy)["candidates"][0]
        fact = policy.fact(name, [row], at=NOW)
        self.assertTrue(fact["issuer"].endswith(issuer))
        other = dict(row, total="95")
        return {
            "CURRENT": [fact],
            "MISSING": [],
            "STALE": [dict(fact, observed=OLD)],
            "EXPIRED": [dict(fact, validUntil=NOW)],
            "FUTURE": [dict(fact, recorded="2027-01-04T18:00:00.001Z")],
            "NO_ROW": [dict(fact, rows=[other])],
            "ISSUER": [dict(fact, issuer="Mallory")],
            "CONFLICTED": [fact, dict(fact, rows=[other])],
        }[state]

    def judge(self, policy, change=(), **states):
        facts = {k: self.seen(policy, v, k) for k, v in states.items()}
        snapshot = self.snapshot(policy, change, facts=facts)
        return policy.evaluate(snapshot)

    def test_every_pair_of_states_in_both_orders(self):
        open_ = {"MISSING": "REFRESH", "STALE": "REFRESH", "EXPIRED": "REFRESH"}
        open_ |= {"FUTURE": "REFRESH", "NO_ROW": "REPLAN"}
        faults = {"ISSUER", "CONFLICTED"}
        policies = [self.policy(), self.policy(SWAPPED)]
        states = ["CURRENT", *open_, *faults]
        for a, b in itertools.product(states, states):
            for policy, first in zip(policies, ("Current", "Backup")):
                with self.subTest(Current=a, Backup=b, first=first):
                    result = self.judge(policy, Current=a, Backup=b)
                    (group,) = result["requirements"]
                    flat = {
                        f["fact"].split(".")[1]: f["action"]
                        for f in result.get("facts", [])
                    }
                    verdict = result["decision"]["verdict"]
                    either = group["of"][0]
                    states_ = dict(Current=a, Backup=b)
                    if faults & {a, b}:
                        self.assertEqual(
                            (verdict, group["status"]), ("BLOCKED", "BLOCKED")
                        )
                        bad = {k for k, v in states_.items() if v in faults}
                        self.assertEqual(flat, dict.fromkeys(bad, "INVESTIGATE"))
                        self.assertEqual(options(result), [])
                        self.assertNotIn("Refresh", explain(result))
                    elif "CURRENT" in (a, b):
                        self.assertEqual(
                            (verdict, group["status"]), ("ALLOW", "SATISFIED")
                        )
                        good = [k for k, v in states_.items() if v == "CURRENT"]
                        used = first if first in good else good[0]
                        self.assertEqual(flat, {used: None})
                        place = "1" if used == first else "2"
                        self.assertEqual(either["branch"], f"{ID}.1.{place}")
                        self.assertEqual(refreshes(result), [])
                        self.assertEqual(options(result), [])
                        self.assertTrue(current(result))
                    else:
                        self.assertEqual(
                            (verdict, group["status"]),
                            ("NEEDS_EVIDENCE", "UNSATISFIED"),
                        )
                        self.assertEqual(flat, {})
                        self.assertFalse(current(result))
                        (choice,) = options(result)
                        self.assertEqual(
                            {(way[0][0], way[0][2]) for way in choice},
                            {(k, open_[v]) for k, v in states_.items()},
                        )

    def test_the_whole_snapshot_has_to_be_trusted(self):
        policy = self.policy()
        self.assertEqual(self.verdict(policy, trusted=False), "BLOCKED")

    def test_order_of_observations_changes_nothing(self):
        policy = self.policy()
        older = dict(self.seen(policy, "STALE", "Current")[0])
        facts = [older, *self.seen(policy, "CURRENT", "Current")]
        answers = [
            policy.evaluate(self.snapshot(policy, facts=dict(Current=list(seen))))
            for seen in itertools.permutations(facts)
        ]
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(answers[0]["decision"]["verdict"], "ALLOW")

    def test_exact_ends(self):
        policy = self.policy()
        for name, observed, expected in [
            ("Current", "2027-01-04T17:45:00.001Z", "ALLOW"),
            ("Current", "2027-01-04T17:45:00.000Z", "NEEDS_EVIDENCE"),
            ("Backup", "2027-01-04T17:55:00.001Z", "ALLOW"),
            ("Backup", "2027-01-04T17:55:00.000Z", "NEEDS_EVIDENCE"),
        ]:
            (fact,) = self.seen(policy, "CURRENT", name)
            for more, verdict in [
                (dict(observed=observed), expected),
                (dict(validUntil="2027-01-04T18:00:00.001Z"), "ALLOW"),
                (dict(validUntil=NOW), "NEEDS_EVIDENCE"),
            ]:
                with self.subTest(name, **more):
                    facts = {name: [dict(fact, **more)]}
                    self.assertEqual(self.verdict(policy, facts=facts), verdict)

    def test_a_stricter_limit_that_is_not_used_leaves_no_trace(self):
        loose, tight = (
            "need Current(p.intent) fresh 15m",
            "need Current(p.intent) fresh 1m",
        )
        backup = "need Backup(p.intent) fresh 5m"
        source = only(f"either {{ {tight} {backup} }} or {{ {loose} }}")
        policy = self.policy(source)
        (fact,) = self.seen(policy, "CURRENT", "Current")
        facts = dict(Current=[dict(fact, observed="2027-01-04T17:50:00.000Z")])
        result = policy.evaluate(self.snapshot(policy, facts=facts))
        self.assertEqual(result["decision"]["verdict"], "ALLOW")
        self.assertEqual([f["status"] for f in result.get("facts", [])], ["CURRENT"])
        self.assertTrue(current(result))

    def test_the_facts_own_limit_still_applies(self):
        source = change(SOURCE, ("from Catalog\n", "from Catalog fresh 2m\n"))
        need = build(source)["semantic"]["decls"]["purchase.PlaceOrder"]["requirements"]
        self.assertEqual(need[0]["of"][0]["of"][0]["of"][0]["age"], "120000")

    def test_a_mandatory_need_beside_a_choice(self):
        source = only(
            SECOND, f"either {{ {FIRST} }} or {{ need Backup(p.intent) fresh 1m }}"
        )
        policy = self.policy(source)
        result = self.judge(policy, Current="CURRENT", Backup="STALE")
        self.assertEqual(result["decision"]["verdict"], "NEEDS_EVIDENCE")
        self.assertEqual([name for name, _ in refreshes(result)], ["Backup"])
        self.assertEqual(options(result), [])

    def test_one_need_decides_like_an_inline_check(self):
        inline = self.policy(
            change(
                SOURCE,
                ("satisfy CurrentQuote(p)", "require fresh(Current(p.intent), 15m)"),
            )
        )
        group = self.policy(only("need Current(p.intent) fresh 15m"))
        for state in "CURRENT MISSING STALE EXPIRED FUTURE NO_ROW CONFLICTED".split():
            with self.subTest(state):
                a, b = (self.judge(p, Current=state) for p in (inline, group))
                views = [{f["fact"]: f["action"] for f in r["facts"]} for r in (a, b)]
                self.assertEqual(*views)
                same = a["decision"]["verdict"] == b["decision"]["verdict"]
                self.assertEqual(same, True, (a["decision"], b["decision"]))
        # An answer from someone else is missing evidence inline, and a fault here.
        self.assertEqual(
            self.judge(group, Current="ISSUER")["decision"]["verdict"], "BLOCKED"
        )

    def test_a_stronger_reason_wins(self):
        policy = self.policy()
        stale = dict(Current="STALE", Backup="STALE")
        result = self.judge(policy, {"candidates.0.item": "toaster"}, **stale)
        self.assertEqual(result["decision"]["verdict"], "DENY")
        spent = self.judge(
            policy, {"usage.writes": "1"}, Current="CURRENT", Backup="STALE"
        )
        self.assertEqual(spent["decision"]["verdict"], "BUDGET_EXHAUSTED")

    def test_a_yes_does_not_stand_in_for_evidence(self):
        policy = self.policy()
        snapshot = self.snapshot(policy, {"candidates.0.total": "150"})
        result = policy.evaluate(snapshot)
        self.assertEqual(result["decision"]["verdict"], "NEEDS_APPROVAL")
        yes = policy.approval(result, "Buyer", at=NOW)
        snapshot["approvals"] = [yes]
        self.assertEqual(policy.authorize(snapshot)["verdict"], "ALLOW")
        later = "2027-01-04T18:16:00.000Z"
        snapshot |= dict(instant=later, cutoff=later)
        result = policy.evaluate(snapshot)
        self.assertEqual(result["decision"]["verdict"], "NEEDS_EVIDENCE")

    def test_a_late_receipt_does_not_need_a_fresh_price(self):
        policy = self.policy()
        snapshot = self.snapshot(policy, facts={})
        result = policy.evaluate(snapshot)
        self.assertEqual(result["decision"]["verdict"], "NEEDS_EVIDENCE")
        checked = policy.verify(snapshot)
        self.assertNotIn("requirements", checked)
        codes = [rule for rule, _ in checked["decision"]["reasons"]]
        self.assertFalse([r for r in codes if "CurrentQuote" in r], codes)

    def test_the_answer_is_the_same_every_time(self):
        policy = self.policy()
        a, b = (self.judge(policy, Current="CURRENT", Backup="CURRENT") for _ in "ab")
        self.assertEqual(y.canonical(a), y.canonical(b))
        c = self.judge(policy, Current="CURRENT", Backup="STALE")
        self.assertNotEqual(a["decision"], c["decision"])

    def test_a_policy_without_groups_reports_none(self):
        with y.load(y.ROOT / "examples/purchase") as policy:
            self.assertNotIn("requirements", policy.evaluate(self.snapshot(policy)))


class Nesting(Case):
    def test_groups_can_need_groups(self):
        source = only(
            f"either {{ satisfy First(p) }} or {{ {SECOND} }}",
            more=f"requirement First for o: Offer {{ {FIRST.replace('p.', 'o.')} }}",
        )
        policy = self.policy(source)
        self.assertEqual(self.verdict(policy), "ALLOW")
        (group,) = policy.evaluate(self.snapshot(policy))["requirements"]
        self.assertEqual(group["of"][0]["of"][0]["of"][0]["name"], "purchase.First")

    def test_a_cycle_names_everyone_in_it(self):
        source = only(
            "satisfy A(p)",
            more="requirement A for p: Offer { satisfy B(p) }\n"
            "requirement B for p: Offer { satisfy A(p) }",
        )
        self.assertIn("->", self.refused("REQUIREMENT_CYCLE", source))
        self.refused("REQUIREMENT_CYCLE", only("satisfy CurrentQuote(p)"))

    def test_mistakes(self):
        for lines, code in [
            ([], "REQUIREMENT_EMPTY"),
            (["either { } or { " + FIRST + " }"], "REQUIREMENT_EMPTY"),
            (["either { " + FIRST + " }"], "or"),
            ([FIRST, FIRST], "REQUIREMENT_DUPLICATE"),
            (
                ["either { " + FIRST + " } or { " + FIRST + " }"],
                "REQUIREMENT_DUPLICATE",
            ),
            (["need Nobody(p.intent) fresh 5m"], "NAME_UNKNOWN"),
            (["satisfy Nobody(p)"], "NAME_UNKNOWN"),
            (["need Current(q.intent) fresh 5m"], "REQUIREMENT_KEY"),
            (["need Current(p.item) fresh 5m"], "REQUIREMENT_KEY"),
            (["need Current(p.nothing) fresh 5m"], "FIELD"),
            (["need Current(p.intent) fresh $5"], "TYPE"),
            (["need Current(p.intent) fresh 0m"], "DURATION"),
            (["need Current(p.intent) fresh Soon"], "REQUIREMENT_AGE"),
            (["need Current(p.intent) fresh ApprovalThreshold"], "TYPE"),
            (["need Current(p.intent)"], "fresh"),
        ]:
            with self.subTest(lines):
                self.refused(code, only(*lines))
        self.refused(
            "REQUIREMENT_BINDER",
            change(SOURCE, ("satisfy CurrentQuote(p)", "satisfy CurrentQuote(q)")),
        )

    def test_limits_hold_before_anything_is_written_out(self):
        groups = [f"requirement G0 for p: Offer {{ {FIRST} {SECOND} }}"]
        for n in range(1, 40):
            groups.append(
                f"requirement G{n} for p: Offer {{ either {{ satisfy G{n - 1}(p) }} "
                f"or {{ satisfy G{n - 1}(p) need Current(p.intent) fresh 1m }} }}"
            )
        self.refused(
            "REQUIREMENT_LIMIT", only("satisfy G39(p)", more="\n".join(groups))
        )

    def test_the_largest_group_is_quick(self):
        source, timed = largest(), []
        policy = self.policy(source)
        snapshot = self.snapshot(policy)
        for _ in range(20):
            start = time.perf_counter()
            result = policy.evaluate(snapshot)
            timed.append(time.perf_counter() - start)
        self.assertEqual(result["decision"]["verdict"], "ALLOW")
        self.assertLess(sorted(timed)[10], 0.25)

    def test_the_engine_refuses_trees_no_compiler_wrote(self):
        policy = self.policy()
        snapshot = self.snapshot(policy)

        def action(p):
            return p["decls"]["purchase.PlaceOrder"]

        def either(p):
            return action(p)["requirements"][0]["of"][0]

        def leaf(p):
            return either(p)["of"][0]["of"][0]

        for edit in (
            lambda p: p["features"].remove("requirements"),
            lambda p: action(p).update(requirements=[]),
            lambda p: action(p).update(satisfy=[]),
            lambda p: either(p).update(op="most"),
            lambda p: either(p).update(of=either(p)["of"][:1]),
            lambda p: either(p).update(extra=1),
            lambda p: leaf(p).update(age="0"),
            lambda p: leaf(p).update(issuer="purchase.core.Shop"),
            lambda p: leaf(p).update(fact="purchase.Nobody"),
            lambda p: leaf(p).update(key="t.subject"),
            lambda p: leaf(p).update(id=ID),
            lambda p: leaf(p).pop("age"),
        ):
            bundle = y.decode(y.canonical(policy.bundle))
            edit(bundle["semantic"])
            with self.assertRaises(ValueError):
                y.evaluate((bundle, policy.exports), snapshot)

    def test_contract_consent_covers_the_group(self):
        source = contract()
        old = self.policy(source)
        snapshot = self.snapshot(old, {"candidates.0.total": "150"})
        yes = old.approval(old.evaluate(snapshot), "Buyer", at=NOW)
        snapshot["approvals"] = [yes]
        self.assertEqual(old.authorize(snapshot)["verdict"], "ALLOW")
        new = self.policy(change(source, ("fresh 5m", "fresh 6m")))
        self.assertEqual(new.authorize(snapshot)["verdict"], "NEEDS_APPROVAL")


def largest():
    """One action that asks for as many facts as it may."""
    needs = " ".join(
        f"either {{ need Current(p.intent) fresh {n}s }} or {{ need Backup(p.intent) fresh {n}s }}"
        for n in range(1, 129)
    )
    return only(needs)


class Elsewhere(Case):
    def test_a_search_cannot_stand_in_for_the_check(self):
        policy = self.policy()
        snapshot = self.snapshot(policy)
        args = trusted_parameters(policy.bundle, policy.exports, snapshot)
        args["snapshot"] |= dict(search=True, candidates=[], evidence=[])
        decision = y.call("authorize", **args)["decision"]
        self.assertEqual(decision["verdict"], "BLOCKED")
        self.assertIn(
            ["purchase.PlaceOrder", "REQUIREMENT_UNCHECKED"], decision["reasons"]
        )

    def test_only_an_action_that_writes_can_satisfy_one(self):
        source = change(
            SOURCE, ("    authority Buy", "    effect { read }\n    authority Buy")
        )
        with self.assertRaises(ValueError):
            build(source)


class Plans(test_plan.Base):
    def test_every_step_is_held_to_its_requirement(self):
        inline = re.search(r"require rateKnown: fresh\(.*\n", test_plan.SOURCE)[0]
        source = change(
            test_plan.SOURCE,
            ("language 2.0", "language 2.1"),
            (inline, "satisfy KnownRate(r)\n"),
            (
                "action BookStay",
                "requirement KnownRate for r: Room { need Rooms(r.trip) fresh 30m }\n\n"
                "action BookStay",
            ),
        )
        policy = y.Policy(test_plan.compiled(source), self.policy.exports)
        self.addCleanup(policy.close)
        plan = Plan(policy, "WholeTrip")
        found = plan.review(self.snapshots())
        self.assertEqual(found["decision"]["verdict"], "NEEDS_APPROVAL")
        groups = [
            s["requirements"][0]["status"]
            for s in found["steps"]
            if "requirements" in s
        ]
        self.assertEqual(groups, ["SATISFIED"])
        without = self.snapshots()
        del without["stay"]["facts"]["Rooms"]
        found = plan.review(without)
        self.assertEqual(found["decision"]["verdict"], "NEEDS_EVIDENCE")
        plan.agree(without, at=self.world.now)
        self.assertIsNone(plan.next())


class Tools(Case):
    def test_the_guide_beside_the_example_is_right_about_mistakes(self):
        guide = (EXAMPLE / "README.md").read_text()
        rows = re.findall(r"^\| `(.*?)` \| `(.*?)` \| `([A-Z_]+)` \|$", guide, re.M)
        self.assertGreater(len(rows), 9)
        for old, new, code in rows:
            with self.subTest(code, new=new):
                self.refused(code, change(SOURCE, (old, new)))

    def test_the_example_passes_its_own_scenarios(self):
        said = json.loads(self.cli("test", EXAMPLE))
        self.assertEqual(said["passed"], said["scenarios"])

    def test_the_formatter_keeps_every_form(self):
        root = self.project()
        path = root / "module.yodel"
        before = path.read_text()
        path.write_text(before.replace("\n    either {\n        ", " either { "))
        digest = build(path.read_text())["semanticDigest"]
        self.cli("fmt", root)
        self.assertEqual(build(path.read_text())["semanticDigest"], digest)
        once = path.read_text()
        self.cli("fmt", root)
        self.assertEqual(path.read_text(), once)

    def test_builders_write_what_the_parser_reads(self):
        made = builder.Requirement(
            "CurrentQuote",
            "p: Offer",
            (
                builder.Either(
                    (
                        (builder.Need("Current", "p.intent", "QuoteLifetime"),),
                        (builder.Need("Backup", "p.intent", "5m"),),
                    )
                ),
            ),
        )
        source = change(SOURCE, (GROUP, made.render() + "\n\n"))
        self.assertEqual(build(source)["semanticDigest"], build()["semanticDigest"])
        with self.assertRaisesRegex(ValueError, "REQUIREMENT_EMPTY"):
            builder.Either((made.needs,)).render()

    def test_removing_one_is_looser(self):
        root = self.project(("    satisfy CurrentQuote(p)\n", ""))
        said = self.cli("diff", self.project(), root)
        self.assertTrue(said.startswith("Looser (1)"), said)

    def test_the_schema_describes_what_is_compiled(self):
        schema = json.loads((y.ROOT / "schemas/ir-2.1.json").read_text())
        for bundle in (build(), build(ApprovalThreshold="125"), build(largest())):
            jsonschema.validate(bundle, schema)
        with y.load(y.ROOT / "examples/purchase") as policy:
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(policy.bundle, schema)
        for edit in (
            lambda p: p["features"].remove("parameters"),
            lambda p: p.pop("parameters"),
            lambda p: p["decls"]["purchase.PlaceOrder"].update(requirements=[]),
        ):
            bundle = build()
            edit(bundle["semantic"])
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(bundle, schema)


if __name__ == "__main__":
    unittest.main()
