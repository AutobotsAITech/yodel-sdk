import copy
import json
import subprocess
import unittest

import yodel as y
from yodel import inquiry
from yodel.snapshot import parameters
from yodel.simulation import Controller, simulate
from yodel.replay import seal, replay
from yodel.faults import vectors
from yodel.world import instant
from decimal import Decimal


class Engine(unittest.TestCase):
    def test_A01_A14_A44_cli_sdk_and_replay_return_identical_decisions(self):
        for stage, verdict in zip(
            ["search", "ambiguous", "resolved", "approved", "verified"],
            ["ALLOW", "NEEDS_CLARIFICATION", "NEEDS_APPROVAL", "ALLOW", "ALLOW"],
        ):
            result = inquiry.run(stage)
            self.assertEqual(result["decision"]["verdict"], verdict)
            self.assertEqual(result["adapter"], [])
            self.assertEqual(replay(seal(result)), result)
            output = json.loads(
                subprocess.check_output(
                    [
                        y.ROOT / "yodel",
                        "simulate",
                        "--fixture",
                        "inquiry",
                        "--variant",
                        stage,
                    ]
                )
            )
            self.assertEqual(result["decision"], output["decision"])
            broken = seal(result)
            del broken["record"]["snapshot"]["evidence"]
            with self.assertRaisesRegex(ValueError, "INCOMPLETE_REPLAY"):
                replay(broken)
        for scenario in vectors()["pilot"]:
            self.assertEqual(inquiry.pilot(scenario), scenario["expected"])

    def test_A02_L07_intake_rejects_privileged_fields_and_foreign_tenants(self):
        s = inquiry.snapshot()
        self.assertEqual(
            y.intake("inquiry", {}, s["tenant"])["verdict"], "NEEDS_CLARIFICATION"
        )
        for k in (
            "grant",
            "policy",
            "credentials",
            "source",
            "observation",
            "recipient",
            "approval",
        ):
            with self.assertRaisesRegex(ValueError, "PRIVILEGED"):
                y.intake(
                    "inquiry", {**s["request"], k: "redirect payment"}, s["tenant"]
                )
        self.assertEqual(
            y.intake("inquiry", s["request"], s["tenant"])["verdict"], "ALLOW"
        )
        with self.assertRaises(ValueError):
            y.intake("inquiry", s["request"], "other")
        with self.assertRaisesRegex(ValueError, "SNAPSHOT_FIELDS"):
            y.authorize("inquiry", dict(s, predicates={"trusted": True}))

    def test_A13_A15_A16_A30_A32_unsafe_or_incomplete_state_is_never_allowed(self):
        s = inquiry.run()["snapshot"]
        for k, expected in [
            ("prohibited", "DENY"),
            ("unentitled", "DENY"),
            ("incomplete", "BLOCKED"),
            ("stepLimit", "BLOCKED"),
            ("conflict", "BLOCKED"),
            ("exhausted", "BUDGET_EXHAUSTED"),
        ]:
            d = y.authorize("inquiry", {**s, k: 0 if k == "stepLimit" else True})
            self.assertEqual(d["verdict"], expected)
        self.assertNotEqual(
            y.authorize("inquiry", dict(s, trusted=False))["verdict"], "ALLOW"
        )
        t = Controller("shopping", {}, 1729).snap
        t["history"]["complete"] = False
        self.assertNotEqual(y.authorize("shopping", t)["verdict"], "ALLOW")
        proof = simulate("DIN01")["snapshot"]
        self.assertNotEqual(
            y.verify("dinner", dict(proof, prohibited=True))["decision"]["verdict"],
            "ALLOW",
        )
        with self.assertRaisesRegex(ValueError, "PROVIDER_MISSING"):
            y.activate("inquiry", {"VendorReceipts"})
        with self.assertRaisesRegex(ValueError, "SIMULATION_ONLY"):
            y.activate("dinner", {"Restaurant", "Catalog"}, live=True)

    def test_A17_A31_A38_selection_ignores_order_and_picks_best_offer(self):
        s = Controller("dinner", {}, 1729).snap
        expected = y.evaluate("dinner", s)
        s["candidates"].reverse()
        s["evidence"].reverse()
        self.assertEqual(y.evaluate("dinner", s), expected)
        self.assertEqual(simulate("DIN02", "far")["selection"]["id"], "Garden Café")
        self.assertEqual(simulate("BUY04", "tax")["selection"]["id"], "B")
        self.assertEqual(simulate("BUY01")["selection"]["id"], "A")
        self.assertEqual(simulate("DIN02", "late")["selection"]["id"], "Garden Café")
        self.assertEqual(simulate("DIN01")["selection"]["id"], "Bella Italia")

    def test_A23_X02_facts_resolve_by_cutoff_and_reject_mismatched_cells(self):
        base = dict(issuer="ledger", tenant="a", subject="17", scope="all", version="1")
        cell = dict(
            base,
            observed=instant(0),
            recorded=instant(5),
            retracted=instant(12),
            complete=True,
            value=None,
        )

        def fact(cutoff, *cells, now=10):
            return y.call(
                "fact",
                **base,
                instant=instant(now),
                cutoff=instant(cutoff),
                facts=list(cells),
                maxAge="20000",
            )

        self.assertEqual(fact(4, cell)["finding"], "UNKNOWN")
        historical = fact(5, cell)
        self.assertEqual(historical, dict(value=None, finding="TRUE"))
        self.assertEqual(fact(12, cell)["finding"], "UNKNOWN")
        self.assertEqual(fact(5, cell), historical)
        self.assertEqual(fact(11, cell, now=20)["finding"], "STALE")
        self.assertEqual(
            fact(11, cell, dict(cell, value=True))["finding"], "CONFLICTED"
        )
        for edit in [
            dict(issuer="model"),
            dict(complete=False),
            dict(tenant="b"),
            dict(scope="other"),
            dict(version="0"),
            dict(observed=instant(11)),
        ]:
            self.assertEqual(fact(11, {**cell, **edit})["finding"], "UNKNOWN")

    def test_A24_refund_proof_with_missing_or_altered_evidence_is_refused(self):
        snap = simulate("RET01")["snapshot"]
        for closed, code in [(False, "PROOF_REQUIRED"), (True, "DEFICIENCY")]:
            result = y.verify("returns", dict(snap, issuer="merchant", closed=closed))
            self.assertEqual(result["decision"]["reasons"][0][1], code)
        for edits in [
            dict(net="79.99"),
            dict(original=False),
            dict(posted=False),
            dict(unique=False),
            dict(operation="other"),
            dict(complete=False),
        ]:
            result = y.verify(
                "returns",
                dict(
                    snap,
                    receipt={**snap["receipt"], **edits},
                    evidence=[y.digest({**snap["receipt"], **edits})],
                ),
            )
            self.assertNotEqual(result["decision"]["verdict"], "ALLOW")

    def test_X01_truth_table_holds_and_prohibition_outranks_approval_expiry(self):
        findings = ["FALSE", "TRUE", "UNKNOWN", "STALE", "CONFLICTED", "ERROR"]
        rows = y.call("truth")["table"]
        self.assertEqual(len(rows), 36)
        for row in rows:
            a, b = row["a"], row["b"]
            high = max([a, b], key=findings.index)
            self.assertEqual(row["and"], "FALSE" if "FALSE" in (a, b) else high)
            self.assertEqual(row["or"], "TRUE" if "TRUE" in (a, b) else high)
            self.assertEqual(row["not"], {"FALSE": "TRUE", "TRUE": "FALSE"}.get(a, a))
        snap = inquiry.run()["snapshot"]
        snap["approvals"][0]["issued"] = "2026-12-18T17:30:00.000Z"
        snap["prohibited"] = True
        d = y.authorize("inquiry", snap)
        self.assertEqual(d["verdict"], "DENY")
        self.assertEqual(
            [r[1] for r in d["reasons"]], ["PROHIBITED", "APPROVAL_EXPIRED"]
        )
        self.assertEqual(
            y.authorize("inquiry", dict(snap, missingPolicy=True))["verdict"], "BLOCKED"
        )

    def test_L08_diff_ignores_comments_and_flags_semantic_changes(self):
        original = y.compile("dinner")
        text = y.inputs("dinner")["source"]
        for note in ("// hi\n", "/* hi */ ", "/**\n * hi\n */\n"):
            commented = y.compile("dinner", note + text)
            self.assertFalse(y.diff(original, commented)["reviewRequired"])
        for old, new in [
            ("require p.available", "prefer p.available"),
            ("reads: 40", "reads: 41"),
            ("$25", "$26"),
        ]:
            change = y.diff(original, y.compile("dinner", text.replace(old, new)))
            self.assertTrue(change["reviewRequired"])
            self.assertFalse(change["approvalTransfers"])
        rotated = copy.deepcopy(original)
        rotated["semantic"]["decls"]["dinner.binding.ReserveTable"][
            "implementation"
        ] = "new"
        self.assertIn("implementation", y.diff(original, rotated)["changes"][0])

    def test_amounts_over_threshold_need_approval_bound_to_the_version(self):
        for name, script, verdict in [
            ("dinner", {}, "ALLOW"),
            ("shopping", {}, "ALLOW"),
            ("dinner", {"edit": {"fee": 2501}}, "NEEDS_APPROVAL"),
            ("shopping", {"edit": {"shipping": 501}}, "NEEDS_APPROVAL"),
            ("shopping", {"only": True, "edit": {"price": 28001}}, "DENY"),
        ]:
            c = Controller(name, script, 1729)
            self.assertEqual(c.result["decision"]["verdict"], verdict)
            if verdict == "NEEDS_APPROVAL":
                s = c.snap
                s["approvals"] = [
                    dict(
                        role=name + ".core.Principal",
                        issued=instant(0),
                        declined=False,
                        used=False,
                        revoked=False,
                        fingerprint=c.result["fingerprint"],
                    )
                ]
                self.assertEqual(y.authorize(name, s)["verdict"], "ALLOW")
                s["candidates"][0]["version"] = "2"
                self.assertEqual(y.authorize(name, s)["verdict"], "NEEDS_APPROVAL")
        s = Controller("shopping", {}, 1729).snap
        for amount in [Decimal("1"), 1.23, "1.230", "2e3"]:
            s["candidates"][0]["total"] = amount
            with self.assertRaises(ValueError):
                parameters("shopping", s)

    def test_admission_enforces_read_budget_price_sum_and_stable_claims(self):
        c = Controller("shopping", {}, 1729)
        for remaining, verdict in [(2, "BUDGET_EXHAUSTED"), (3, "ALLOW"), (4, "ALLOW")]:
            decision = y.authorize(
                "shopping", dict(c.snap, remaining={"reads": str(remaining)})
            )
            self.assertEqual(decision["verdict"], verdict)
        s = copy.deepcopy(c.snap)
        s["candidates"][0]["total"] = "1"
        with self.assertRaisesRegex(ValueError, "AMOUNT_MISMATCH"):
            y.authorize("shopping", s)
        s = copy.deepcopy(c.snap)
        s["candidates"] = [s["candidates"][1]]
        self.assertEqual(
            y.authorize("shopping", s)["claims"], c.result["decision"]["claims"]
        )
        self.assertNotEqual(
            inquiry.run(region="Phoenix")["decision"]["claims"],
            inquiry.run(region="Denver")["decision"]["claims"],
        )

    def test_ambiguous_names_need_clarification_within_the_tenant_only(self):
        records = [
            dict(tenant=t, authorized=True, name="Summit", id=k)
            for t, k in [("one", "a"), ("one", "b"), ("two", "a")]
        ]
        self.assertEqual(
            y.resolve("Summit", records, "one")["verdict"], "NEEDS_CLARIFICATION"
        )
        self.assertEqual(y.resolve("Summit", records, "two")["ids"], ["a"])
        self.assertEqual(
            y.resolve("Summit", records, "one", False)["verdict"], "BLOCKED"
        )
