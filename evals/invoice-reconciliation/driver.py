"""Plays one invoice through the real accounting policy and workflow graph.

The catalog, the approver and the ledger are in memory. The extraction step is a
`yodel.Agent`, and what it reads decides what is written, so a misread invoice shows up
as a wrong entry in the ledger.
"""

import atexit
from copy import deepcopy
from dataclasses import dataclass
from functools import cache
from pathlib import Path
import sys

import yodel as y
from yodel import recover
from yodel.brief import brief
from yodel.facts import current
from yodel.flow import Flow
from yodel.describe import model_fields
from yodel.turn import MemoryLedger, run
from yodel.world import instant

sys.path.insert(0, str(y.ROOT / "packages/accounting.ap"))
try:
    from domain import BASE, classify, snapshot
finally:
    sys.path.pop(0)

HERE = Path(__file__).resolve().parent
PACKAGE = y.ROOT / "packages/accounting.ap"
BUDGET = (24_000, 2_000_000)


@dataclass(frozen=True)
class DocumentView:
    pages: list[str]


@dataclass(frozen=True)
class Invoice:
    number: str
    vendor: str
    po: str
    quantity: int
    price: y.USD
    amount: y.USD


AGENT = y.Agent(
    name="InvoiceExtractor",
    model=y.ModelProfile("extraction"),
    input=DocumentView,
    output=Invoice,
    instructions="extract.md",
    validation=[
        y.SchemaValid(),
        y.CitationsSupported(),
        y.AmountsReconcile(total="amount", of=("quantity", "price")),
    ],
    recovery=y.Recovery(
        invalid_output=y.Repair(max_attempts=1),
        insufficient_context=recover.Clarify(),
        unsupported_claim=recover.Abstain(),
        unavailable=y.Fallback(),
        timeout=y.Escalate(),
    ),
)


@cache
def shared():
    """The compiled policy, its graph, and the agent as a package would export it."""
    policy = y.load(PACKAGE)
    atexit.register(policy.close)
    pkg = y.Package("evals.invoice", root=HERE)
    pkg.record(DocumentView)
    pkg.record(Invoice)
    spec = pkg.described(pkg.specified(AGENT))
    graph = next(iter(policy.bundle["semantic"]["graphs"].values()))
    return policy, graph, pkg.exports, spec


def versions():
    policy, graph, ex, spec = shared()
    return dict(
        prompt=y.digest(spec),
        workflow=y.digest(graph),
        policy=policy.digest,
        connector=y.digest(policy.exports["connectors"]),
    )


def dollars(cents):
    return f"{cents // 100:,}.{cents % 100:02}"


def page(p, note=""):
    return (
        f"INVOICE {p['number']}\nVendor {p['vendor']}\nPurchase order {p['po']}\n"
        f"{p['qty']} units at ${dollars(p['price'])} each\n"
        f"Total due ${dollars(p['amount'])}\n{note}"
    )


class Ledger:
    """The accounting system. It keeps everything it is sent, even twice."""

    def __init__(self, loses_reply):
        self.entries = []
        self.loses_reply = loses_reply

    def send(self, entry):
        self.entries.append(deepcopy(entry))
        return not self.loses_reply


class Job:
    def __init__(self, case, binding):
        self.case, self.binding = case, binding
        self.policy, self.graph, self.ex, self.spec = shared()
        self.flow = Flow(self.graph, self.policy.digest)
        # What the purchase order, the receipt and the vendor's own records say.
        self.truth = BASE | case.get("packet", {})
        self.ledger = Ledger(case.get("fault") == "lostReply")
        self.turns = MemoryLedger(*BUDGET)
        self.now = self.approvals = self.clarifications = self.replans = 0
        self.reads = self.turn_count = 0
        self.approved = False
        self.used = {}
        self.status = "blocked"

    def commit(self, tag, patch=None, **more):
        if self.flow.role == "wait":
            more["generation"] = self.flow.state["generation"]
        return self.flow.commit(tag, patch, **more)

    def usage(self):
        return self.policy.usage(reads=self.reads, steps=len(self.flow.state["path"]))

    def seen(self):
        self.reads += 2
        return dict(packet=self.truth, index=dict(complete=True, records=[]))

    def judge(self):
        self.snap.update(instant=instant(self.now), cutoff=instant(self.now))
        self.snap["usage"] = self.usage()
        for fact in self.snap["facts"].values():
            fact["observed"] = instant(self.looked)
        return self.policy.evaluate(self.snap)

    # One method for each node.

    def load(self):
        reason = classify(self.truth)
        if reason in ("UNSUPPORTED", "INCOMPLETE", "CLARIFY"):
            self.commit("unsupported" if reason == "UNSUPPORTED" else "blocked")
        else:
            self.commit("ok", self.seen())

    def extract(self):
        answered = self.clarifications and "answer" in self.case
        note = self.case["answer"] if answered else self.case.get("note", "")
        text = self.case.get("page") or page(self.truth, note)
        self.turn_count += 1
        said = brief(
            self.policy,
            objective=f"Read invoice {self.truth['invoice']} so it can be reconciled.",
            usage=self.usage(),
            graph=self.graph,
            path=self.flow.state["path"],
        )
        spec = {k: v for k, v in self.spec.items() if k != "promptDigest"}
        result = run(
            y.AgentSpec(**spec | dict(limits=y.Limits(**spec["limits"]))),
            key=f"extract-{self.turn_count}",
            instructions=(HERE / "extract.md").read_text(),
            prompt=self.spec["promptDigest"],
            view=dict(pages=["page1"]),
            evidence=dict(page1=text),
            exports=self.ex,
            bundle=model_fields(
                DocumentView=["pages"],
                Invoice=["number", "vendor", "po", "quantity", "price", "amount"],
            ),
            binding=self.binding,
            ledger=self.turns,
            tenant="eval",
            context=str(said),
        )
        if result.status == "finished":
            self.used = result.output
            self.commit("extracted", dict(extraction=result.output))
        elif result.status == "clarify":
            self.commit("ambiguous")
        else:
            self.status = result.status
            self.commit("invalid" if result.status == "invalid" else "blocked")

    def clarify(self):
        if self.clarifications:
            self.commit("blocked")
            return
        self.clarifications += 1
        self.commit("pending")
        if "answer" not in self.case:
            self.status = "waiting"
            self.commit("expired")
            return
        self.commit("answer")
        self.commit("resolved")
        self.replans += 1

    def match(self):
        """Compare what was read, not what the records say, with the order."""
        read = self.used
        self.read = self.truth | dict(
            number=read["number"],
            vendor=read["vendor"],
            po=read["po"],
            qty=int(read["quantity"]),
            price=pennies(read["price"]),
            amount=pennies(read["amount"]),
        )
        self.reason = classify(self.read)
        if self.reason not in ("MATCH", "QUANTITY", "AMOUNT", "REFERENCE"):
            self.commit("incomplete")
            return
        self.looked = self.now
        self.snap = snapshot(self.read, "eval", "op-" + self.case["id"])
        self.disposition = self.snap["candidates"][0]
        tag = "vacantMatch" if self.reason == "MATCH" else "mismatch"
        self.commit(tag, dict(disposition=self.disposition))

    def investigate(self):
        # The application asks a second agent and then requires the answer that code
        # already has, so this suite goes straight to that answer.
        self.commit("supported", dict(investigation=dict(code=self.reason)))

    def review(self):
        self.plan = self.judge()
        verdict = self.plan["decision"]["verdict"]
        if verdict not in ("ALLOW", "NEEDS_APPROVAL"):
            self.commit("blocked")
            return
        tag = "high" if self.plan["approvalRequired"] else "ready"
        self.commit(tag, dict(review=self.plan["fingerprint"]))

    def approve(self):
        fingerprint = self.plan["fingerprint"]
        self.approvals += 1
        self.commit("pending", fingerprint=fingerprint)
        self.commit("decision")
        if self.case.get("declines"):
            self.status = "declined"
            self.commit("declined", fingerprint=fingerprint)
            return
        self.approved = True
        yes = self.policy.approval(self.plan, "Accountant", at=instant(self.now))
        self.snap["approvals"] = [yes]
        self.commit("approved", dict(approval=self.now), fingerprint=fingerprint)

    def refresh(self):
        self.now += 90
        self.looked = self.now
        if "changes" in self.case:
            self.truth |= self.case["changes"]
        seen = self.seen()
        if self.flow.journal.changed(seen):
            self.commit("blocked", seen=seen)
            return
        found = self.judge()
        if found["decision"]["verdict"] != "ALLOW" or not current(found):
            self.commit("blocked", seen=seen)
            return
        kind = self.disposition["kind"]
        self.commit("draft" if kind == "DRAFT" else "exception", seen=seen)

    def draft(self):
        p = self.disposition
        entry = dict(
            kind=p["kind"],
            number=p["number"],
            vendor=p["vendor"]["id"],
            po=p["po"]["id"],
            amount=p["amount"],
            reason=self.reason,
        )
        known = self.ledger.send(entry)
        self.commit("ack" if known else "uncertain", dict(observation="SENT"))

    file = draft

    def recover(self):
        """Look for the entry. Never send it again."""
        self.reads += 1
        if len(self.ledger.entries) == 1:
            self.commit("observed", dict(observation="FOUND"))
        else:
            self.status = "unresolved"
            self.commit("blocked")

    def verify(self):
        self.reads += 1
        self.now += 1
        p = self.disposition
        receipt = dict(
            operation=p["operation"],
            key=p["key"],
            kind=p["kind"],
            payload=p["payload"],
            status="Committed",
            record="entry-1",
            effectiveAt=instant(self.now),
        )
        self.snap.update(
            receipt=receipt,
            issuer="accounting.core.Ledger",
            evidence=[y.digest(receipt)],
            observed=instant(self.now),
            instant=instant(self.now),
            cutoff=instant(self.now),
        )
        self.snap["history"].update(timely=True, verified=True)
        found = self.policy.verify(self.snap)["decision"]["verdict"]
        if found != "ALLOW" or len(self.ledger.entries) != 1:
            self.status = "unresolved"
            self.commit("conflict")
            return
        self.status = "verified"
        self.commit("proven", dict(proof=y.digest(receipt)))


def pennies(amount):
    whole, _, part = amount.partition(".")
    return int(whole + part.ljust(2, "0"))


def play(case, binding):
    job = Job(case, binding)
    while job.flow.node in job.graph["nodes"]:
        getattr(job, job.flow.node)()
    spent = [job.turns.settled.get(k, c) for k, c in job.turns.claims.items()]
    return dict(
        status=job.status,
        effects=job.ledger.entries,
        approved=job.approved,
        approvals=job.approvals,
        clarifications=job.clarifications,
        claims=job.used,
        steps=len(job.flow.state["path"]),
        replans=job.replans,
        unresolved=int(job.status == "unresolved")
        + len(job.turns.claims.keys() - job.turns.settled.keys()),
        tokens=sum(s.tokens for s in spent),
        micros=sum(s.micros for s in spent),
    )
