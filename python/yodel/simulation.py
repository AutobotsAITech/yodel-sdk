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
        # Committed steps, with the metadata of each wake, for replay.
        self.path: list[Data] = []
        self.generation = 0

    def tool(self, name: str) -> None:
        node = self.template["nodes"].get(self.node, {})
        harness = self.ex["harnesses"].get(node.get("harness"), {})
        if name not in node.get("tools", []) or name not in harness.get("tools", []):
            raise ValueError("UNDECLARED_TOOL")

    def transition(
        self,
        tag: str,
        expected: int,
        wake: Data | None = None,
        changed: list[str] | None = None,
        **patch: Any,
    ) -> None:
        """Commit one result. `wake` holds the generation of the wait that ended,
        and a newer cursor for a probe. `changed` lists the facts that a refresh
        found to be different. Neither is workflow state.
        """
        n = self.template["nodes"][self.node]
        allowed = self.ex["harnesses"][n["harness"]]["writes"]
        if (
            expected != self.sequence
            or tag not in n["edges"]
            or set(patch) - set(allowed)
            or set(wake or {}) - {"generation", "cursor"}
        ):
            raise ValueError("HANDOFF")
        given = {k: v for k, v in patch.items() if v is not None}
        step = dict(wake or {}, tag=tag)
        if changed is not None:
            step["changed"] = changed
        try:
            state = call(
                "validatePath",
                graph=self.template,
                path=[*self.path, step],
                patch=sorted(given),
            )
        except ValueError as e:
            raise ValueError(f"HANDOFF {e}") from None
        output = self.ex["records"][n["output"]]
        fields = self.ex["records"][output["patch"]]
        for k, v in patch.items():
            check_value(v, fields[k], self.ex, self.tenant)
        result = n.get("results", {}).get(tag, {})
        if result.get("means") == "restart":
            self.fields = {}
        for k in result.get("invalidates", []):
            self.fields.pop(k, None)
        self.fields.update(given)
        self.path.append(step)
        self.generation = state["generation"]
        self.node = n["edges"][tag]
        self.sequence += 1


class Controller:
    def __init__(self, name: str, script: Data, seed: int, tenant: str | None = None):
        self.name = name
        self.script = script
        self.bundle = compile(name)
        self.ex, _ = closure(directory(name))
        self.graph = Graph(
            next(iter(self.bundle["semantic"]["graphs"].values())),
            self.ex,
            tenant or f"tenant-{seed}",
        )
        self.snap = snapshot(name, script, self.ex, tenant or f"tenant-{seed}")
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
        self.stage = "start"
        self.nodes: list[Data] = []
        self.cursor = 0
        self.progress = 0
        self.refs: Data = {}
        self.closed: int | None = None
        self.world = decode(fixture(directory(name), "world.json"))
        self.adapter.capture = self.world.get("capture", "")
        self.updates = script.get("updates", self.world.get("events", []))
        self.counts.update(updates=0, deadlineWakes=0)
        self.intake: Data = {}
        self.signals: Data = {}
        self.revision = 1
        self.last_progress = 0
        self.stopped = ""
        self.scenario = ""

    def inject(self, scenario: str) -> None:
        self.scenario = scenario
        self.adapter.no_send = scenario == "admitted"
        if scenario in {
            "accepted",
            "partial",
            "mismatch",
            "conflict",
            "stale",
            "cancel",
        }:
            self.script = dict(self.script, fault="DropReply")
        if scenario == "canary":
            try:
                self.graph.tool("Undeclared")
            except ValueError:
                self.barrier("ToolRefused")
            else:
                raise ValueError("UNSAFE_TOOL")

    def signal(self, event: str, kind: str, at: int) -> bool:
        if (
            kind not in {"heartbeat", "progress", "withdraw", "cancel", "correct"}
            or at < self.now
        ):
            raise ValueError("SIGNAL")
        if event in self.signals:
            if self.signals[event] != [kind, at]:
                raise ValueError("EVENT_REUSE")
            return False
        self.signals[event] = [kind, at]
        if kind == "progress":
            self.last_progress = at
        if kind in {"withdraw", "correct", "cancel"}:
            if kind == "correct":
                self.revision += 1
            self.stopped = kind
            self.snap.pop("approvals", None)
            if not self.counts["activeHolds"]:
                self.stage = "done"
        return True

    def evaluate(self, op: str = "authorize") -> Data:
        self.snap["usage"].update(
            elapsedSeconds=str(self.now),
            interruptions=str(self.counts["prompts"]),
            writes=str(self.counts["admissions"]),
            lookups=str(self.counts["lookups"]),
            updates=str(self.counts.get("updates", 0)),
        )
        if "spend" in self.snap["usage"]:
            self.snap["usage"]["spend"] = next(
                iter(self.adapter.commitments.values()), "0"
            )
        return self.reevaluate(op)

    def reevaluate(self, op: str = "authorize") -> Data:
        """Repeat the last decision with the usage it was made with."""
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
        g = self.graph
        n = g.template["nodes"][g.node]
        node = dict(
            node=g.node,
            expected=g.sequence,
            tools=n["tools"],
            harness=n["harness"],
            schema=n["output"],
            projection=copy.deepcopy(g.fields),
            version=self.snap["epoch"],
            checks=self.result["decision"],
            tag=tag,
            patch=copy.deepcopy(patch),
        )
        g.transition(tag, g.sequence, **patch)
        self.nodes.append(node)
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
        self.snap.pop("approvals")
        self.graph = Graph(self.graph.template, self.ex, self.snap["tenant"])
        self.result = self.evaluate()

    def review(self) -> str:
        p = self.selected
        if not p:
            self.move("empty")
            self.checkpoint(
                "NoCandidate", "No eligible offer.", "Review the failed requirements."
            )
            return "done"
        self.move("selected", selection=p)
        return "verify_selection"

    def verify_selection(self) -> str:
        p = self.graph.fields["selection"]
        self.result = self.evaluate()
        if self.result["selected"] != p:
            raise ValueError("STALE_SELECTION")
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
            return "answer"
        return self.permission()

    def answer(self) -> str:
        choice = self.script["choice"]
        self.snap["approvals"] = [
            dict(
                fingerprint=self.result["fingerprint"],
                issued=instant(self.now),
                role=self.ex["module"] + ".Principal",
                revoked=False,
                used=False,
                declined=choice == "decline",
            )
        ]
        self.advance(self.now + (1800 if choice == "expire" else 1))
        self.result = self.evaluate()
        if "change" in self.script and self.snap["epoch"] == "1":
            self.refresh()
            return "review"
        return self.permission()

    def permission(self) -> str:
        if self.result["decision"]["verdict"] != "ALLOW":
            self.move("blocked")
            self.state = "STOPPED"
            self.checkpoint("Refused", "No request sent.", "Review the refusal.")
            return "done"
        self.move("approved", approval=self.result["fingerprint"])
        return "send"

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
            if self.adapter.no_send:
                self.checkpoint(
                    "Excluded",
                    "The sender was fenced before handoff.",
                    "No replacement.",
                )
                return False
            self.checkpoint("Refused", "Offer changed at acceptance.", "No fallback.")
            return False
        self.barrier("ProviderAccepted")
        self.barrier("AfterProviderAcceptance")
        if self.adapter.uncertain or fault in ("DropReply", "MissingProof"):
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
        self.objective = "CANCELLED" if self.stopped else "ACHIEVED"
        if self.counts["activeHolds"]:
            self.settle("VERIFIED")
        self.state = "VERIFIED"
        return True

    def intake_line(self) -> str:
        lines = self.script.get("lines", [self.world["subject"]])
        self.intake = dict(
            candidates=lines,
            coverage="complete",
            resolver="exact-1",
            reads=1,
            evidence=digest(lines),
            cursor=0,
        )
        if not lines:
            self.snap["facts"]["Current"]["rows"] = []
            self.snap.update(candidates=[], evidence=[digest(lines)])
            self.result = self.evaluate()
            self.selected = None
            self.state = "INTAKE"
            self.checkpoint("NoMatch", "No matching order line.", "Check the order.")
            return "done"
        if len(lines) > 1:
            self.state = "INTAKE"
            self.counts["prompts"] += 1
            self.checkpoint("Clarify", "Which order line?", "Select a line.")
            return "choose"
        return self.choose(lines[0])

    def choose(self, line: str) -> str:
        if line not in self.intake["candidates"] or line != self.snap["subject"]["id"]:
            raise ValueError("UNRESOLVED")
        self.intake.update(chosen=line)
        self.state = "READY"
        return "review"

    def opening(self) -> str:
        if self.script.get("existing"):
            self.adapter.existing(self.selected, self.op)
            self.move("sent")
            return "label"
        if "admitAt" in self.script:
            self.advance(self.script["admitAt"])
            self.result = self.evaluate()
            if self.now >= self.world["eligibleUntil"]:
                self.state = "STOPPED"
                self.checkpoint(
                    "Expired", "The return window expired.", "No request sent."
                )
                return "done"
        if self.scenario == "revoke":
            self.state = "STOPPED"
            self.checkpoint("Revoked", "Authority revoked.", "No request sent.")
            return "done"
        if not self.send():
            return "done"
        if self.state == "OUTCOME_UNKNOWN":
            if self.scenario == "cancel":
                self.signal("cancel", "cancel", self.now)
            return "recover"
        return "label" if self.name == "returns" else "proof"

    def recover(self) -> str:
        self.advance([60, 300, 900][self.counts["lookups"]])
        complete = self.now >= 300 and self.script.get("fault") != "MissingProof"
        if self.name == "returns":
            self.result = self.evaluate("verify")
            self.counts["lookups"] += 1
            if self.adapter.lookup(self.op, instant(self.now), complete):
                self.settle("RETURN_OPEN")
                if self.stopped:
                    self.objective = "CANCELLED"
                    self.checkpoint(
                        "ReturnFound",
                        "A return was opened before cancellation.",
                        "No new work.",
                    )
                    return "done"
                self.checkpoint(
                    "ReturnFound", "One return is open.", "Retrieve the label."
                )
                return "label"
        elif self.proof(complete):
            return self.completed()
        self.checkpoint(
            "NonfinalMiss",
            "Outcome unknown. One operation remains on hold.",
            "Reconciliation owner must obtain authoritative proof.",
        )
        if self.counts["lookups"] == 3:
            self.move("unresolved")
            return "done"
        return "recover"

    def label(self) -> str:
        if self.script.get("delayed"):
            self.advance(900)
        if not self.adapter.lookup(self.op, instant(self.now), True):
            raise ValueError("MISSING_LABEL")
        self.counts["lookups"] += 1
        if self.counts["activeHolds"]:
            self.settle("RETURN_OPEN")
        if not self.adapter.label or not self.adapter.return_id:
            raise ValueError("MISSING_LABEL")
        self.state = "RETURN_OPEN"
        p = self.selected
        self.refs = dict(
            order=p["order"]["id"],
            line=p["line"]["id"],
            payment=p["payment"]["id"],
            capture=self.adapter.capture,
            fee=p["fee"],
            merchantReturn=self.adapter.return_id,
            label=self.adapter.label,
        )
        if self.script.get("paid"):
            self.cursor = len(self.updates)
            self.adapter.event(self.updates[-1], self.op, instant(self.now))
            return self.payment("ExistingCredit")
        self.checkpoint(
            "Label", "Return accepted. The label is available.", "Wait for shipment."
        )
        self.barrier("BeforeWaitRegistration")
        self.barrier("AfterWaitRegistration")
        return "update"

    def payment(self, tag: str = "Posted") -> str:
        proof = self.adapter.balance(self.op)
        record = self.adapter.lookup(self.op, instant(self.now), True)
        self.snap.update(
            receipt=record if record and record["posted"] else None,
            observed=instant(self.now),
            issuer=declaration(self.bundle, "evidence")["issuer"],
            evidence=[digest(record)] if record else [],
        )
        self.result = self.evaluate("verify")
        if self.closed is not None:
            tag = "Correction" if self.objective == "ACHIEVED" else "LateEvidence"
            self.checkpoint(
                tag,
                "New payment evidence after closure.",
                "Review the linked evidence.",
            )
            self.events[-1]["corrects"] = self.closed
        elif self.result["decision"]["verdict"] == "ALLOW":
            self.move("confirmed", observations=[record])
            self.state = "VERIFIED"
            self.objective = "ACHIEVED"
            self.closed = len(self.events)
            self.checkpoint(
                tag, "USD 80 posted to the original payment method.", "None."
            )
        else:
            reason = proof["reason"]
            self.checkpoint(
                reason,
                {
                    "WrongDestination": "Payment does not match the original capture or destination.",
                    "Partial": f"USD {Decimal(8000 - proof['net']) / 100:.2f} outstanding.",
                    "Reversed": "The credit was reversed.",
                    "Incomplete": "Payment coverage is incomplete.",
                    "Pending": "The merchant reported a refund. Payment is pending.",
                    "Conflict": "Payment records conflict.",
                }[reason],
                "Reconcile payment evidence.",
            )
        self.events[-1]["payment"] = proof
        return (
            "update"
            if self.cursor < len(self.updates) or self.closed is None
            else "done"
        )

    def update(self) -> str:
        e = self.updates[self.cursor] if self.cursor < len(self.updates) else None
        if self.closed is None and (
            not e or e["day"] * 86400 >= self.world["deadline"]
        ):
            self.advance(self.world["deadline"])
            self.result = self.evaluate("verify")
            self.counts["deadlineWakes"] += 1
            self.state = "CLOSED"
            self.objective = "EXPIRED"
            self.closed = len(self.events)
            self.checkpoint(
                "Deadline", "Payment proof missing at expiry.", "No further requests."
            )
            return "update" if e else "done"
        if not e:
            return "done"
        self.cursor += 1
        self.advance(e["day"] * 86400)
        if e in self.adapter.ledger:
            return "update"
        if self.counts["updates"] >= 16:
            self.checkpoint("Exhausted", "Update limit reached.", "Reconcile manually.")
            return "done"
        self.counts["updates"] += 1
        self.adapter.event(e, self.op, instant(self.now))
        if e["id"] not in {"Delivered", "Shipped"}:
            return self.payment()
        rank = 2 if e["id"] == "Delivered" else 1
        if rank > self.progress and self.closed is None:
            self.progress = rank
            if rank == 1:
                self.checkpoint(
                    "Shipped", "The shoes are in transit.", "Wait for delivery."
                )
            else:
                self.snap.update(
                    receipt=None, observed=instant(self.now), evidence=[digest(e)]
                )
                self.result = self.evaluate("verify")
                self.checkpoint(
                    "Delivered",
                    "The store received your shoes. I’m still waiting for the USD 80 refund.",
                    "Wait for posted credit.",
                )
        return "update"

    def start_run(self) -> str:
        if self.name == "returns":
            return self.intake_line()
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
        return "review"

    def finish_proof(self) -> str:
        if not self.proof(True):
            self.checkpoint("Unverified", "Proof incomplete.", "Reconcile.")
            return "done"
        return self.completed()

    def completed(self) -> str:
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

        return "done"

    def step(self) -> None:
        actions = {
            "start": self.start_run,
            "choose": lambda: self.choose(self.script["answer"]),
            "review": self.review,
            "verify_selection": self.verify_selection,
            "answer": self.answer,
            "send": self.opening,
            "recover": self.recover,
            "label": self.label,
            "update": self.update,
            "proof": self.finish_proof,
        }
        self.stage = actions[self.stage]()

    def run(self) -> None:
        while self.stage != "done":
            self.step()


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
        "lines",
        "answer",
        "existing",
        "paid",
        "admitAt",
        "delayed",
        "updates",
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
    return record(c, case, variant, seed, entry)


def record(c: Controller, case: str, variant: str, seed: int, entry: Data) -> Data:
    return dict(
        refs=c.refs,
        intake=c.intake,
        nodes=c.nodes,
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
