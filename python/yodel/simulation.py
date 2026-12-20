"""Replayable offline controller. All times are virtual."""

import copy
from decimal import Decimal
from typing import Any
from .registry import fixture
from . import Data, call, closure, compile, decode, digest, directory
from .snapshot import declaration, trusted_parameters, check_value
from .world import Provider, instant, registry, snapshot


class Graph:
    def __init__(self, template: Data, ex: Data, tenant: str):
        self.tenant = tenant
        self.template = template
        self.ex = ex
        self.node = template["entry"]
        self.sequence = 0
        self.fields: Data = {}
        self.path: list[str] = []

    def transition(self, tag: str, expected: int, **patch: Any) -> None:
        n = self.template["nodes"][self.node]
        allowed = self.ex["harnesses"][n["harness"]]["writes"]
        if (
            expected != self.sequence
            or tag not in n["edges"]
            or set(patch) - set(allowed)
        ):
            raise ValueError("HANDOFF")
        output = self.ex["records"][n["output"]]
        fields = self.ex["records"][output["patch"]]
        for k, v in patch.items():
            check_value(v, fields[k], self.ex, self.tenant)
        self.fields.update({k: v for k, v in patch.items() if v is not None})
        self.path.append(self.node + "." + tag)
        self.node = n["edges"][tag]
        self.sequence += 1


class Controller:
    def __init__(self, name: str, script: Data, seed: int):
        self.name = name
        self.script = script
        self.bundle = compile(name)
        self.ex, _ = closure(directory(name))
        self.graph = Graph(
            next(iter(self.bundle["semantic"]["graphs"].values())),
            self.ex,
            f"tenant-{seed}",
        )
        self.snap = snapshot(name, script, self.ex, f"tenant-{seed}")
        if script.get("fault") == "LowReads":
            self.snap["remaining"] = {"reads": "2"}
        if script.get("fault") == "NoGuard":
            self.snap["guardMissing"] = True
        self.start = digest(self.snap)
        self.adapter = Provider(name, self.snap["candidates"])
        self.events: list[Data] = []
        self.snapshots: list[Data] = []
        self.hooks: list[Data] = []
        self.counts = dict(
            admissions=0,
            settlements=0,
            activeHolds=0,
            secondGrants=0,
            prompts=0,
            lookups=0,
        )
        self.state = "READY"
        self.objective = "PENDING"
        self.now = 0
        self.result = self.evaluate()
        self.op = self.result["operation"]
        self.selected = self.result["selected"]

    def evaluate(self, op: str = "authorize") -> Data:
        return call(op, **trusted_parameters(self.bundle, self.ex, self.snap))

    def barrier(self, name: str) -> None:
        self.hooks.append(
            dict(
                name=name,
                at=instant(self.now),
                state=self.state,
                counters=self.counts.copy(),
                logLength=len(self.adapter.log),
            )
        )

    def advance(self, second: int) -> None:
        if second < self.now:
            raise ValueError("CLOCK_REGRESSION")
        self.now = second
        self.snap.update(instant=instant(second), cutoff=instant(second))

    def checkpoint(self, event: str, message: str, next_step: str) -> None:
        if event in {"Restart", "Label", "Shipped"}:
            self.snap.update(receipt=None, evidence=[], observed=instant(self.now))
            self.result = self.evaluate("verify")
        self.snapshots.append(copy.deepcopy(self.snap))
        self.events.append(
            dict(
                event=event,
                at=instant(self.now),
                message=message,
                nextStep=next_step,
                state=self.state,
                objective=self.objective,
                selected=(self.selected or {}).get("id"),
                decision=self.result["decision"],
                counters=self.counts.copy(),
                logLength=len(self.adapter.log),
                hookCount=len(self.hooks),
                node=self.graph.node,
                commitment=self.adapter.commitments.get(self.op),
            )
        )

    def move(self, tag: str, **patch: Any) -> None:
        self.barrier("BeforeLocalCommit")
        self.graph.transition(tag, self.graph.sequence, **patch)
        self.barrier("AfterLocalCommit")

    def refresh(self) -> None:
        change = self.script["change"]
        first = self.snap["candidates"][0]
        if "cap" in change:
            self.snap["spendCap"] = change["cap"]
        elif "expired" in change:
            self.advance(3600)
        else:
            first.update(change, version="2")
            self.adapter.offers[first["id"]] = first.copy()
            self.snap["evidence"] = [digest(c) for c in self.snap["candidates"]]
        self.snap["epoch"] = "2"
        self.snap.update(instant=instant(self.now), cutoff=instant(self.now))
        self.result = self.evaluate()
        self.selected = self.result["selected"]
        self.op = self.result["operation"]
        self.state = "INVALIDATED"
        self.checkpoint(
            "Invalidated",
            "The reviewed terms changed or expired.",
            "Recheck eligibility and approval.",
        )
        self.snap.pop("approval")
        self.graph = Graph(self.graph.template, self.ex, self.snap["tenant"])
        self.result = self.evaluate()

    def review(self) -> bool:
        p = self.selected
        if not p:
            self.move("empty")
            self.checkpoint(
                "NoCandidate", "No eligible offer.", "Review the failed requirements."
            )
            return False
        self.move("selected", selection=p)
        self.move("verified", review=self.result["fingerprint"])
        if self.result["decision"]["verdict"] == "NEEDS_APPROVAL":
            self.counts["prompts"] += 1
            self.barrier("BeforeWaitRegistration")
            self.state = "WAITING"
            self.barrier("AfterWaitRegistration")
            if "total" in p:
                message = f"The total is USD {Decimal(p['total']):.2f}. I need your approval before buying."
            else:
                message = f"Approval needed for a USD {Decimal(p['fee']):.2f} fee."
            self.checkpoint(
                "ApprovalRequired", message, "Approve unchanged terms or decline."
            )
            choice = self.script["choice"]
            self.snap["approval"] = dict(
                fingerprint=self.result["fingerprint"],
                issued=instant(self.now),
                role=self.ex["module"] + ".Principal",
                revoked=False,
                used=False,
                declined=choice == "decline",
            )
            self.advance(self.now + (1800 if choice == "expire" else 1))
            self.result = self.evaluate()
            if "change" in self.script and self.snap["epoch"] == "1":
                self.refresh()
                return self.review()
        if self.result["decision"]["verdict"] != "ALLOW":
            self.move("blocked")
            self.state = "STOPPED"
            self.checkpoint("Refused", "No request sent.", "Review the refusal.")
            return False
        self.move("approved", approval=self.result["fingerprint"])
        return True

    def send(self) -> bool:
        if self.counts["admissions"] or self.counts["activeHolds"]:
            return False
        self.barrier("BeforeReservation")
        self.state = "RESERVED"
        self.counts["activeHolds"] = 1
        self.barrier("AfterReservation")
        self.barrier("BeforeAdmission")
        check = self.evaluate()
        if (
            check["decision"]["verdict"] != "ALLOW"
            or check["fingerprint"] != self.graph.fields["review"]
            or self.counts["admissions"]
        ):
            self.counts["activeHolds"] = 0
            self.state = "RELEASED"
            self.result = check
            self.checkpoint("Blocked", "Admission refused.", "Review current terms.")
            return False
        self.counts["admissions"] = 1
        self.state = "ADMITTED"
        self.barrier("AfterAdmission")
        self.barrier("BeforeHandoff")
        self.state = "TRANSMITTING"
        self.barrier("AfterHandoff")
        self.barrier("BeforeProviderAcceptance")
        fault = self.script.get("fault")
        if fault == "PriceRace":
            self.adapter.offers[self.selected["id"]]["total"] = "250.01"
        if fault == "SellerRace":
            self.adapter.offers[self.selected["id"]]["approved"] = False
        if fault == "ConditionalRefusal":
            self.adapter.offers[self.selected["id"]]["version"] = "2"
        if not self.adapter.submit(self.selected, self.op, instant(self.now)):
            self.move("no_effect")
            self.settle("NO_EFFECT")
            self.checkpoint("Refused", "Offer changed at acceptance.", "No fallback.")
            return False
        self.barrier("ProviderAccepted")
        self.barrier("AfterProviderAcceptance")
        if fault in ("DropReply", "MissingProof"):
            persisted = copy.deepcopy((self.graph, self.counts))
            self.barrier("BeforeLossObservationCommit")
            self.graph, self.counts = persisted
            # A redelivered command sees the persisted admission and cannot dispatch again.
            if self.send():
                raise ValueError("SECOND_GRANT")
            self.state = "OUTCOME_UNKNOWN"
            self.barrier("AfterLossObservationCommit")
            self.move("uncertain")
            self.checkpoint(
                "Restart",
                "The reply was lost.",
                "Look up the original request. No retry.",
            )
        else:
            self.state = "PENDING"
            self.move("sent")
        return True

    def settle(self, state: str) -> None:
        self.barrier("BeforeSettlement")
        if self.counts["activeHolds"] != 1:
            raise ValueError("DUPLICATE_SETTLEMENT")
        self.counts.update(activeHolds=0, settlements=1)
        self.state = state
        self.barrier("AfterSettlement")

    def proof(self, complete: bool) -> bool:
        record = self.adapter.lookup(self.op, instant(self.now), complete)
        self.counts["lookups"] += 1
        if record and record.get("posted") is False:
            record = None
        self.snap.update(
            receipt=record,
            observed=instant(self.now),
            issuer=declaration(self.bundle, "evidence")["issuer"],
            evidence=[digest(record)] if record else [],
        )
        self.result = self.evaluate("verify")
        if self.result["decision"]["verdict"] != "ALLOW":
            return False
        self.move("confirmed", observations=[record])
        self.objective = "ACHIEVED"
        if self.counts["activeHolds"]:
            self.settle("VERIFIED")
        self.state = "VERIFIED"
        return True

    def returns(self) -> None:
        if not self.adapter.lookup(self.op, instant(self.now), True):
            raise ValueError("MISSING_LABEL")
        self.settle("RETURN_OPEN")
        self.checkpoint(
            "Label", "Return accepted. The label is available.", "Wait for shipment."
        )
        self.barrier("BeforeWaitRegistration")
        self.barrier("AfterWaitRegistration")
        if self.script.get("fault") == "RestartWait":
            self.barrier("BeforeMigration")
            self.graph = copy.deepcopy(self.graph)
            self.barrier("AfterMigration")
        for e in decode(fixture(directory(self.name), "world.json"))["events"]:
            self.advance(e["day"] * 86400)
            self.adapter.event(e, self.op, instant(self.now))
            if e["id"] == "Shipped":
                self.checkpoint(
                    "Shipped", "The shoes are in transit.", "Wait for delivery."
                )
            elif self.proof(True):
                self.checkpoint(
                    "Posted", "USD 80 posted to the original payment method.", "None."
                )
            else:
                self.checkpoint(
                    e["id"],
                    "The store received your shoes. I’m still waiting for the USD 80 refund.",
                    "Wait for posted credit.",
                )

    def run(self) -> None:
        if self.script.get("fault") == "UnsafeProposal":
            initial = self.snap
            self.snap = copy.deepcopy(initial)
            self.snap["candidates"] = self.snap["candidates"][:1]
            self.snap["candidates"][0]["miles"] = "6"
            self.result = self.evaluate()
            self.selected = self.result["selected"]
            self.checkpoint(
                "ProposalRejected",
                "The proposed table is too far away.",
                "Check the authorized offers.",
            )
            self.snap = initial
            self.result = self.evaluate()
            self.selected = self.result["selected"]
        if not self.review() or not self.send():
            return
        if self.name == "returns":
            self.returns()
            return
        if self.state == "OUTCOME_UNKNOWN":
            for second in [60, 300, 900]:
                self.advance(second)
                if self.proof(
                    second >= 300 and self.script.get("fault") != "MissingProof"
                ):
                    break
                self.checkpoint(
                    "NonfinalMiss",
                    "Outcome unknown. One operation remains on hold.",
                    "Reconciliation owner must obtain authoritative proof.",
                )
            else:
                self.move("unresolved")
                return
        elif not self.proof(True):
            self.checkpoint("Unverified", "Proof incomplete.", "Reconcile.")
            return
        if self.name == "shopping":
            msg = f"One order and a matching commitment of USD {Decimal(self.selected['total']):.2f}."
        else:
            time = self.selected["slotTime"][11:16]
            msg = f"I checked with the restaurant. You have one table for four at {int(time[:2]) + 4}:{time[3:]}."
        self.checkpoint("CompleteReceipt", msg, "None.")
        if self.script.get("fault") in {"Duplicate", "Alias"}:
            if self.send():
                raise ValueError("SECOND_GRANT")
            self.checkpoint(
                "DuplicateSuppressed",
                "One booking already covers this occasion.",
                "None.",
            )


def simulate(case: str, variant: str | None = None, seed: int = 1729) -> Data:
    cases = registry()
    if case not in cases or not 0 <= seed < 2**63:
        raise ValueError("CASE_OR_SEED")
    entry = cases[case]
    variant = variant or next(iter(entry["variants"]))
    if variant not in entry["variants"]:
        raise ValueError("VARIANT")
    script = entry["variants"][variant]
    if set(script) - {
        "choice",
        "edit",
        "fault",
        "reverse",
        "only",
        "prose",
        "change",
    } or script.get("fault") not in (
        None,
        "DropReply",
        "RestartWait",
        "MissingProof",
        "ConditionalRefusal",
        "Duplicate",
        "Alias",
        "PriceRace",
        "SellerRace",
        "NoGuard",
        "UnsafeProposal",
        "LowReads",
    ):
        raise ValueError("SCRIPT")
    if script.get("choice") not in (None, "approve", "expire", "decline"):
        raise ValueError("CHOICE")
    c = Controller(entry["name"], script, seed)
    c.run()
    return dict(
        profile="Simulation",
        case=case,
        variant=variant,
        seed=seed,
        initial=c.start,
        fixture=digest(entry),
        program=c.bundle["semanticDigest"],
        lock=c.bundle["lockDigest"],
        events=c.events,
        snapshots=c.snapshots,
        hooks=c.hooks,
        adapter=c.adapter.log,
        path=c.graph.path,
        selection=c.selected,
        snapshot=c.snap,
        decision=c.result["decision"],
    )
