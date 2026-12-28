"""Exercise the real parser, IR feature negotiation, evaluator and Python API."""

import json
import unittest

import jsonschema

import yodel as y
from yodel import review
from yodel.builder import Approval, Decision
from yodel.policy import sources
from yodel.summary import summary
from yodel.runner import STEPS

PROJECT = y.ROOT / "examples/purchase"
ORDER = sources(PROJECT)
NOW = "2027-01-04T18:00:00.000Z"
RULE = "purchase.PlaceOrder.large"
QUORUM = (
    "approval large: Buyer when p.total > $100 { "
    "quorum 2 distinct people exclude principal, actor expires 30m }"
)
CAP = "restrict Org for PlaceOrder as x: Offer { require cap: x.total <= $150 }"


def deployment(source=CAP):
    files = {"org.yodel": source}
    return y.Restrictions(files, y.digest([ORDER["exports"], files]))


def compile_order(approval=QUORUM, **more):
    text = ORDER["source"].replace(
        "approval Buyer when p.total > $100 { expires 30m }", approval
    )
    return y.call("compile", **(ORDER | dict(source=text) | more))


def snapshot(policy, total="120"):
    base = json.loads((PROJECT / "cases.json").read_text())["base"]
    base["candidates"][0]["total"] = total
    fact = policy.fact("Current", base["candidates"], at=NOW)
    return policy.snapshot(**base, facts=dict(Current=fact), usage=policy.usage())


def ir_schema():
    return jsonschema.Draft202012Validator(
        json.loads((y.ROOT / "schemas/ir-2.1.json").read_text())
    )


class Authoring(unittest.TestCase):
    def test_schema_requires_a_named_bounded_quorum_and_known_exclusions(self):
        validator = ir_schema()
        approval = validator.evolve(schema=validator.schema["$defs"]["Approval"])
        rule = dict(
            role="purchase.Buyer",
            name="large",
            bind=[],
            uses="1",
            when=["Bool", "lit", True],
            expires=["Duration", "lit", "1800000"],
            quorum="2",
            exclude=["actor"],
        )
        for count in ("1", "9", "10", "99", "100", "199", "200", "250", "256"):
            approval.validate(rule | dict(quorum=count))
        for change in [
            dict(quorum="257"),
            dict(quorum="0"),
            dict(quorum=2),
            dict(quorum="01"),
            dict(exclude=["actor", "actor"]),
            dict(exclude=["unknown"]),
        ]:
            self.assertFalse(approval.is_valid(rule | change))
        for missing in ("name", "quorum", "exclude"):
            self.assertFalse(
                approval.is_valid({k: v for k, v in rule.items() if k != missing})
            )

    def test_render_threshold_and_unique(self):
        result = Approval(
            "Buyer",
            "30m",
            "p.total > $100",
            name="large",
            quorum=2,
            exclude=("principal", "actor"),
        ).render()
        self.assertEqual(result, QUORUM)
        self.assertIn(
            " unique {", Decision("Next", "s: State", (), unique=True).render()
        )
        for n in (False, 0, 257, -1):
            with self.assertRaisesRegex(ValueError, "QUORUM"):
                Approval("Buyer", "1m", name="a", quorum=n).render()

    def test_named_rules_validate_exclusions(self):
        with self.assertRaisesRegex(ValueError, "APPROVAL_NAME"):
            Approval("Buyer", "1m", quorum=1).render()
        with self.assertRaisesRegex(ValueError, "APPROVAL_EXCLUDE"):
            Approval("Buyer", "1m", name="a", exclude=("actor", "actor")).render()

    def test_role_answers_keep_original_shape_and_identity_is_all_or_none(self):
        bundle = dict(semanticDigest="test", semantic={}, checks=[])
        with y.Policy(bundle, ORDER["exports"]) as policy:
            result = dict(fingerprint="t", reviewers={RULE: {}})
            args = dict(at=NOW, person="bob", rule=RULE, answer_id="q1")
            legacy = policy.approval(result, "Buyer", at=NOW)
            self.assertEqual(len(legacy), 6)
            self.assertEqual(
                policy.approval(result, "Buyer", **args),
                legacy | dict(person="bob", rule=RULE, answerId="q1"),
            )
            for bad in [
                dict(person=" "),
                dict(rule="missing"),
                dict(answer_id=None),
                dict(person=True),
            ]:
                with self.assertRaisesRegex(ValueError, "APPROVAL"):
                    policy.approval(result, "Buyer", **(args | bad))

    def test_review_reports_direction_and_mixed_changes(self):
        side = review.Side(
            dict(semantic=dict(decls={"purchase.G": {"kind": "goal"}}), sourceMap={}),
            "",
            ORDER["exports"],
        )
        old = dict(
            role="Buyer",
            name="large",
            when=[],
            bind=[],
            expires=[],
            quorum="2",
            exclude=["principal"],
        )
        for change, expected in [
            (dict(quorum="3"), review.TIGHTER),
            (dict(quorum="1"), review.LOOSER),
            (dict(exclude=[]), review.LOOSER),
            (dict(exclude=["principal", "actor"]), review.TIGHTER),
            (dict(exclude=["actor"]), review.UNCLEAR),
            (dict(quorum="3", exclude=[]), review.UNCLEAR),
        ]:
            report = review.Review(side, side)
            report.approvals("purchase.PlaceOrder", [old], [old | change])
            self.assertEqual(report.rows[0]["effect"], expected)
            self.assertEqual(report.rows[0]["rule"], RULE)

    def test_profile_only_changes_appear_in_review(self):
        def side(features):
            semantic = dict(
                decls={"purchase.G": dict(kind="goal")}, features=features, graphs={}
            )
            return review.Side(
                dict(semantic=semantic, sourceMap={}), "", ORDER["exports"]
            )

        before, after = side([]), side(["strictArithmetic"])
        (row,) = review.compare(before, after)
        self.assertEqual(row["rule"], "profile.strictArithmetic")
        self.assertEqual(row["effect"], review.TIGHTER)
        self.assertEqual(review.compare(after, before)[0]["effect"], review.LOOSER)

    def test_runner_requires_trusted_callbacks_and_rechecks_generation(self):
        # Only the SDK's host boundary is under test. No evaluation is faked.
        nodes = {key: dict(edges=list(edges), tools=[]) for key, edges in STEPS.items()}
        goal = dict(kind="goal", input=["t", "Request"], subject="t.subject")
        semantic = dict(
            decls={"purchase.G": goal},
            graphs={"purchase.S": dict(nodes=nodes, facts={})},
            features=["identityApprovals", "restrictions"],
        )
        bundle = dict(semanticDigest="current", semantic=semantic, checks=[])
        state = dict(request=dict(subject=dict(tenant="acme")))
        generation = ["current"]

        def directory(person, role, subject):
            allowed = (
                subject["tenant"] == "acme" and role == "Buyer" and person == "bob"
            )
            subject.clear()
            return allowed

        with y.Policy(bundle, ORDER["exports"]) as policy:
            app = y.Application()
            with self.assertRaisesRegex(ValueError, "APPROVAL_IDENTITY"):
                y.Runner(policy, app)
            with self.assertRaisesRegex(ValueError, "RESTRICTIONS_MISSING"):
                y.Runner(policy, app, eligible=directory)
            runner = y.Runner(
                policy, app, eligible=directory, active=lambda: generation[0]
            )
            self.assertTrue(runner._eligible(state, "Buyer", "bob"))
            self.assertFalse(runner._eligible(state, "Seller", "bob"))
            self.assertEqual(state["request"]["subject"], {"tenant": "acme"})
            self.assertTrue(runner._authorized(state))
            generation[0] = "changed"
            with self.assertRaisesRegex(ValueError, "RESTRICTION_CHANGED"):
                runner._authorized(state)

    def test_missing_modified_or_replaced_restrictions(self):
        config = deployment()
        self.assertEqual(config.checked(ORDER), config.files)
        with self.assertRaisesRegex(ValueError, "MISMATCH"):
            config.checked(ORDER | dict(exports={}))
        config.files["org.yodel"] = CAP.replace("150", "300")
        with self.assertRaisesRegex(ValueError, "MISMATCH"):
            config.checked(ORDER)
        config.files.clear()
        with self.assertRaisesRegex(ValueError, "MISMATCH"):
            config.checked(ORDER)


class Identity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = y.Policy(compile_order(), ORDER["exports"])
        cls.addClassCleanup(cls.policy.close)

    def setUp(self):
        self.snap = snapshot(self.policy)
        self.result = self.policy.evaluate(self.snap)

    def vote(self, person, key=None, **changes):
        return (
            self.policy.approval(
                self.result,
                "Buyer",
                at=NOW,
                rule=RULE,
                person=person,
                answer_id=key or person,
            )
            | changes
        )

    def decide(self, *rows):
        return self.policy.evaluate(dict(self.snap, approvals=list(rows)))

    def test_threshold_and_excluded_reviewer(self):
        self.assertEqual(self.result["reviewers"][RULE]["remaining"], 2)
        self.assertEqual(
            self.policy.authorize(snapshot(self.policy, "100"))["verdict"], "ALLOW"
        )
        a = self.vote("bob")
        for b in [
            self.vote("bob", "alias"),
            self.vote("ana"),
            self.vote("dave", used=True),
        ]:
            self.assertEqual(self.decide(a, b)["reviewers"][RULE]["remaining"], 1)
        yes = self.decide(self.vote("dave"), a)
        self.assertEqual(yes["decision"]["verdict"], "ALLOW")
        self.assertEqual(yes["reviewers"][RULE]["answerIds"], ["bob", "dave"])

    def test_delegated_actor_cannot_answer_or_transfer_existing_votes(self):
        grant = dict(
            grantor="ana",
            grantee="bob",
            tenant="acme",
            subject=self.snap["subject"],
            actions=["purchase.PlaceOrder"],
            expires=self.snap["deadline"],
            revoked=False,
        )
        original = [self.vote("chris"), self.vote("dana")]
        self.snap.update(actor="bob", delegation=[grant])
        self.result = self.decide(*original)
        self.assertEqual(self.result["reviewers"][RULE]["remaining"], 2)
        seen = self.decide(self.vote("bob"), self.vote("dana"))
        self.assertEqual(seen["reviewers"][RULE]["remaining"], 1)
        self.assertEqual(
            self.decide(self.vote("chris"), self.vote("dana"))["decision"]["verdict"],
            "ALLOW",
        )

    def test_legacy_plan_answer_cannot_supply_a_person(self):
        plain = self.policy.approval(self.result, "Buyer", at=NOW)
        self.assertEqual(self.decide(plain, plain)["reviewers"][RULE]["remaining"], 2)

    def test_all_terms_and_time_checks_still_apply(self):
        for change in [
            dict(fingerprint="old"),
            dict(revoked=True),
            dict(rule="different"),
            dict(issued="2027-01-04T17:30:00.000Z"),
            dict(issued="2027-01-04T18:00:00.001Z"),
        ]:
            result = self.decide(self.vote("bob"), self.vote("chris", **change))
            self.assertEqual(result["decision"]["verdict"], "NEEDS_APPROVAL")
        yes = [self.vote("bob"), self.vote("chris")]
        changed = snapshot(self.policy, "120.01")
        changed["approvals"] = yes
        self.assertEqual(self.policy.authorize(changed)["verdict"], "NEEDS_APPROVAL")
        veto = self.vote("dave", declined=True)
        self.assertEqual(self.decide(*yes, veto)["decision"]["verdict"], "DENY")

    def test_invalid_identity_and_duplicate_answer_ids(self):
        with self.assertRaisesRegex(ValueError, "APPROVAL"):
            self.decide(self.vote("bob"), self.vote("chris", "bob"))
        with self.assertRaisesRegex(ValueError, "APPROVAL"):
            self.decide(self.vote(" "))

    def test_bad_thresholds_and_unknown_exclusions(self):
        for bad in [
            QUORUM.replace("large: ", ""),
            QUORUM.replace("2", "0"),
            QUORUM.replace("2", "257"),
            QUORUM.replace("actor", "other"),
            QUORUM.replace("actor", "principal"),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compile_order(bad)


class Enforcement(unittest.TestCase):
    def test_new_features_are_interoperable_with_the_published_schema(self):
        source = (
            ORDER["source"].replace(
                "approval Buyer when p.total > $100 { expires 30m }", QUORUM
            )
            + """
decision Size for x: Offer unique {
    when x.quantity == 1 => Single
    otherwise => Other
}
"""
        )
        bundle = compile_order(
            source=source, strictArithmetic=True, restrictions=deployment().files
        )
        self.assertTrue(
            {"identityApprovals", "uniqueDecisions", "strictArithmetic", "restrictions"}
            <= set(bundle["semantic"]["features"])
        )
        ir_schema().validate(bundle)
        for feature in ("identityApprovals", "uniqueDecisions"):
            program = dict(bundle["semantic"])
            program["features"] = [key for key in program["features"] if key != feature]
            with y.Policy(bundle | dict(semantic=program), ORDER["exports"]) as policy:
                with self.assertRaisesRegex(ValueError, "PROGRAM_FEATURE"):
                    policy.evaluate(snapshot(policy))

    def test_deployment_before_ranking_and_no_extra_authority(self):
        with y.load(PROJECT, restrictions=deployment()) as policy:
            snap = snapshot(policy, "151")
            high = snap["candidates"][0]
            low = dict(high, id="B", total="90", delivery="432000000")
            snap["candidates"].append(low)
            snap["facts"]["Current"]["rows"].append(low)
            self.assertEqual(policy.evaluate(snap)["selected"], low)
            self.assertEqual(policy.selection_report(snap)["eligible"], [1])
            for price, verdict in [("150", "NEEDS_APPROVAL"), ("150.01", "DENY")]:
                decision = policy.authorize(snapshot(policy, price))
                self.assertEqual(decision["verdict"], verdict)
        self.assertIn("x.total <= $150", summary(PROJECT, restrictions=deployment()))

    def test_restrictions_cannot_grant_or_alias_a_wrong_type(self):
        for bad in [
            CAP.replace("Offer", "Request"),
            CAP.replace("PlaceOrder", "Elsewhere"),
            CAP.replace("require", "allow"),
            CAP.replace("cap: ", ""),
            CAP.replace("x.total", "Current(x.intent).total"),
            CAP.replace("x.total", "x.missing"),
            CAP + " allow PlaceOrder",
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                y.load(PROJECT, restrictions=deployment(bad))

    def test_consent_invalidated_by_new_restriction(self):
        with y.load(PROJECT) as old, y.load(PROJECT, restrictions=deployment()) as new:
            snap = snapshot(old)
            snap["approvals"] = [old.approval(old.evaluate(snap), "Buyer", at=NOW)]
            self.assertEqual(old.authorize(snap)["verdict"], "ALLOW")
            self.assertEqual(new.authorize(snap)["verdict"], "NEEDS_APPROVAL")

    def test_strict_profile_and_legacy_truth_table(self):
        source = ORDER["source"].replace(
            "require p.quantity == 1",
            "require p.quantity == 1 or p.quantity + 9223372036854775807 > 0",
        )
        for flag, verdict in [(False, "ALLOW"), (True, "BLOCKED")]:
            bundle = compile_order(source=source, strictArithmetic=flag)
            with y.Policy(bundle, ORDER["exports"]) as policy:
                self.assertEqual(
                    policy.authorize(snapshot(policy, "80"))["verdict"], verdict
                )
        self.assertEqual(len(review.truth_table().splitlines()), 38)

    def test_unique_decision_rejects_even_equal_outcomes(self):
        table = """
decision Choose for x: Offer unique {
    when x.quantity == 1 => Buy
    when x.quantity >= 1 => Buy
    otherwise => Stop
}
"""
        with self.assertRaisesRegex(ValueError, "DECISION_OVERLAP"):
            compile_order(source=ORDER["source"] + table)
        bundle = compile_order(source=ORDER["source"] + table.replace(">=", ">"))
        self.assertIn("uniqueDecisions", bundle["semantic"]["features"])
