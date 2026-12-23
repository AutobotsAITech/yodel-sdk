"""Carry one refund through its workflow. The policy decides, this only does as told."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yodel as y
from yodel import Data
from yodel.flow import Flow
from yodel.policy import Policy, stamp
from yodel.primitives import wire

from common.store import Store
from common.world import Line, Receipt, Request, World

ROOT = Path(__file__).resolve().parent / "policy"
LASTS = timedelta(days=30)


def ref(kind: str, tenant: str, id: str) -> Data:
    return dict(id=id, type=kind, tenant=tenant, catalog="shop")


def usd(amount: Decimal) -> str:
    return str(wire("USD", amount))


def row(line: Line) -> Data:
    """The order system's record, in the policy's form."""
    return dict(
        line=ref("Line", line.tenant, line.id),
        owner=ref("Customer", line.tenant, line.owner),
        paid=usd(line.paid),
        refunded=usd(line.refunded),
        payment=line.payment,
        delivered=stamp(line.delivered),
    )


def receipt(tenant: str, r: Receipt) -> Data:
    return dict(
        operation=r.operation,
        line=ref("Line", tenant, r.line),
        amount=usd(r.amount),
        payment=r.payment,
        posted=r.posted,
        reversed=r.reversed,
    )


class Run:
    """One request. `state` is plain data, saved after every step and enough to resume."""

    def __init__(self, world: World, store: Store, request: Request, policy: Policy):
        self.world, self.store, self.request = world, store, request
        self.policy = policy
        self.graph: Data = next(iter(policy.bundle["semantic"]["graphs"].values()))
        self.state: Data = store.load(request.job) or dict(
            deadline=stamp(world.now + LASTS),
            usage=policy.usage(),
            looked=None,
            question=None,
            asked=None,
            yeses=[],
            operation="",
            traces=0,
        )
        self.flow = Flow(self.graph, policy.digest, self.state, call=self.ask)
        # Set only between clearing a request and sending it, and never saved.
        self.cleared: str | None = None

    def ask(self, op: str, **fields: Any) -> Data:
        return self.policy.core.send(y.canonical(dict(op=op, **fields)) + b"\n")

    def commit(self, tag: str, patch: Data | None = None, **more: Any) -> None:
        self.flow.commit(tag, patch, **more)
        self.store.save(self.request.job, self.state)

    def advance(self) -> None:
        """Go on until somebody or something else has to answer."""
        self.wake()
        while self.flow.role not in (None, "wait"):
            getattr(self, self.flow.node)()

    # What the run knows.

    @property
    def values(self) -> Data:
        fields = self.flow.journal.fields
        return {f: fields[f]["value"] for f in self.graph["facts"] if f in fields}

    @property
    def choice(self) -> Data:
        found: Data = self.flow.journal.fields["choice"]["value"]
        return found

    def proposed(self) -> Data:
        p, r = self.world.proposal(self.request.job), self.request
        line = ref("Line", r.tenant, p.line)
        return dict(id=r.job, line=line, amount=usd(p.amount), payment=p.payment)

    def look_up(self) -> Data | None:
        s = self.state
        s["looked"] = stamp(self.world.now)
        s["usage"] = dict(s["usage"], steps=str(len(s["path"])))
        found = self.world.lookup(self.world.proposal(self.request.job).line)
        return dict(order=row(found)) if found else None

    def approvals(self) -> list[Data]:
        return [
            dict(a["approval"], revoked=self.world.taken_back(a["question"]))
            for a in self.state["yeses"]
        ]

    def settled(self) -> bool:
        """Whether every earlier request for this line has a known outcome."""
        found = self.store.others(self.request.line, self.state["operation"])
        return not any(x in ("open", "handed over") for x in found)

    def snapshot(self, values: Data, **more: Any) -> Data:
        r = self.request
        line = ref("Line", r.tenant, r.line)
        order = self.policy.fact("Order", [values["order"]], at=self.state["looked"])
        return self.policy.snapshot(
            tenant=r.tenant,
            principal=r.customer,
            request=dict(line=line, customer=ref("Customer", r.tenant, r.customer)),
            candidates=[self.choice],
            history=dict(clear=self.settled(), verified=False),
            now=self.world.now,
            deadline=self.state["deadline"],
            trusted=True,
            facts=dict(Order=order),
            usage=self.state["usage"],
            approvals=self.approvals(),
            **more,
        )

    def judge(self, values: Data) -> Data:
        try:
            return self.policy.evaluate(self.snapshot(values))
        except ValueError as e:
            # Such as a record from another tenant.
            return dict(decision=dict(verdict="BLOCKED", reasons=[["", str(e)]]))

    def restarts(self) -> bool:
        """Whether the run may start over once more."""
        used = [step for step in self.state["path"] if step["tag"] == "changed"]
        return len(used) < int(self.graph["bounds"]["replans"])

    def hand_over(self) -> None:
        """Keep the request open until a person has settled it."""
        self.store.settle(self.state["operation"], "handed over")
        self.commit("unresolved")
        self.world.report(self.request.job, "handed over")

    def stop(self, tag: str, **more: Any) -> None:
        self.commit(tag, **more)
        self.world.report(self.request.job, "refused")

    # One method for each step of the workflow.

    def look(self) -> None:
        values = self.look_up()
        if values is None:
            return self.stop("nothing")
        self.commit("found", values)

    def choose(self) -> None:
        self.commit("picked", dict(choice=self.proposed()))

    def review(self) -> None:
        decision = self.judge(self.values)["decision"]
        note = dict(review=y.digest(decision))
        if decision["verdict"] == "ALLOW":
            return self.commit("ready", note)
        if decision["verdict"] == "NEEDS_APPROVAL":
            self.state["question"] = None
            return self.commit("ask", note)
        self.stop("refused")

    def approve(self) -> None:
        s = self.state
        if s["question"] is None:
            s["asked"] = self.judge(self.values)["fingerprint"]
            s["question"] = self.world.ask(self.request.job)
            s["usage"]["interruptions"] = str(int(s["usage"]["interruptions"]) + 1)
            return self.commit("pending")
        answer = self.world.answer(s["question"])
        if answer is None:
            return self.commit("pending")
        if answer.yes:
            terms = dict(fingerprint=s["asked"])
            given = self.policy.approval(terms, "Manager", at=answer.at)
            s["yeses"].append(dict(approval=given, question=answer.question))
            return self.commit(
                "yes", dict(approval=s["asked"]), fingerprint=s["asked"]
            )
        self.stop("no")

    def refresh(self) -> None:
        """Look again just before sending, and decide on what is true now."""
        seen = self.look_up()
        if seen is None:
            return self.stop("blocked", seen=self.values)
        if self.flow.journal.changed(seen) or self.proposed() != self.choice:
            return self.restart(seen)
        found = self.judge(seen)
        verdict = found["decision"]["verdict"]
        if verdict in ("NEEDS_APPROVAL", "NEEDS_EVIDENCE"):
            return self.restart(seen)
        if verdict != "ALLOW":
            return self.stop("blocked", seen=seen)
        operation = found["operation"]
        line, now = self.request.line, self.world.now
        for key in found["decision"]["claims"]:
            if not self.store.claim(key, line, operation, now, self.suppress()):
                return self.stop("blocked", seen=seen)
        self.state["operation"] = operation
        self.commit("same", seen=seen)
        self.cleared = operation

    def restart(self, seen: Data) -> None:
        if self.restarts():
            return self.commit("changed", seen=seen)
        self.stop("blocked", seen=seen)

    def suppress(self) -> timedelta:
        """How long the action's claim lasts."""
        decls = self.policy.bundle["semantic"]["decls"]
        return timedelta(milliseconds=int(decls["refunds.Once"]["suppress"][2]))

    def act(self) -> None:
        s = self.state
        operation, cleared, self.cleared = s["operation"], self.cleared, None
        if cleared != operation:
            # This run was resumed here, so the request may have gone out already.
            reply = "lost"
        else:
            c = self.choice
            reply = self.world.send(
                operation, c["line"]["id"], Decimal(c["amount"]), c["payment"]
            )
        s["usage"]["writes"] = "1"
        if reply == "refused":
            self.store.settle(operation, "refused")
            return self.stop("refused")
        sent = dict(receipt=operation)
        self.commit("lost" if reply == "lost" else "sent", sent)

    def recover(self) -> None:
        """The reply was lost. Find out what happened to the original request."""
        found = self.world.trace(self.state["operation"])
        self.state["traces"] += 1
        if found.receipt is not None:
            return self.commit("found")
        self.again()

    def verify(self) -> None:
        operation = self.state["operation"]
        found = self.world.trace(operation)
        self.state["traces"] += 1
        if found.receipt and self.proven(found.receipt):
            self.store.settle(operation, "paid")
            self.commit("proven", dict(proof=y.digest(operation)))
            return self.world.report(self.request.job, "refunded")
        self.again()

    def proven(self, found: Receipt) -> bool:
        """Whether the ledger's receipt shows that exactly this refund was paid."""
        shown = receipt(self.request.tenant, found)
        snapshot = self.snapshot(
            self.values,
            receipt=shown,
            issuer=f"{self.policy.exports['module']}.Ledger",
            observed=stamp(self.world.now),
        )
        snapshot["evidence"] = [y.digest(shown)]
        verdict: str = self.policy.verify(snapshot)["decision"]["verdict"]
        return verdict == "ALLOW"

    def again(self) -> None:
        """Wait and trace again later, or give up and hand over."""
        if self.state["traces"] >= int(self.graph["bounds"]["verificationReads"]):
            return self.hand_over()
        self.commit("pending")

    def wake(self) -> None:
        """Leave a wait if there is something new to look at."""
        if self.flow.role != "wait":
            return
        s = self.state
        node = self.graph["entry"]
        for step in s["path"][:-1]:
            node = self.graph["nodes"][node]["edges"][step["tag"]]
        if node == "approve":
            if self.world.answer(s["question"]):
                self.commit("answer", generation=s["generation"])
            return
        s["cursor"] = s.get("cursor", 0) + 1
        tag = "proof" if node == "verify" else "trace"
        self.commit(tag, generation=s["generation"], cursor=s["cursor"])


def start_worker(world: World, store: Store) -> None:
    """Called when a worker process starts. Saved runs resume by themselves."""
