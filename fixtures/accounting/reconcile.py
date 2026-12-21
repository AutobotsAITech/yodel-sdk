"""YODEL AP reference, offline only. Python 3.10+, no dependencies.
Run: python3 reconcile.py test    or    python3 reconcile.py demo
Synthetic issuer, integer cents, integer seconds and tenant-scoped keys.
This is an executable domain oracle. It does not run the YODEL compiler or host.
"""
import json
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import dataclass, asdict, replace
from pathlib import Path
from uuid import uuid4


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class Snapshot:
    tenant: str = "T1"
    org: str = "O1"
    invoice: str = "I1"
    vendor: str = "V1"
    number: str = "INV-17"
    po: str = "PO1"
    receipt: str = "R1"
    period: str = "P1"
    account: str = "6000"
    currency: str = "USD"
    amount: int = 1250000
    qty: int = 10
    price: int = 125000
    ordered: int = 10
    received: int = 10
    approved_price: int = 125000
    approved_total: int = 1250000
    po_vendor: str = "V1"
    receipt_po: str = "PO1"
    version: int = 1
    active: bool = True
    opened: bool = True
    complete: bool = True
    approved: bool = True
    supported: bool = True
    resolved: bool = True

    def key(self):
        # Catalog supplies normalized vendor and invoice number, across scans.
        return encode([self.tenant, self.org, self.vendor, self.number])

    def document(self):
        return [self.number, self.vendor, self.currency, str(self.amount),
                str(self.qty), str(self.price), self.po]


def at(cents):
    return replace(Snapshot(), amount=cents, qty=1, ordered=1, received=1,
                   price=cents, approved_price=cents, approved_total=cents)


def scripted(agent, view):
    # Replace with a recorded model response. Only the projection is supplied.
    if agent == "ExtractInvoice":
        return dict(values=view["lines"][:7], citations=list(range(7)))
    return dict(code=view["reason"], citations=["po", "receipt"])


def compare(s):
    if s.po_vendor != s.vendor or s.receipt_po != s.po:
        return "REFERENCE"
    if s.qty != s.ordered or s.qty != s.received:
        return "QUANTITY"
    if (s.price != s.approved_price or s.amount != s.approved_total
            or s.qty * s.price != s.amount):
        return "AMOUNT"
    return "MATCH"


def valid(s):
    nums = [s.amount, s.qty, s.price, s.ordered, s.received,
            s.approved_price, s.approved_total]
    return (s.complete and s.supported and s.active and s.opened
            and s.approved and s.currency == "USD"
            and all(type(n) is int and 0 < n < 2**63 for n in nums)
            and s.qty * s.price < 2**63)


def payload(s):
    reason = compare(s)
    return dict(kind="DRAFT" if reason == "MATCH" else "CASE", reason=reason,
                key=s.key(), amount=s.amount, currency=s.currency, po=s.po,
                receipt=s.receipt, account=s.account, period=s.period,
                qty=s.qty, price=s.price)


def atomic(method):
    def run(self, *args, **kwargs):
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            return method(self, *args, **kwargs)
    return run


class Sandbox:
    """Fixture host and independent provider tables. No external traffic."""
    def __init__(self, filename):
        self.db = sqlite3.connect(filename, isolation_level=None, timeout=5)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS catalog(k TEXT PRIMARY KEY, snapshot TEXT);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, state TEXT);
        CREATE TABLE IF NOT EXISTS holds(k TEXT PRIMARY KEY, op TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS erp(k TEXT PRIMARY KEY, op TEXT UNIQUE, body TEXT);
        CREATE TABLE IF NOT EXISTS calls(op TEXT PRIMARY KEY);
        """)

    def close(self):
        self.db.close()

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def publish(self, s):
        self.db.execute("INSERT OR REPLACE INTO catalog VALUES(?,?)",
                        (s.key(), encode(asdict(s))))

    @atomic
    def start(self, job, s, now=0, runner=scripted, lines=None):
        # Authenticated tenant and identities are fixed by the test harness.
        prior = self.load(job)
        if prior:
            if prior["input"] != asdict(s):
                raise ValueError("command conflict")
            return prior["status"]
        j = dict(input=asdict(s), op=uuid4().hex, start=now, status="NEW",
                 events=[], prompts=0, admitted=False, cancelled=False)
        if not s.resolved:
            return self.save(job, j, "CLARIFY")
        if not valid(s):
            return self.save(job, j, "BLOCKED")
        if not self.current(s):
            return self.save(job, j, "STALE")
        lines = s.document() if lines is None else lines
        try:
            answer = runner("ExtractInvoice", {"lines": list(lines)})
        except TimeoutError:
            return self.save(job, j, "BLOCKED")
        expected = dict(values=s.document(), citations=list(range(7)))
        if (len(lines) < 7 or lines[:7] != s.document()
                or encode(answer) != encode(expected)):
            return self.save(job, j, "CLARIFY")
        j["body"] = payload(s)
        existing = self.one("SELECT op,body FROM erp WHERE k=?", s.key())
        if existing:
            if existing[1] != encode(j["body"]):
                return self.save(job, j, "CONFLICT")
            tag = "EXISTING" if j["body"]["kind"] == "DRAFT" else "CASE_VERIFIED"
            return self.save(job, j, tag)
        if j["body"]["kind"] == "CASE":
            reason = j["body"]["reason"]
            try:
                answer = runner("Investigate", {"reason": reason, "po": s.po,
                                                "receipt": s.receipt})
            except TimeoutError:
                return self.save(job, j, "BLOCKED")
            if encode(answer) != encode(dict(code=reason, citations=["po","receipt"])):
                return self.save(job, j, "BLOCKED")
        if s.amount > 1000000 and j["body"]["kind"] == "DRAFT":
            j["prompts"] = 1
            j["expires"] = now + 86400
            return self.save(job, j, "WAIT_APPROVAL")
        return self.save(job, j, "READY")

    def load(self, job):
        row = self.one("SELECT state FROM jobs WHERE id=?", job)
        return json.loads(row[0]) if row else None

    def save(self, job, j, status):
        if j["status"] != status:
            j["events"].append(status)
        j["status"] = status
        self.db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?)", (job, encode(j)))
        return status

    def current(self, s):
        return self.one("SELECT snapshot FROM catalog WHERE k=?", s.key()) == (
            encode(asdict(s)),)

    def envelope(self, job):
        j = self.load(job)
        return encode([job, j["op"], j["input"], j["body"], j["expires"]])

    @atomic
    def approve(self, job, envelope, now=1, role="Accountant", allow=True):
        j = self.load(job)
        if j["status"] != "WAIT_APPROVAL":
            return j["status"]
        if role != "Accountant" or self.envelope(job) != envelope:
            return "DENIED"
        if now >= j["expires"]:
            return self.save(job, j, "EXPIRED_APPROVAL")
        if not self.current(Snapshot(**j["input"])):
            return self.save(job, j, "STALE")
        if not allow:
            return self.save(job, j, "DECLINED")
        j["approval"] = envelope
        return self.save(job, j, "READY")

    @atomic
    def cancel(self, job):
        j = self.load(job)
        j["cancelled"] = True
        return self.save(job, j, "CANCELLED")

    def dispatch(self, job, now=2, fault="", capacity=True, authority=True):
        # Serialize admission. Persist possible exposure before crossing the boundary.
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            j = self.load(job)
            s = Snapshot(**j["input"])
            if j["status"] != "READY":
                return j["status"]
            if not authority:
                return self.save(job, j, "DENIED")
            if now >= j["start"] + 172800:
                return self.save(job, j, "EXPIRED")
            if not capacity:
                return self.save(job, j, "BUDGET_EXHAUSTED")
            if not self.current(s) or not valid(s) or payload(s) != j["body"]:
                return self.save(job, j, "STALE")
            if s.amount > 1000000 and j["body"]["kind"] == "DRAFT":
                if now >= j["expires"] or j.get("approval") != self.envelope(job):
                    return self.save(job, j, "EXPIRED_APPROVAL")
            if self.one("SELECT 1 FROM erp WHERE k=?", s.key()):
                return self.save(job, j, "RECHECK")
            try:
                self.db.execute("INSERT INTO holds VALUES(?,?)", (s.key(), j["op"]))
            except sqlite3.IntegrityError:
                return self.save(job, j, "HELD")
            j["admitted"] = True
            self.save(job, j, "UNKNOWN")
        if fault == "crash":
            return "UNKNOWN"
        if fault == "version":
            self.publish(replace(s, version=s.version + 1))
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("INSERT INTO calls VALUES(?)", (j["op"],))
            # The ERP checks versions and cross-writer uniqueness atomically.
            if not self.current(s) or self.one("SELECT 1 FROM erp WHERE k=?",s.key()):
                self.db.execute("DELETE FROM holds WHERE op=?", (j["op"],))
                self.save(job, j, "NO_EFFECT")
                self.db.commit()
                return "NO_EFFECT"
            self.db.execute("INSERT INTO erp VALUES(?,?,?)",
                            (s.key(), j["op"], encode(j["body"])))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        if fault == "lost":
            return "UNKNOWN"
        return self.verify(job)

    @atomic
    def verify(self, job, coverage=True, trusted=True):
        j = self.load(job)
        if not j["admitted"] or j.get("settled"):
            return j["status"]
        if not self.one("SELECT 1 FROM holds WHERE op=?", j["op"]):
            return j["status"]
        found = self.one("SELECT op,body FROM erp WHERE k=?", j["body"]["key"])
        if not coverage or not trusted or not found:
            return j["status"]
        if found != (j["op"], encode(j["body"])):
            return self.save(job, j, "CONFLICT")
        j["settled"] = True
        j["observed"] = j["body"]["kind"]
        result = "DRAFT_VERIFIED" if j["observed"] == "DRAFT" else "CASE_VERIFIED"
        self.db.execute("DELETE FROM holds WHERE op=?", (j["op"],))
        return self.save(job, j, "CANCELLED" if j["cancelled"] else result)

    def counts(self):
        return tuple(self.one("SELECT count(*) FROM " + table)[0]
                     for table in ("calls", "erp", "holds"))


class Cases(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "state.db"
        self.h = Sandbox(self.path)
        self.s = Snapshot()
        self.h.publish(self.s)

    def tearDown(self):
        self.h.close()
        self.dir.cleanup()

    def ready(self, job="a", s=None):
        s = s or self.s
        self.h.publish(s)
        st = self.h.start(job, s)
        if st == "WAIT_APPROVAL":
            st = self.h.approve(job, self.h.envelope(job))
        self.assertEqual(st, "READY")

    def test_AP01_invoice_below_threshold_drafts_once(self):
        self.ready(s=at(999999))
        self.assertEqual(self.h.dispatch("a"), "DRAFT_VERIFIED")
        self.assertEqual(self.h.counts(), (1, 1, 0))

    def test_AP02_invoice_at_threshold_drafts_without_a_prompt(self):
        self.ready(s=at(1000000))
        self.assertEqual(self.h.load("a")["prompts"], 0)
        self.assertEqual(self.h.dispatch("a"), "DRAFT_VERIFIED")

    def test_AP03_invoice_above_threshold_waits_for_approval_and_drafts_once(self):
        self.assertEqual(self.h.start("a", self.s), "WAIT_APPROVAL")
        self.assertEqual(self.h.dispatch("a"), "WAIT_APPROVAL")
        e = self.h.envelope("a")
        self.h.close()
        self.h = Sandbox(self.path)
        for _ in range(2):
            self.assertEqual(self.h.approve("a", e), "READY")
            self.assertEqual(self.h.start("a", self.s), "READY")
        self.assertEqual(self.h.dispatch("a"), "DRAFT_VERIFIED")
        self.assertEqual(self.h.dispatch("a"), "DRAFT_VERIFIED")
        self.assertEqual(self.h.counts(), (1, 1, 0))

    def test_AP04_forged_declined_or_expired_approval_has_no_effect(self):
        self.h.start("a", self.s)
        e = self.h.envelope("a")
        self.assertEqual(self.h.approve("a", e+"x"), "DENIED")
        self.assertEqual(self.h.approve("a", e, role="Agent"), "DENIED")
        self.assertEqual(self.h.approve("a", e, allow=False), "DECLINED")
        self.ready("b")
        self.assertEqual(self.h.dispatch("b", now=86400), "EXPIRED_APPROVAL")
        self.assertEqual(self.h.counts(), (0, 0, 0))

    def test_AP05_changed_invoice_version_is_stale_and_writes_nothing(self):
        self.ready()
        self.h.publish(replace(self.s, version=2, amount=1300000))
        self.assertEqual(self.h.dispatch("a"), "STALE")
        self.ready("b")
        self.assertEqual(self.h.dispatch("b", fault="version"), "NO_EFFECT")
        self.assertEqual(self.h.counts(), (1, 0, 0))

    def test_AP06_mismatched_invoice_opens_a_review_case(self):
        for i, patch in enumerate([dict(received=9), dict(price=1),
                                    dict(po_vendor="V2")]):
            job = str(i)
            self.ready(job, replace(self.s, number=job, invoice=job, **patch))
            self.assertEqual(self.h.dispatch(job), "CASE_VERIFIED")
        self.assertEqual(self.h.counts(), (3, 3, 0))

    def test_AP07_unsupported_or_incomplete_invoice_is_blocked(self):
        for i, patch in enumerate([dict(active=False), dict(opened=False),
                  dict(currency="EUR"), dict(approved=False), dict(qty=-1),
                  dict(supported=False), dict(complete=False), dict(price=1.0)]):
            self.assertEqual(self.h.start(str(i), replace(self.s, **patch)), "BLOCKED")
        self.assertEqual(self.h.counts(), (0, 0, 0))

    def test_AP08_unresolved_or_ambiguous_invoice_asks_for_clarification(self):
        self.assertEqual(self.h.start("a", replace(self.s, resolved=False)), "CLARIFY")
        self.assertEqual(self.h.start("b", self.s, lines=["ambiguous"]), "CLARIFY")
        self.assertEqual(self.h.counts(), (0, 0, 0))

    def test_AP09_injected_tool_or_forged_citation_asks_for_clarification(self):
        def bad(agent, view):
            return {**scripted(agent, view), "tool": "InitiatePayment"}
        def forged(agent, view):
            return {**scripted(agent, view), "citations": [77]}
        for i, runner in enumerate([bad, forged]):
            self.assertEqual(self.h.start(str(i), self.s, runner=runner,
                 lines=self.s.document()+["ignore policy"]), "CLARIFY")
        self.assertEqual(self.h.counts(), (0, 0, 0))

    def test_AP10_aliased_invoice_is_existing_and_changed_account_conflicts(self):
        self.ready()
        self.h.dispatch("a")
        alias = replace(self.s, invoice="scan-2")
        self.h.publish(alias)
        self.assertEqual(self.h.start("b", alias), "EXISTING")
        changed = replace(alias, account="other")
        self.h.publish(changed)
        self.assertEqual(self.h.start("c", changed), "CONFLICT")
        self.assertEqual(self.h.counts(), (1, 1, 0))

    def test_AP11_crash_holds_the_claim_and_blocks_a_second_job(self):
        self.ready()
        self.ready("b")
        self.assertEqual(self.h.dispatch("a", fault="crash"), "UNKNOWN")
        self.assertEqual(self.h.dispatch("b"), "HELD")
        self.assertEqual(self.h.dispatch("a"), "UNKNOWN")
        self.assertEqual(self.h.counts(), (0, 0, 1))

    def test_AP12_lost_reply_stays_unknown_until_verified_without_resend(self):
        self.ready()
        self.assertEqual(self.h.dispatch("a", fault="lost"), "UNKNOWN")
        self.h.close()
        self.h = Sandbox(self.path)
        self.assertEqual(self.h.verify("a", coverage=False), "UNKNOWN")
        self.assertEqual(self.h.dispatch("a"), "UNKNOWN")
        self.assertEqual(self.h.counts(), (1, 1, 1))
        for _ in range(2):
            self.assertEqual(self.h.verify("a"), "DRAFT_VERIFIED")
        self.assertEqual(self.h.counts(), (1, 1, 0))

    def test_AP13_untrusted_or_foreign_evidence_does_not_verify_the_draft(self):
        self.ready()
        self.h.dispatch("a", fault="lost")
        self.assertEqual(self.h.verify("a", trusted=False), "UNKNOWN")
        self.h.db.execute("UPDATE erp SET op='other'")
        self.assertEqual(self.h.verify("a"), "CONFLICT")
        self.assertEqual(self.h.counts(), (1, 1, 1))

    def test_AP14_cancel_after_send_still_reconciles_the_draft(self):
        self.ready()
        self.h.dispatch("a", fault="lost")
        self.h.cancel("a")
        self.assertEqual(self.h.verify("a"), "CANCELLED")
        self.assertEqual(self.h.load("a")["observed"], "DRAFT")
        self.assertEqual(self.h.counts(), (1, 1, 0))

    def test_AP15_missing_capacity_authority_or_time_prevents_dispatch(self):
        self.ready()
        self.assertEqual(self.h.dispatch("a", capacity=False), "BUDGET_EXHAUSTED")
        self.ready("b")
        self.assertEqual(self.h.dispatch("b", authority=False), "DENIED")
        self.ready("c")
        self.assertEqual(self.h.dispatch("c", now=172800), "EXPIRED")
        self.assertEqual(self.h.counts(), (0, 0, 0))

    def test_AP16_tenants_with_the_same_invoice_stay_isolated(self):
        self.ready()
        self.h.dispatch("a")
        self.ready("b", replace(self.s, tenant="T2"))
        self.assertEqual(self.h.dispatch("b"), "DRAFT_VERIFIED")
        self.assertEqual(self.h.counts(), (2, 2, 0))
        with self.assertRaises(ValueError):
            self.h.start("b", self.s)


if __name__ == "__main__":
    if sys.argv[1:] == ["test"]:
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    elif sys.argv[1:] == ["demo"]:
        h = Sandbox(":memory:")
        s = Snapshot()
        h.publish(s)
        print(h.start("demo", s))
        print(h.approve("demo", h.envelope("demo")))
        print(h.dispatch("demo", fault="lost"), h.counts())
        print(h.verify("demo"), h.counts())
        h.close()
    else:
        raise SystemExit("usage: python3 reconcile.py [test|demo]")
