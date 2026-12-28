"""Cross-run host pilots, exercised with real SQLite connections and threads."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from yodel.controls import Ledger, resolved


class Controls(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "ledger.db"
        self.ledger = Ledger(self.path)
        self.args = dict(
            tenant="acme",
            principal="buyer",
            vendor="shop",
            cents=30000,
            limit=50000,
            window=86400000,
            now=1000,
            deadline=2000,
            terms="approved",
            issuers=("merchant", "bank"),
        )

    def reserve(self, op="a", **changes):
        return self.ledger.reserve(operation=op, **(self.args | changes))

    def proof(self, issuer, now=1200, **fields):
        row = dict(id=issuer, operation="a", terms="approved", confirmed=True)
        self.ledger.observe(
            "a",
            issuer=issuer,
            receipt=row | fields,
            observed=now,
            now=now,
            trusted=True,
        )

    def test_host_resolves_destination_and_rejects_substitution(self):
        options = dict(key="v", field="destination", directory={"v": "registered"})
        self.assertEqual(resolved({}, **options), {"destination": "registered"})
        with self.assertRaisesRegex(ValueError, "MISMATCH"):
            resolved({"destination": "from email"}, **options)
        with self.assertRaisesRegex(ValueError, "UNKNOWN"):
            resolved({}, **(options | dict(directory={})))

    def test_split_proofs_restart_duplicate_and_late_settlement(self):
        self.reserve()
        self.proof("bank")
        self.proof("bank", now=1500)
        self.ledger = Ledger(self.path)
        self.assertEqual(
            self.ledger.status("a", now=1999),
            dict(state="PENDING", missing=["merchant"], overdue=False),
        )
        self.assertEqual(self.ledger.status("a", now=2000)["state"], "DEFICIENCY")
        self.proof("merchant", now=400000)
        self.assertEqual(
            self.ledger.status("a", now=400001),
            dict(state="SETTLED", missing=[], overdue=True),
        )
        self.assertFalse(self.reserve())

    def test_conflict_persists_and_never_authorizes_retry(self):
        self.reserve()
        self.proof("bank")
        self.proof("bank", id="other")
        self.proof("merchant")
        self.assertEqual(
            Ledger(self.path).status("a", now=1900)["state"], "INVESTIGATE"
        )
        self.assertFalse(self.reserve())

    def test_wrong_terms_or_negative_proof_require_investigation(self):
        self.reserve()
        self.proof("bank", terms="another")
        self.proof("merchant", confirmed=False)
        self.assertEqual(self.ledger.status("a", now=1800)["state"], "INVESTIGATE")

    def test_wrong_operation_issuer_trust_and_age(self):
        self.reserve()
        with self.assertRaisesRegex(ValueError, "OPERATION"):
            self.proof("bank", operation="b")
        with self.assertRaisesRegex(ValueError, "ISSUER"):
            self.proof("unknown")
        for age, trust in [(0, False), (300000, True), (-1, True)]:
            with self.assertRaisesRegex(ValueError, "UNUSABLE"):
                self.ledger.observe(
                    "a",
                    issuer="bank",
                    now=2000 + age,
                    observed=2000,
                    trusted=trust,
                    receipt={},
                )
        self.assertEqual(len(self.ledger.status("a", now=1900)["missing"]), 2)

    def test_reservations_serialize_even_with_different_operations(self):
        ready = Barrier(8)

        def attempt(i):
            ready.wait()
            try:
                return self.reserve(str(i))
            except ValueError as exc:
                self.assertEqual(str(exc), "BUDGET_EXHAUSTED")
                return False

        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(8))), 1)

    def test_pending_never_ages_out_and_closed_window_is_half_open(self):
        self.reserve()
        end = 1200 + self.args["window"]
        with self.assertRaisesRegex(ValueError, "BUDGET"):
            self.reserve("b", now=end, deadline=end + 500)
        self.proof("merchant")
        self.proof("bank")
        with self.assertRaisesRegex(ValueError, "BUDGET"):
            self.reserve("b", now=end - 1, deadline=end + 500)
        self.assertTrue(self.reserve("b", now=end, deadline=end + 500))

    def test_late_dispute_keeps_exposure_past_window(self):
        self.reserve()
        self.proof("bank")
        self.proof("merchant")
        self.proof("merchant", now=1500, confirmed=False)
        end = 1200 + self.args["window"]
        self.ledger = Ledger(self.path)
        self.assertEqual(self.ledger.status("a", now=end)["state"], "INVESTIGATE")
        with self.assertRaisesRegex(ValueError, "BUDGET_EXHAUSTED"):
            self.reserve("b", now=end, deadline=end + 500)

    def test_out_of_order_writers_keep_latest_record_time(self):
        self.reserve()
        self.proof("bank", now=2100)
        self.proof("merchant", now=1800)
        self.assertEqual(
            self.ledger.status("a", now=2200),
            dict(state="SETTLED", missing=[], overdue=True),
        )
        end = 1800 + self.args["window"]
        with self.assertRaisesRegex(ValueError, "BUDGET_EXHAUSTED"):
            self.reserve("b", now=end, deadline=end + 500)

    def test_invalid_evidence_names_do_not_fill_a_slot(self):
        self.reserve()
        for invalid in [True, 19, " ", None]:
            with self.assertRaisesRegex(ValueError, "PROOF_OPERATION"):
                self.proof("bank", id=invalid)
        self.assertEqual(
            self.ledger.status("a", now=1200)["missing"], ["bank", "merchant"]
        )

    def test_operation_and_answer_consumption_are_atomic(self):
        self.assertTrue(self.reserve(answers=("id",)))
        self.assertFalse(self.reserve(answers=("id",)))
        with self.assertRaisesRegex(ValueError, "OPERATION_REUSED"):
            self.reserve(cents=1)
        with self.assertRaisesRegex(ValueError, "ANSWER_REUSED"):
            self.reserve("b", answers=("fresh", "id"), cents=1)
        self.assertTrue(self.reserve("c", answers=("fresh",), cents=20000))

    def test_replay_preserves_the_exact_consumed_answer_set(self):
        self.assertTrue(self.reserve(answers=("one", "two")))
        self.ledger = Ledger(self.path)
        self.assertFalse(self.reserve(answers=("two", "one")))
        for ids in [(), ("one",), ("one", "two", "two"), ("one", "three")]:
            with (
                self.subTest(ids=ids),
                self.assertRaisesRegex(ValueError, "OPERATION_REUSED"),
            ):
                self.reserve(answers=ids)
        self.assertTrue(self.reserve("b", cents=1, answers=("three",)))

    def test_scope_and_invalid_controls(self):
        for fields in [
            dict(cents=-1),
            dict(cents=True),
            dict(issuers=("bank", "bank")),
            dict(deadline=1000),
            dict(issuers=()),
            dict(principal=""),
            dict(issuers="bank"),
            dict(answers="abc"),
        ]:
            with self.assertRaises(ValueError):
                self.reserve(**fields)
        self.reserve()
        for key in ("vendor", "principal", "tenant"):
            self.assertTrue(self.reserve(key, **{key: "other"}))
