"""Content-addressed, offline run records. No dispatch during inspection."""

import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from . import Data, ROOT, canonical, compile, decode, digest, read
from .faults import CONTRACTS, contract, validate
from .world import registry
from .snapshot import evaluate, verify

RUNS = (
    Path.cwd() / ".yodel" if ROOT.name == "_assets" else ROOT / "artifacts"
) / "runs"


def write(path: Path, value: object) -> None:
    if path.parent.resolve() != path.parent.absolute():
        raise ValueError("PATH_ESCAPE")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(canonical(value))
    os.replace(tmp.name, path)


def seal(record: Data) -> Data:
    index = {
        key: [digest(row) for row in record.get(key, [])]
        for key in ["events", "adapter", "hooks"]
    }
    return {"record": record, "index": index, "id": digest([record, index])}


def save(record: Data) -> str:
    data = seal(record)
    write(RUNS / data["id"] / "run.json", data)
    return data["id"]


def replay(value: Data) -> Data:
    if set(value) != {"record", "index", "id"}:
        raise ValueError("INCOMPLETE_REPLAY")
    record = value["record"]
    for key in ("events", "adapter", "hooks"):
        if key not in record or key not in value["index"]:
            raise ValueError("INCOMPLETE_REPLAY " + key)
        rows = record[key]
        expected = value["index"][key]
        for i in range(max(len(rows), len(expected))):
            if i >= len(rows) or i >= len(expected) or digest(rows[i]) != expected[i]:
                raise ValueError(f"DIVERGENCE {key}[{i}]")
    if not record["events"] or value["id"] != digest([record, value["index"]]):
        raise ValueError("INCOMPLETE_REPLAY seal")
    case = record["case"]
    if record["profile"] != "Simulation":
        raise ValueError("PROFILE")
    if "vector" in record:
        from .vectors import run

        if record != run(case, record["variant"]):
            raise ValueError("INCOMPLETE_REPLAY vector")
        return record
    if case not in CONTRACTS and case != "inquiry" and case not in registry():
        raise ValueError("CASE")
    if case in CONTRACTS:
        data = contract(case)
        if record["fixture"] != digest(data):
            raise ValueError("INCOMPLETE_REPLAY fixture")
        validate(data, record)
        return record
    name = "inquiry" if case == "inquiry" else registry()[case]["name"]
    if case != "inquiry" and digest(registry()[case]) != record["fixture"]:
        raise ValueError("INCOMPLETE_REPLAY fixture")
    bundle = compile(name)
    if (
        record["lock"] != bundle["lockDigest"]
        or record["program"] != bundle["semanticDigest"]
    ):
        raise ValueError("INCOMPLETE_REPLAY bundle")
    snap = record["snapshot"]
    fn = verify if "receipt" in snap else evaluate
    if fn(name, snap)["decision"] != record["decision"]:
        raise ValueError("DIVERGENCE decision")
    if case != "inquiry":
        if record["events"][-1]["logLength"] != len(record["adapter"]):
            raise ValueError("DIVERGENCE adapter")
        if len(record["events"]) != len(record["snapshots"]):
            raise ValueError("INCOMPLETE_REPLAY checkpoints")
        for event, checkpoint in zip(record["events"], record["snapshots"]):
            decision = (verify if "receipt" in checkpoint else evaluate)(
                name, checkpoint
            )["decision"]
            if decision != event["decision"]:
                raise ValueError("DIVERGENCE " + event["event"])
            calls = sum(
                x["kind"] == "call" for x in record["adapter"][: event["logLength"]]
            )
            if calls != event["counters"]["admissions"]:
                raise ValueError("DIVERGENCE " + event["event"])
    from .oracle import assert_run

    assert_run(record)
    return record


def load(run: str) -> Data:
    is_id = re.fullmatch("[a-f0-9]{64}", run)
    path = RUNS / run / "run.json" if is_id else Path(run).absolute()
    value = decode(read(path.parent, path.name))
    if is_id and value["id"] != run:
        raise ValueError("RUN_ID")
    return replay(value)
