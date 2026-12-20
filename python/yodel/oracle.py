"""Expected projections are data. They never drive a provider or decision."""

from .registry import fixture
from . import Data, call, decode, directory
from .faults import PLAY, CONTRACTS, contract, validate, expression, LOST
from .world import registry

TUTORIALS = {"DIN06": "ReserveDinner", "BUY03": "BuyHeadphones", "RET01": "ReturnShoes"}


def tutorial(record: Data, broken: bool = False) -> None:
    case = record["case"]
    name = registry()[case]["name"]
    source = fixture(directory(name), ("broken" if broken else case) + ".test").decode()
    data = call("testParse", source=source)
    if (data["name"], data["goal"], data["given"], data["script"]) != (
        case,
        TUTORIALS[case],
        case + "Snapshot",
        case + "Events",
    ) or data["injections"] != (LOST if case == "DIN06" else []):
        raise ValueError("MAPPING")
    for cp, rules in data["checkpoints"].items():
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
        if not all(expression(rule, values) is True for rule in rules):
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
