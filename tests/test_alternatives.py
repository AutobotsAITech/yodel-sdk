"""Sources that can stand in for each other, and where a rule about one may go."""

import itertools
import json
import re
import unittest

import yodel as y
from yodel.facts import current, explain, refreshes
from yodel.plan import Plan
from yodel.snapshot import trusted_parameters
import test_plan
from sources import EXAMPLE, FIRST, RULE, SECOND, SOURCE, Case, build, change, contract

SWAPPED = change(SOURCE, (f"{FIRST} or {SECOND}", f"{SECOND} or {FIRST}"))
AGED = change(
    SOURCE,
    ("Offer from Catalog\n", "Offer from Catalog fresh QuoteLifetime\n"),
    ("Offer from BackupCatalog\n", "Offer from BackupCatalog fresh 5m\n"),
    (f"{FIRST} or {SECOND}", "p == Current(p.intent) or p == Backup(p.intent)"),
)
NOW = "2027-01-04T18:00:00.000Z"
OLD = "2027-01-04T17:00:00.000Z"
OPEN = dict.fromkeys(("MISSING", "STALE", "EXPIRED", "FUTURE"), "REFRESH")
OPEN |= {"NO_ROW": "REPLAN"}
FAULTS = {"ISSUER", "CONFLICTED"}


class Sources(Case):
    def seen(self, policy, state, name):
        """What one catalog said, in the state that a test asks for."""
        row = self.snapshot(policy)["candidates"][0]
        fact = policy.fact(name, [row], at=NOW)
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

    def every(self, policy, check, states=("CURRENT", *OPEN, *sorted(FAULTS))):
        for a, b in itertools.product(states, states):
            with self.subTest(Current=a, Backup=b):
                states_ = dict(Current=a, Backup=b)
                result = self.judge(policy, **states_)
                seen = {
                    f["fact"].split(".")[1]: f["action"]
                    for f in result.get("facts", [])
                }
                check(states_, result, seen, result["decision"]["verdict"])


class Alternatives(Sources):
    def test_every_pair_of_answers(self):
        def check(states, result, seen, verdict):
            bad = {k for k, v in states.items() if v in FAULTS}
            if bad:
                # However good the other one is.
                self.assertEqual(verdict, "BLOCKED")
                asked = {k: v for k, v in seen.items() if v}
                self.assertEqual(asked, dict.fromkeys(bad, "INVESTIGATE"))
                self.assertNotIn("Refresh", explain(result))
                self.assertFalse(current(result))
            elif "CURRENT" in states.values():
                self.assertEqual(verdict, "ALLOW")
                (used,) = seen
                self.assertEqual(states[used], "CURRENT")
                self.assertEqual(refreshes(result), [])
                self.assertTrue(current(result))
            else:
                self.assertEqual(verdict, "NEEDS_EVIDENCE")
                self.assertEqual(seen, {k: OPEN[v] for k, v in states.items()})
                self.assertIsNone(result["selected"])

        for source in (SOURCE, SWAPPED):
            self.every(self.policy(source), check)

    def test_the_facts_own_age_leaves_the_other_source_alone(self):
        written, own = self.policy(), self.policy(AGED)
        expected = {}
        self.every(
            written,
            lambda states, r, seen, verdict: expected.update(
                {tuple(states.values()): verdict}
            ),
        )
        self.every(
            own,
            lambda states, r, seen, verdict: self.assertEqual(
                verdict, expected[tuple(states.values())]
            ),
        )

    def test_a_faulty_source_blocks_without_an_alternative(self):
        for rule in (
            "require fresh(Current(p.intent), 15m)",
            "require p == Current(p.intent)",
        ):
            policy = self.policy(change(SOURCE, (RULE, rule)))
            for fault in FAULTS:
                with self.subTest(rule, fault=fault):
                    result = self.judge(policy, Current=fault)
                    self.assertEqual(result["decision"]["verdict"], "BLOCKED")
            missing = self.judge(policy, Current="MISSING")
            self.assertEqual(missing["decision"]["verdict"], "NEEDS_EVIDENCE")

    def test_the_whole_snapshot_has_to_be_trusted(self):
        self.assertEqual(self.verdict(self.policy(), trusted=False), "BLOCKED")

    def test_order_of_observations_changes_nothing(self):
        policy = self.policy()
        facts = [
            *self.seen(policy, "STALE", "Current"),
            *self.seen(policy, "CURRENT", "Current"),
        ]
        answers = [
            policy.evaluate(self.snapshot(policy, facts=dict(Current=list(seen))))
            for seen in itertools.permutations(facts)
        ]
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(answers[0]["decision"]["verdict"], "ALLOW")

    def test_exact_ends(self):
        for source in (SOURCE, AGED):
            policy = self.policy(source)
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

    def test_a_source_that_is_needed_twice(self):
        rule = f"require {SECOND} and ({FIRST} or fresh(Backup(p.intent), 1m))"
        policy = self.policy(change(SOURCE, (RULE, rule)))
        result = self.judge(policy, Current="CURRENT", Backup="STALE")
        self.assertEqual(result["decision"]["verdict"], "NEEDS_EVIDENCE")
        self.assertEqual([name for name, _ in refreshes(result)], ["Backup"])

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
        snapshot["approvals"] = [policy.approval(result, "Buyer", at=NOW)]
        self.assertEqual(policy.authorize(snapshot)["verdict"], "ALLOW")
        later = "2027-01-04T18:16:00.000Z"
        snapshot |= dict(instant=later, cutoff=later)
        result = policy.evaluate(snapshot)
        self.assertEqual(result["decision"]["verdict"], "NEEDS_EVIDENCE")

    def test_a_search_cannot_stand_in_for_the_check(self):
        policy = self.policy()
        args = trusted_parameters(
            policy.bundle, policy.exports, self.snapshot(policy, facts={})
        )
        args["snapshot"] |= dict(search=True, candidates=[], evidence=[])
        decision = y.call("authorize", **args)["decision"]
        self.assertEqual(decision["verdict"], "BLOCKED")
        self.assertIn(["purchase.PlaceOrder", "SEARCH_UNCHECKED"], decision["reasons"])

    def test_contract_consent_covers_the_rule(self):
        source = contract()
        old = self.policy(source)
        snapshot = self.snapshot(old, {"candidates.0.total": "150"})
        snapshot["approvals"] = [old.approval(old.evaluate(snapshot), "Buyer", at=NOW)]
        self.assertEqual(old.authorize(snapshot)["verdict"], "ALLOW")
        new = self.policy(change(source, ("5m)", "6m)")))
        self.assertEqual(new.authorize(snapshot)["verdict"], "NEEDS_APPROVAL")


class Places(Sources):
    """A rule decides the same in the goal, in `allow` and in the action."""

    def policies(self, rule):
        bare = change(SOURCE, (f"    {RULE}\n", ""))
        allow = "require p.intent == t.subject\n"
        return dict(
            action=self.policy(change(SOURCE, (RULE, rule))),
            allow=self.policy(change(bare, (allow, f"{allow}        {rule}\n"))),
        )

    def two(self, policy):
        """A preferred offer that isn't in the catalog, and a second one that is."""
        snapshot = self.snapshot(policy)
        good = dict(snapshot["candidates"][0], delivery="345600000")
        moved = dict(good, id="B", total="80", delivery="3600000")
        snapshot["candidates"] = [moved, good]
        snapshot["evidence"] = [y.digest(c) for c in snapshot["candidates"]]
        for name in snapshot["facts"]:
            snapshot["facts"][name] = policy.fact(name, [good], at=NOW)
        return snapshot

    def test_the_first_proposal_that_passes_every_rule_wins(self):
        for place, policy in self.policies(RULE).items():
            with self.subTest(place):
                result = policy.evaluate(self.two(policy))
                self.assertEqual(result["decision"]["verdict"], "ALLOW")
                self.assertEqual(result["selected"]["delivery"], "345600000")

    def test_one_proposal_gets_the_same_verdict(self):
        states = ("CURRENT", "MISSING", "STALE", "NO_ROW", "ISSUER")
        action, allow = self.policies(RULE).values()
        for a, b in itertools.product(states, states):
            with self.subTest(Current=a, Backup=b):
                verdicts = {
                    self.judge(p, Current=a, Backup=b)["decision"]["verdict"]
                    for p in (action, allow)
                }
                self.assertEqual(len(verdicts), 1, verdicts)

    def test_a_receipt_does_not_need_a_fresh_price(self):
        for place, policy in self.policies(RULE).items():
            for facts in ("STALE", "MISSING"):
                with self.subTest(place, facts=facts):
                    snapshot = self.snapshot(policy)
                    order = snapshot["candidates"][0]
                    snapshot |= dict(
                        facts={
                            k: self.seen(policy, facts, k)
                            for k in ("Current", "Backup")
                        },
                        issuer="purchase.core.Shop",
                        observed=NOW,
                        receipt=dict(
                            operation="op-1",
                            intent=order["intent"],
                            item=order["item"],
                            accepted=True,
                            charged=order["total"],
                        ),
                    )
                    snapshot["history"]["verified"] = True
                    checked = policy.verify(snapshot)
                    said = [c for _, c in checked["decision"]["reasons"]]
                    self.assertNotIn("STALE", said)


class Plans(test_plan.Base):
    def test_every_step_is_held_to_its_sources(self):
        plan = Plan(self.policy, "WholeTrip")
        found = plan.review(self.snapshots())
        self.assertEqual(found["decision"]["verdict"], "NEEDS_APPROVAL")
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
        self.assertGreater(len(rows), 5)
        for old, new, code in rows:
            with self.subTest(code, new=new):
                self.refused(code, change(SOURCE, (old, new)))

    def test_the_example_passes_its_own_scenarios(self):
        said = json.loads(self.cli("test", EXAMPLE))
        self.assertEqual(said["passed"], said["scenarios"])

    def test_the_same_rule_in_place_has_the_same_digest(self):
        inline = change(SOURCE, (RULE, f"require {FIRST} or {SECOND}"))
        self.assertEqual(build(inline)["semanticDigest"], build()["semanticDigest"])

    def test_a_review_says_which_way_it_moved(self):
        for edit, effect in [
            ((f"    {RULE}\n", ""), "Looser (1)"),
            (("Offer from Catalog\n", "Offer from Catalog fresh 5m\n"), "Tighter (1)"),
        ]:
            with self.subTest(edit):
                said = self.cli("diff", self.project(), self.project(edit))
                self.assertTrue(said.startswith(effect), said)


if __name__ == "__main__":
    unittest.main()
