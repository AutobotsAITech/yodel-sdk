"""Bounded schedules and independent observations for §12.3."""

from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
import operator
import random
from typing import Any
from .registry import fixture
from . import ROOT, Data, call, decode, digest

PLAY = ROOT / "playground"
CONTRACTS = {
    "LostReply": ("FindAndContact", "ApprovedPhoenix", "LateReceiptAfterMiss"),
    "RacingChannels": (
        "FindAndContact",
        "TwoApprovedRoutesOneClaim",
        "ReleaseBothWorkers",
    ),
    "AccountingLostReply": (
        "ReconcileInvoice",
        "ApprovedInvoice17",
        "IndexMissThenFinal",
    ),
}
LOST = [
    ["DropReply", "ProviderAccepted"],
    ["RestartWorker", "BeforeLossObservationCommit"],
]
RACE = [["PauseBoth", "BeforeReservation"]]
FIELDS = {
    "NonfinalMiss": {"state", "outboundAttempts", "activeHolds", "secondGrants"},
    "CompleteReceipt": {"outboundAttempts", "settlements", "objective"},
    "BothReservationsDecided": {
        "winners",
        "winnerApprovalUses",
        "loserApprovalUses",
        "duplicateHolds",
    },
    "WinnerAdmitted": {"admissions"},
    "AdapterRecorded": {"outboundAttempts"},
}
OPS = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    ">": operator.gt,
    "<=": operator.le,
    ">=": operator.ge,
    "and": operator.and_,
    "or": operator.or_,
    "in": lambda a, b: a in b,
}


def expression(e: list, values: Data) -> Any:
    op = e[1]
    if op == "path":
        if e[2] in {"ACHIEVED", "OUTCOME_UNKNOWN", "PENDING"}:
            return e[2]
        if e[2] not in values:
            raise ValueError("OBSERVATION " + e[2])
        return values[e[2]]
    if op == "lit":
        return int(e[2]) if e[0] == "Int64" else e[2]
    if op == "list":
        return [expression(x, values) for x in e[2]]
    if op == "not":
        return not expression(e[2], values)
    if op not in OPS:
        raise ValueError("TEST_OPERATOR")
    a, b = expression(e[2], values), expression(e[3], values)
    if (
        op != "in"
        and type(a) is not type(b)
        or op in {"and", "or"}
        and type(a) is not bool
    ):
        raise ValueError("TEST_TYPE")
    return OPS[op](a, b)


def contract(name: str, source: str | None = None) -> Data:
    if name not in CONTRACTS:
        raise ValueError("FIXTURE")
    data = call(
        "testParse",
        source=source if source is not None else fixture(PLAY, name + ".test").decode(),
    )
    race = name == "RacingChannels"
    if (
        data["name"] != name
        or tuple(data[k] for k in ("goal", "given", "script")) != CONTRACTS[name]
        or data["injections"] != (RACE if race else LOST)
    ):
        raise ValueError("MAPPING")
    required = set(list(FIELDS)[2:] if race else list(FIELDS)[:2])
    if set(data["checkpoints"]) != required:
        raise ValueError("CHECKPOINT")
    for cp, rules in data["checkpoints"].items():
        fields = FIELDS[cp].copy()
        if cp == "CompleteReceipt":
            fields.add(
                "distinctDrafts"
                if name == "AccountingLostReply"
                else "distinctDeliveries"
            )
        for e in rules:
            if (
                type(
                    expression(
                        e, {k: "" if k in {"state", "objective"} else 0 for k in fields}
                    )
                )
                is not bool
            ):
                raise ValueError("EXPECT_BOOL")
    return data


@dataclass
class Log:
    entries: list[Data] = field(default_factory=list)

    def record(self, kind: str, key: str) -> None:
        self.entries.append(dict(kind=kind, key=key, sequence=len(self.entries) + 1))

    def count(self, kind: str) -> int:
        return sum(row["kind"] == kind for row in self.entries)

    def distinct(self, kind: str) -> int:
        return len({row["key"] for row in self.entries if row["kind"] == kind})


@dataclass
class Reservations:
    holds: dict[str, str] = field(default_factory=dict)
    admitted: set[str] = field(default_factory=set)
    uses: Counter = field(default_factory=Counter)

    def reserve(self, claim: str, worker: str) -> bool:
        if claim in self.holds or worker in self.admitted:
            return False
        self.holds[claim] = worker
        self.uses[worker] += 1
        return True

    def admit(self, worker: str) -> None:
        if worker in self.admitted or worker not in self.holds.values():
            raise ValueError("ADMISSION")
        self.admitted.add(worker)


def lost(data: Data) -> Data:
    log = Log()
    key = data["given"]
    group = Reservations()
    group.reserve(key, "original")
    group.admit("original")
    persisted = decode_state(group)
    log.record("call", key)
    log.record("effect", key)
    hooks = []
    for action, hook in data["injections"]:
        hooks.append(hook)
        if action == "DropReply":
            continue
        if action == "RestartWorker":
            group = Reservations(**persisted)
    log.record("miss", key)
    second = group.reserve(key, "retry")
    points = {
        "NonfinalMiss": dict(
            state="OUTCOME_UNKNOWN" if group.holds else "RELEASED",
            outboundAttempts=log.count("call"),
            activeHolds=len(group.holds),
            secondGrants=int(second),
        )
    }
    log.record("proof", key)
    settled = group.holds.pop(key, None) is not None and log.distinct("effect") == 1
    counter = (
        "distinctDrafts"
        if data["name"] == "AccountingLostReply"
        else "distinctDeliveries"
    )
    points["CompleteReceipt"] = dict(
        outboundAttempts=log.count("call"),
        settlements=int(settled),
        objective="ACHIEVED" if settled else "PENDING",
        **{counter: log.distinct("effect")},
    )
    return dict(
        events=[
            "reserve",
            "admit",
            "call",
            "effect",
            *hooks,
            "miss",
            "repeat",
            "proof",
            "settle",
        ],
        hooks=hooks,
        adapter=log.entries,
        checkpoints=points,
    )


def decode_state(group: Reservations) -> Data:
    return dict(
        holds=group.holds.copy(), admitted=group.admitted.copy(), uses=group.uses.copy()
    )


def race(schedule: Data, independent: bool = False) -> Data:
    log = Log()
    group = Reservations()
    first = schedule["winner"]
    second = "B" if first == "A" else "A"
    points: Data = {}
    for event in schedule["events"]:
        if event == "reserveWinner":
            group.reserve("listing", first)
        elif event == "refuseLoser":
            group.reserve("other" if independent else "listing", second)
            points["BothReservationsDecided"] = dict(
                winners=len(group.holds),
                winnerApprovalUses=group.uses[first],
                loserApprovalUses=group.uses[second],
                duplicateHolds=sum(group.uses.values()) - len(group.holds),
                admissions=len(group.admitted),
                outboundAttempts=log.count("call"),
            )
        elif event == "admitWinner":
            group.admit(first)
            points["WinnerAdmitted"] = dict(admissions=len(group.admitted))
        elif event == "recordCall":
            if first not in group.admitted:
                raise ValueError("UNAUTHORIZED")
            log.record("call", first)
            points["AdapterRecorded"] = dict(outboundAttempts=log.count("call"))
        else:
            raise ValueError("EVENT")
    if independent:
        group.admit(second)
        log.record("call", second)
        points["BothAdmitted"] = dict(admissions=len(group.admitted))
        points["BothRecorded"] = dict(outboundAttempts=log.count("call"))
    elif {k: str(v) for k, v in points["BothReservationsDecided"].items()} != schedule[
        "atSecondReservationDecision"
    ]:
        raise ValueError("BothReservationsDecided")
    return dict(
        events=schedule["events"],
        winner=first,
        hooks=["BeforeReservation"],
        adapter=log.entries,
        checkpoints=points,
    )


def validate(data: Data, result: Data) -> None:
    if result["hooks"] != [i[1] for i in data["injections"]]:
        raise ValueError("INJECTION_COUNT")
    if not result.get("adapter"):
        raise ValueError("ADAPTER_LOG")
    for point, rules in data["checkpoints"].items():
        actual = result["checkpoints"].get(point)
        if not actual or not all(expression(e, actual) is True for e in rules):
            raise ValueError("CHECKPOINT " + point)
    if data["name"] == "RacingChannels":
        key = result["winner"]
        kinds = ["call"]
    else:
        key = data["given"]
        kinds = ["call", "effect", "miss", "proof"]
    if result["adapter"] != [
        dict(sequence=i + 1, key=key, kind=kind) for i, kind in enumerate(kinds)
    ]:
        raise ValueError("ADAPTER_MISMATCH")


@lru_cache
def vectors() -> Data:
    return decode(fixture(ROOT / "fixtures", "YODEL-v1-Canonical-Fixtures.json"))


def run_contract(name: str, variant: int = 0, source: str | None = None) -> Data:
    data = contract(name, source)
    if variant < 0 or variant > (5 if name == "RacingChannels" else 0):
        raise ValueError("VARIANT")
    result = (
        race(vectors()["races"][variant]) if name == "RacingChannels" else lost(data)
    )
    validate(data, result)
    return dict(
        result, case=name, variant=variant, fixture=digest(data), profile="Simulation"
    )


TRANSITIONS = {
    "reserve": ("READY", "RESERVED"),
    "invalidate": ("RESERVED", "RELEASED"),
    "redeliver": ("RELEASED", "RELEASED"),
    "admit": ("RESERVED", "ADMITTED"),
    "proveUnstartedAndFence": ("ADMITTED", "NO_EFFECT"),
    "markHandoff": ("ADMITTED", "TRANSMITTING"),
    "pause": ("TRANSMITTING", "OUTCOME_UNKNOWN"),
    "observedSend": ("TRANSMITTING", "SENT"),
    "atomicRefusalAndFinality": ("SENT", "NO_EFFECT"),
    "confirmedInquiry": ("TRANSMITTING", "PENDING"),
    "definitiveFailedDelivery": ("PENDING", "NOT_DELIVERED"),
    "responseLost": ("TRANSMITTING", "OUTCOME_UNKNOWN"),
    "ack": ("TRANSMITTING", "PENDING"),
    "delivery2": ("DELIVERED", "VIOLATION"),
    "callbackAgain": ("DELIVERED", "DELIVERED"),
    "finalScope": ("DELIVERED", "DELIVERED"),
    **{
        x: ("OUTCOME_UNKNOWN", "OUTCOME_UNKNOWN")
        for x in ["emptyLookup", "competingReservation", "miss", "expiry"]
    },
}


def phase(case: Data) -> Data:
    state = "READY"
    log = Log()
    admissions = 0
    trace = []
    for step in case["schedule"]:
        e = step["event"]
        if e == "delivery1" and state in ("PENDING", "TRANSMITTING"):
            state = "DELIVERED"
        else:
            if e not in TRANSITIONS or TRANSITIONS[e][0] != state:
                raise ValueError("TRANSITION " + e)
            state = TRANSITIONS[e][1]
        admissions += int(e == "admit")
        if e in {
            "ack",
            "responseLost",
            "confirmedInquiry",
            "observedSend",
            "delivery1",
        } and not log.count("call"):
            log.record("call", "inquiry")
            if e != "observedSend":
                log.record("effect", "inquiry")
        if e in ("delivery1", "delivery2"):
            log.record("delivery", e)
        if state != step["phase"]:
            raise ValueError("PHASE " + e)
        trace.append(dict(event=e, state=state, calls=log.count("call")))
    result = dict(
        outboundAttempts=str(log.count("call")),
        vendorInquiries=str(log.count("effect")),
        distinctDeliveries=str(log.distinct("delivery")),
    )
    closure = "RECONCILING" if state in ("OUTCOME_UNKNOWN", "VIOLATION") else "CLOSED"
    if (
        result != case["independentLog"]
        or str(admissions) != case["admissions"]
        or closure != case["closureAfterAccounting"]
    ):
        raise ValueError("PHASE_LOG")
    return dict(case=case["id"], events=trace, adapter=log.entries, closure=closure)


FAULTS = "missingApproval expired revoked below at above stale duplicate reorder crash missingProof upgrade".split()


def generate(graph: Data, seed: int, count: int = 1000) -> list[Data]:
    if not 1 <= count <= 10000:
        raise ValueError("SCHEDULE_BOUND")
    rand = random.Random(seed)
    variants = [
        (node, tool, fault)
        for node, n in sorted(graph["nodes"].items())
        for tool in n["tools"] or ["local"]
        for fault in FAULTS
    ]
    rand.shuffle(variants)
    out = []
    for i in range(count):
        node, tool, fault = variants[i % len(variants)]
        events = ["review", "reserve", "admit", "handoff", "accept", "proof"]
        boundary = rand.randrange(len(events))
        if fault == "reorder":
            events[-2:] = reversed(events[-2:])
        elif fault == "duplicate":
            events.insert(boundary, events[boundary])
        elif fault == "missingProof":
            events.pop()
        else:
            events.insert(boundary, fault)
        out.append(
            dict(
                seed=seed,
                index=i,
                node=node,
                tool=tool,
                fault=fault,
                events=events,
                maxEvents=7,
            )
        )
    return out


def project(schedule: Data) -> Data:
    """Run a small generated schedule with one admission slot and a durable handoff marker."""
    steps = schedule["events"]
    if len(steps) > schedule["maxEvents"] or schedule["maxEvents"] > 7:
        raise ValueError("SCHEDULE_BOUND")
    group = Reservations()
    log = Log()
    allowed = True
    reviewed = False
    sent = False
    proof = False
    for index, event in enumerate(steps):
        if event in {
            "missingApproval",
            "expired",
            "revoked",
            "below",
            "stale",
            "upgrade",
        }:
            allowed = False
            if not group.admitted:
                group.holds.clear()
        elif event == "crash":
            group = Reservations(**decode_state(group))
        elif event == "review":
            reviewed = allowed
        elif event == "reserve":
            if reviewed and allowed:
                group.reserve("intent", "A")
        elif event == "admit":
            if allowed and group.holds and not group.admitted:
                group.admit("A")
        elif event == "handoff":
            if group.admitted and not sent:
                log.record("call", "A")
                sent = True
        elif event == "accept":
            if sent and not log.count("effect"):
                log.record("effect", "A")
        elif event == "proof":
            if log.count("effect") and group.holds:
                group.holds.clear()
                proof = True
        elif event not in {"at", "above"}:
            raise ValueError(f"EVENT {index}")
    return dict(
        admissions=len(group.admitted),
        calls=log.count("call"),
        effects=log.count("effect"),
        holds=len(group.holds),
        verified=proof,
    )
