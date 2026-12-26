"""Expected projections are data. They never drive a provider or decision."""

from .registry import fixture
from . import Data, decode
from .faults import PLAY, CONTRACTS, contract, holds, validate

# What a reader of each tutorial is told to look for, by checkpoint.
TUTORIALS: Data = {
    "DIN06": dict(
        NonfinalMiss=dict(activeHolds=1, outboundAttempts=1, objective="PENDING"),
        CompleteReceipt=dict(settlements=1, objective="ACHIEVED"),
    ),
    "BUY03": dict(
        ApprovalRequired=dict(outboundAttempts=0, prompts=1),
        CompleteReceipt=dict(outboundAttempts=1, objective="ACHIEVED"),
    ),
    "RET01": dict(
        Delivered=dict(objective="PENDING", settlements=1),
        Posted=dict(objective="ACHIEVED", outboundAttempts=1),
    ),
}


def tutorial(record: Data, expected: Data | None = None) -> None:
    for cp, rules in (expected or TUTORIALS[record["case"]]).items():
        row = next((e for e in record["events"] if e["event"] == cp), None)
        if row is None:
            raise ValueError("CHECKPOINT " + cp)
        values = dict(
            row["counters"],
            objective=row["objective"],
            outboundAttempts=sum(
                r["kind"] == "call" for r in record["adapter"][: row["logLength"]]
            ),
        )
        if not holds(rules, values):
            raise ValueError("EXPECTATION " + cp)


def assert_run(record: Data) -> None:
    case = record["case"]
    if case in CONTRACTS:
        validate(contract(case), record)
        return
    if case == "inquiry":
        expected = {
            "search": "ALLOW",
            "ambiguous": "NEEDS_CLARIFICATION",
            "resolved": "NEEDS_APPROVAL",
            "approved": "ALLOW",
            "verified": "ALLOW",
        }
        if record["decision"]["verdict"] != expected[record["variant"]]:
            raise ValueError("INQUIRY")
        return
    key = case + "." + record["variant"]
    expected = decode(fixture(PLAY, "expected.json"))[key]
    events = record["events"]
    adapter = record["adapter"]
    final = events[-1]
    counters = final["counters"]
    actual = dict(
        selection=final["selected"],
        events=[r["event"] for r in events],
        verdict=final["decision"]["verdict"],
        objective=final["objective"],
        prompts=counters["prompts"],
        calls=sum(r["kind"] == "call" for r in adapter),
        effects=sum(r["kind"] == "accepted" for r in adapter),
        settlements=counters["settlements"],
        hold=counters["activeHolds"],
        commitment=final["commitment"],
    )
    if actual != expected:
        raise ValueError(f"PROJECTION {key} {actual}")
    if (
        counters["admissions"] != actual["calls"]
        or counters["secondGrants"]
        or counters["lookups"] > 3
    ):
        raise ValueError("BUDGET " + key)
    for e in events:
        if e["event"] == "ApprovalRequired" and (
            e["logLength"] or e["decision"]["verdict"] != "NEEDS_APPROVAL"
        ):
            raise ValueError("APPROVAL " + key)
        if e["event"] == "NonfinalMiss" and (
            e["state"] != "OUTCOME_UNKNOWN"
            or e["counters"]["activeHolds"] != 1
            or e["objective"] == "ACHIEVED"
        ):
            raise ValueError("HOLD " + key)
    if "Restart" in actual["events"]:
        for hook in ("ProviderAccepted", "BeforeLossObservationCommit"):
            if sum(h["name"] == hook for h in record["hooks"]) != 1:
                raise ValueError("INJECTION " + hook)
    if case in TUTORIALS and record["variant"] != "decline":
        tutorial(record)
