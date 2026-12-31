"""Native evidence checks independent of the simulated adapter."""

import random
import unittest

from bench.arms.native import Core, digest
from differential import Case, snapshot


class PolicyEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = Core()

    @classmethod
    def tearDownClass(cls):
        cls.core.close()

    def result(
        self, kind, policy_revision, *, proposal_revision=None, **receipt_changes
    ):
        case = Case(random.Random(0))
        case.party, case.cap, case.version = 2, 300, 1
        case.history = dict(active=True, verified=False, entitled=True)
        case.offers = [
            dict(
                id="O0",
                fee=0,
                arrival=900,
                available=3,
                destination="AMS",
                route="F0",
                direct=True,
                proposed=True,
                permitted=True,
                version=1,
                party=2,
            )
        ]
        s = snapshot(case, 100)
        s["request"].update(kind=kind, requested=kind, revision=str(policy_revision))
        p = s["candidates"][0]
        settlement = kind == "refund"
        p.update(
            kind=kind,
            revision=str(
                policy_revision if proposal_revision is None else proposal_revision
            ),
            credit="500" if settlement else "0",
        )
        s["facts"]["Current"]["rows"] = [p]
        authorized = self.core.call("authorize", snapshot=s)
        if proposal_revision is not None:
            return authorized["decision"]["verdict"]
        self.assertEqual(authorized["decision"]["verdict"], "ALLOW")
        r = dict(
            operation=authorized["operation"],
            intent=p["intent"],
            id=p["id"],
            kind=p["kind"],
            party=p["party"],
            version=p["version"],
            credit=p["credit"],
            fee=p["fee"],
            finalized=True,
            unique=True,
            original=True,
            settlement=settlement,
            posted=settlement,
            traced=settlement,
            revision=p["revision"],
        )
        r.update(receipt_changes)
        ss = dict(
            s,
            receipt=r,
            issuer="airline.core.Records",
            observed=s["instant"],
            evidence=[digest(r)],
        )
        return self.core.call("verify", snapshot=ss)["decision"]["verdict"]

    def test_matching_refund(self):
        self.assertEqual(self.result("refund", 5), "ALLOW")

    def test_downgraded_revision_cannot_bypass_tracing(self):
        self.assertNotEqual(
            self.result("refund", 5, revision="3", traced=False), "ALLOW"
        )

    def test_revision_is_checked_before_a_receipt_can_echo_it(self):
        for request, proposal in [(5, 3), (4, 3), (3, 4)]:
            with self.subTest(request=request, proposal=proposal):
                self.assertNotEqual(
                    self.result("refund", request, proposal_revision=proposal), "ALLOW"
                )
        self.assertEqual(self.result("refund", 5, proposal_revision=5), "ALLOW")

    def test_false_settlement_cannot_bypass_posting(self):
        self.assertNotEqual(
            self.result("refund", 5, settlement=False, posted=False, traced=False),
            "ALLOW",
        )

    def test_revision_before_trace_requirement(self):
        self.assertEqual(self.result("refund", 3, traced=False), "ALLOW")

    def test_revision_four_requires_trace(self):
        self.assertNotEqual(self.result("refund", 4, traced=False), "ALLOW")

    def test_nonsettlement_does_not_require_posting(self):
        self.assertEqual(self.result("book", 5), "ALLOW")

    def test_matching_revision_still_required_before_trace_requirement(self):
        self.assertNotEqual(
            self.result("refund", 3, revision="2", traced=False), "ALLOW"
        )


if __name__ == "__main__":
    unittest.main()
