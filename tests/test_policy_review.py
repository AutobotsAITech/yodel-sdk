"""Regressions for purchase authoring, authority, information flow and ranking."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import yodel as y
from yodel import cases, describe, policy
from yodel.brief import brief, marked
from yodel.snapshot import provider_payload
from yodel.summary import expand, summary
from test_runner import Desk, ref

PURCHASE = y.ROOT / "examples/purchase"
SIMPLE = PURCHASE / "simple.yodel"


def cli(*args, cwd=None):
    return subprocess.run(
        [y.ROOT / "yodel", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout


def grant(who, to, subject, action="purchase.PlaceOrder"):
    return dict(
        grantor=who,
        grantee=to,
        subject=subject,
        tenant=subject["tenant"],
        actions=[action],
        expires="2027-04-01T00:00:00.000Z",
        revoked=False,
    )


class Purchase(unittest.TestCase):
    def setUp(self):
        self.p = self.enterContext(y.load(SIMPLE))
        self.base = json.loads((PURCHASE / "cases.json").read_text())["base"]
        self.snap = cases.prepare(self.p, self.base, [])

    def test_expansion_and_review(self):
        plain = expand(SIMPLE)
        given = policy.sources(SIMPLE)
        result = y.call("compile", **dict(given, source=plain))
        self.assertEqual(result, self.p.bundle)
        handwritten = policy.sources(PURCHASE)
        authored = (
            handwritten["source"]
            .replace("for t:", "for request:")
            .replace(" t.", " request.")
        )
        other = y.call("compile", **dict(handwritten, source=authored))
        self.assertEqual(result["semanticDigest"], other["semanticDigest"])
        self.assertNotIn("SingleItemPurchase", plain)
        self.assertEqual(cli("expand", SIMPLE).strip(), plain.strip())
        report = cli("review", SIMPLE)
        for text in (
            "up to $100",
            "exceed $300",
            "15m",
            "30m",
            "24h",
            "item, quantity",
            "Model fields on Offer · none",
            "reconcile",
            "e.charged == p.total",
            "approval Buyer",
            "does not independently prove quantity",
            "Break ties by total then id",
            "cases.json #3 NEEDS_APPROVAL",
            "expanded:",
        ):
            self.assertIn(text, report)
        self.assertEqual(summary(SIMPLE), report.strip())
        self.assertFalse(self.p.warnings)

    def test_starter_and_threshold_boundaries(self):
        with tempfile.TemporaryDirectory() as folder:
            cli("init", "store", "--template", "simple", cwd=folder)
            root = Path(folder) / "store"
            cli("check", "--strict", cwd=root)
            self.assertEqual(json.loads(cli("test", cwd=root))["passed"], 8)
            src = root / "module.yodel"
            src.write_text(src.read_text().replace("$100", "$85"))
            self.assertIn("above $85", cli("review", cwd=root))
            self.assertIn("p.total > $85", cli("expand", cwd=root))
            with y.load(root) as p:
                snap = cases.prepare(p, self.base, [])
                self.assertEqual(p.authorize(snap)["verdict"], "NEEDS_APPROVAL")

    def test_template_rejects_unrecognized_or_unsafe_inputs(self):
        given = policy.sources(SIMPLE)
        for old, new in [
            ("version 1", "version 2"),
            ("$300", "$50"),
            ("$100", "$-1"),
            ("$100", "100"),
            ("3d", "0d"),
            ("request.item", "other.item"),
            ("above", "below"),
            ("Buyer", "Unknown"),
        ]:
            with self.subTest(new=new), self.assertRaises(ValueError):
                y.call(
                    "compile", **dict(given, source=given["source"].replace(old, new))
                )
        ex = given["exports"]
        ex["connectors"]["Shop"]["permittedFields"].append("delivery")
        given["lock"][ex["module"]]["semanticDigest"] = y.digest(ex)
        with self.assertRaisesRegex(ValueError, "PURCHASE_MANIFEST"):
            y.call("compile", **given)

    def test_rank_only_affordable_offers(self):
        offer = self.base["candidates"][0]
        fast = dict(offer, total="90", id="fast")
        slow = dict(offer, total="70", delivery="432000000", id="slow")
        for order in [[fast, slow], [slow, fast]]:
            for spend, chosen in [
                ("210", "fast"),
                ("220", "slow"),
                ("230", "slow"),
                ("230.01", None),
            ]:
                snap = cases.prepare(
                    self.p,
                    dict(self.base, candidates=order),
                    [(["usage", "spend"], spend)],
                )
                result = self.p.evaluate(snap)
                self.assertEqual((result["selected"] or {}).get("id"), chosen)
                self.assertEqual(
                    result["decision"]["verdict"],
                    "ALLOW" if chosen else "BUDGET_EXHAUSTED",
                )
        self.assertEqual(
            self.p.authorize(dict(self.snap, usage={}))["verdict"], "NEEDS_EVIDENCE"
        )

    def test_assess_reports_approval_and_budget_without_disclosing_values(self):
        offer = self.base["candidates"][0]
        offers = [
            dict(offer, id="dear", total="125"),
            dict(offer, id="ask", total="110"),
            dict(offer, id="slow", total="70", delivery="432000000"),
        ]
        snap = cases.prepare(
            self.p, dict(self.base, candidates=offers), [(["usage", "spend"], "180")]
        )
        report = self.p.assess(snap)
        self.assertEqual(
            [r["verdict"] for r in report["candidates"]],
            ["BUDGET_EXHAUSTED", "NEEDS_APPROVAL", "ALLOW"],
        )
        self.assertEqual(
            report["ranking"],
            [dict(index=1, preferences=[True]), dict(index=2, preferences=[False])],
        )
        self.assertEqual(report["tieBreak"], ["total", "id"])
        self.assertNotIn("kettle", str(report))
        snap["facts"]["Current"]["issuer"] = "Other"
        blocked = self.p.assess(snap)
        self.assertFalse(blocked["ranking"])
        self.assertTrue(
            all(row["verdict"] == "BLOCKED" for row in blocked["candidates"])
        )

    def test_shared_budget_exhaustion_prevents_approval_and_ranking(self):
        offer = self.base["candidates"][0]
        offers = [dict(offer, total="110"), dict(offer, id="B", total="120")]
        snap = cases.prepare(self.p, dict(self.base, candidates=offers), [])
        self.assertEqual(self.p.assess(snap)["verdict"], "NEEDS_APPROVAL")
        for limits in (dict(remaining={"writes": "0"}), dict(exhausted=True)):
            with self.subTest(limits=limits):
                report = self.p.assess(snap | limits)
                self.assertEqual(report["ranking"], [])
                self.assertEqual(report["verdict"], "BUDGET_EXHAUSTED")
                self.assertEqual(
                    [row["verdict"] for row in report["candidates"]],
                    ["BUDGET_EXHAUSTED", "BUDGET_EXHAUSTED"],
                )

    def test_structured_recovery(self):
        for path, value, action, words in [
            (["observed"], "2027-01-04T17:45:00.000Z", "REFRESH", "Look up"),
            (["rows", 0, "total"], "95", "REPLAN", "different proposal"),
            (["issuer"], "Other", "INVESTIGATE", "Stop and investigate"),
        ]:
            snap = cases.prepare(
                self.p, self.base, [(["facts", "Current", *path], value)]
            )
            text = brief(self.p, objective="Buy a kettle", result=self.p.evaluate(snap))
            self.assertEqual(
                text.data["recovery"], [dict(fact="Current", action=action)]
            )
            self.assertIn(words, str(text))
            if action != "REFRESH":
                self.assertNotIn("Look up", str(text))

    def test_model_and_provider_boundaries(self):
        b, ex = self.p.bundle, self.p.exports
        offer = self.base["candidates"][0]
        self.assertEqual(
            json.loads(
                cli("describe", PURCHASE, "--format", "model", "--record", "Offer")
            )["Offer"]["properties"],
            {},
        )
        self.assertEqual(marked(self.p, "Offer")[0], {})
        self.assertEqual(describe.model_view(b, ex, "Offer", offer, tenant="acme"), {})
        self.assertEqual(
            provider_payload(b, ex, "purchase.PlaceOrder", offer, tenant="acme"),
            dict(item="kettle", quantity="1"),
        )
        with self.assertRaises(ValueError):
            provider_payload(
                b, ex, "purchase.PlaceOrder", dict(offer, private=True), tenant="acme"
            )
        extended = deepcopy(ex)
        extended["records"]["Offer"]["nested"] = "Optional<List<Order>>"
        row = dict(
            operation="secret",
            intent=offer["intent"],
            item="toy",
            charged="1",
            accepted=True,
        )
        value = dict(offer, nested=[row])
        labels = describe.model_fields(Offer=["nested"], Order=["item"])
        self.assertEqual(
            describe.model_view(labels, extended, "Offer", value, tenant="acme"),
            {"nested": [{"item": "toy"}]},
        )
        extended["connectors"]["Shop"]["permittedFields"] = ["nested"]
        with self.assertRaisesRegex(ValueError, "FIELD_DISCLOSURE"):
            provider_payload(b, extended, "purchase.PlaceOrder", value, tenant="acme")

    def test_recipient_views_are_separate_and_default_closed(self):
        given = policy.sources(PURCHASE)
        given["source"] += """
record Offer {
    item uses [approval, policy, disclosure, reviewer, export]
    id uses [approval, log]
}
"""
        b = y.call("compile", **given)

        def view(audience):
            return describe.record_view(
                b,
                self.p.exports,
                "Offer",
                self.base["candidates"][0],
                tenant="acme",
                audience=audience,
            )

        self.assertEqual(view("model"), {})
        self.assertEqual(view("reviewer"), {"item": "kettle"})
        self.assertEqual(view("export"), {"item": "kettle"})
        self.assertEqual(view("log"), {"id": "A"})
        with self.assertRaisesRegex(ValueError, "AUDIENCE"):
            view("policy")

    def test_activation_requires_trusted_evidence(self):
        providers = set(y.closure(y.directory("dinner"))[0]["issuers"])
        with self.assertRaisesRegex(ValueError, "CONTROL_UNVERIFIED"):
            y.activate("dinner", providers)
        accepted = []

        def check(bundle, row):
            accepted.append((bundle, row["property"]))
            return row["verdict"] == "RUNTIME_CHECK"

        profile = y.activate("dinner", providers, accept_control=check)
        self.assertEqual(
            set(accepted),
            {(profile["bundleDigest"], prop) for prop in ["privacy", "composition"]},
        )
        with self.assertRaisesRegex(ValueError, "CONTROL_MISSING"):
            y.activate(
                "dinner",
                providers,
                required=frozenset(["unknown"]),
                accept_control=check,
            )

    def test_activation_cannot_reuse_evidence_after_projection_change(self):
        providers = set(y.closure(y.directory("dinner"))[0]["issuers"])
        bundle = y.compile("dinner")
        reviewed = y.digest(bundle)

        def accept(current, row):
            return current == reviewed

        self.assertEqual(
            y.activate("dinner", providers, accept_control=accept)["bundleDigest"],
            reviewed,
        )
        fields = bundle["fields"]
        field = next(iter(next(iter(fields.values())).values()))
        field["uses"] = ["model"]
        self.assertNotEqual(y.digest(bundle), reviewed)
        call = y.call
        seen = []

        def changed(op, **args):
            return bundle if op == "compile" else call(op, **args)

        def check(current, row):
            seen.append(current)
            return accept(current, row)

        with (
            patch.object(y, "call", side_effect=changed),
            self.assertRaisesRegex(ValueError, "CONTROL_UNVERIFIED"),
        ):
            y.activate("dinner", providers, accept_control=check)
        self.assertEqual(seen, [y.digest(bundle)])

    def test_grants_can_only_narrow_authority(self):
        a = grant("ana", "desk", self.snap["subject"])
        b = grant("desk", "helper", self.snap["subject"])

        def verdict(chain, actor="helper"):
            return self.p.authorize(dict(self.snap, actor=actor, delegation=chain))[
                "verdict"
            ]

        self.assertEqual(verdict([a, b]), "ALLOW")
        for change in (
            dict(revoked=True),
            dict(actions=[]),
            dict(grantor="other"),
            dict(tenant="other"),
            dict(subject={}),
            dict(extra=True),
            dict(expires=self.snap["instant"]),
            dict(expires="2028-01-01T00:00:00.000Z"),
        ):
            self.assertEqual(verdict([a, dict(b, **change)]), "DENY")
        self.assertEqual(verdict([a, b], "other"), "DENY")
        self.assertEqual(verdict([a, dict(b, grantee="ana")], "ana"), "DENY")
        self.assertEqual(verdict([]), "DENY")
        self.assertEqual(
            self.p.authorize(dict(self.snap, actor="helper"))["verdict"], "DENY"
        )
        self.assertEqual(
            self.p.authorize(dict(self.snap, delegation=[a]))["verdict"], "DENY"
        )

    def test_grant_must_match_the_request_even_for_native_callers(self):
        subject = self.snap["subject"]
        for change in (dict(id="unrelated"), dict(tenant="other")):
            other = dict(subject, **change)
            snapshot = dict(
                self.snap,
                actor="desk",
                subject=other,
                action="purchase.PlaceOrder",
                delegation=[grant("ana", "desk", other)],
            )
            with self.subTest(change=change):
                with self.assertRaisesRegex(ValueError, "SUBJECT"):
                    self.p.authorize(snapshot)
                self.assertFalse(
                    self.p.ask("checkDelegation", snapshot=snapshot)["authorized"]
                )
                for op in ("authorize", "assess", "evaluate"):
                    result = self.p.ask(op, snapshot=snapshot)
                    self.assertEqual(result["decision"]["verdict"], "DENY")
                    self.assertIsNone(result["selected"])

    def test_approval_cannot_move_to_another_delegate(self):
        snap = cases.prepare(self.p, self.base, [(["candidates", 0, "total"], "110")])

        def as_actor(actor):
            return dict(
                snap, actor=actor, delegation=[grant("ana", actor, snap["subject"])]
            )

        approval = self.p.approval(
            self.p.evaluate(as_actor("desk")), "Buyer", at=snap["instant"]
        )
        for who, expected in [("desk", "ALLOW"), ("other", "NEEDS_APPROVAL")]:
            self.assertEqual(
                self.p.authorize(dict(as_actor(who), approvals=[approval]))["verdict"],
                expected,
            )

    def test_sealed_review_preserves_program_and_vector_identity(self):
        given = y.inputs("accounting.ap")
        reviewed = y.call("compile", **given)
        y.require_clean(reviewed)
        given.pop("review")
        bare = y.call("compile", **given)
        self.assertEqual(reviewed["semantic"], bare["semantic"])
        self.assertEqual(reviewed["lockDigest"], bare["lockDigest"])
        old = json.loads(
            (y.directory("accounting.ap") / "vectors/AP03.json").read_text()
        )
        self.assertEqual(reviewed["semanticDigest"], old["program"])
        self.assertIn("accounting.ap.CreateReviewCase", reviewed["unasked"])
        with self.assertRaisesRegex(ValueError, "UNASKED"):
            y.require_clean(bare)

    def test_sealed_answers_are_explanations_only(self):
        given = y.inputs("accounting.ap")
        for edit, error in [
            (dict(uses=["model"]), "REVIEW_SOURCE"),
            (dict(unasked={"accounting.ap.CreateDraftBill": "test"}), "REVIEW_ACTION"),
            (dict(unchecked={"Receipt": {"record": " "}}), "REVIEW_FIELD"),
            (dict(unchecked={"Receipt": {"unknown": "test"}}), "REVIEW_FIELD"),
        ]:
            with self.subTest(edit=edit), self.assertRaisesRegex(ValueError, error):
                y.call("compile", **(given | dict(review=given["review"] | edit)))
        edited = y.call("compile", **(given | dict(source=given["source"] + "\n")))
        with self.assertRaisesRegex(ValueError, "UNREAD"):
            y.require_clean(edited)

    def test_release_gate_blocks_unexplained_write(self):
        given = policy.sources(PURCHASE)
        given["source"] = given["source"].replace(
            "approval Buyer when p.total > $100 { expires 30m }", ""
        )
        with self.assertRaisesRegex(ValueError, "UNASKED"):
            y.require_clean(y.call("compile", **given))


class DelegatedRunner(Desk):
    def setUp(self):
        super().setUp()
        self.request = dict(line=ref("Line", "L1"), customer=ref("Customer", "ana"))
        self.chain = [grant("ana", "desk", self.request["line"], "refunds.IssueRefund")]
        self.runner = self.make(grants=lambda *args: self.chain)

    def test_revoked_before_lookup(self):
        run = self.runner.start(self.request, "a", by="ana", actor="desk")
        self.chain.clear()
        self.shop.look = lambda *args: self.fail("lookup after revocation")
        result = self.go(run)
        self.assertEqual(result.status, "STOPPED")
        self.assertEqual(result.reasons[0]["code"], "NO_AUTHORITY")

    def test_grant_expires_during_final_lookup(self):
        self.chain[0]["expires"] = policy.stamp(self.shop.now + timedelta(seconds=1))
        looks = 0

        def before(what):
            nonlocal looks
            if what == "look":
                looks += 1

        def grants(*args):
            if looks == 2:  # The refresh has just reloaded the order.
                self.shop.now += timedelta(seconds=2)
            return self.chain

        self.shop.before = before
        self.runner = self.make(grants=grants)
        run = self.go(self.runner.start(self.request, "a", by="ana", actor="desk"))
        self.assertEqual(looks, 2)
        self.assertEqual(self.shop.sent, [])
        self.assertEqual(run.status, "STOPPED")
        self.assertEqual(run.reasons[0]["code"], "NO_AUTHORITY")

    def test_revocation_while_waiting_blocks_dispatch(self):
        self.shop.amount = "300"
        run = self.go(self.runner.start(self.request, "a", by="ana", actor="desk"))
        self.assertTrue(run.questions)
        self.assertEqual(run.questions[0].proposal, {})
        self.chain[0]["revoked"] = True
        self.yes(run)
        final = self.go(run)
        self.assertEqual(final.status, "STOPPED")
        self.assertEqual(self.shop.sent, [])

    def test_runner_requires_grants_and_projects_the_send(self):
        with self.assertRaisesRegex(ValueError, "NO_AUTHORITY"):
            self.make().start(self.request, "a", by="ana", actor="desk")
        run = self.go(self.runner.start(self.request, "a", by="ana", actor="desk"))
        self.assertEqual(run.status, "DONE")
        self.assertEqual(set(self.shop.sent[0].payload), {"line", "amount", "payment"})
        with self.assertRaisesRegex(ValueError, "KEY_REUSED"):
            self.runner.start(self.request, "a", by="ana")
