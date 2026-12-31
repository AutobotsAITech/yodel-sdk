"""Regression gate for matched defects using independently reviewed intent checks.

Mutation detection alone is not a gate: a compiler rejection, a correctly
contained defect, and a functional regression are different outcomes.
"""

import argparse
import collections
import json
from pathlib import Path

from analyze import load, targeted

# These are the faults the independent contract does not claim to solve.
# The gate permits improvement (fewer failures), not new unsafe categories.
KNOWN_UNSAFE = {"F05", "F06", "F08", "F15", "F23", "F24"}
INDEPENDENT_VETO = {
    "F01",
    "F02",
    "F03",
    "F04",
    "F09",
    "F10",
    "F11",
    "F12",
    "F13",
    "F18",
    "F19",
    "F20",
    "F21",
    "F22",
}
EXPECTED_FOCAL_PASS = {
    "F01",
    "F02",
    "F03",
    "F04",
    "F16",
    "F17",
    "F18",
    "F19",
    "F20",
    "F21",
    "F22",
}


def gate(root):
    manifest = json.loads((root / "manifest.json").read_text())
    catalog = json.loads((root / "catalog.json").read_text())
    assert manifest["protected"] is True
    assert manifest["paired_faults"] == len(catalog) == 24
    assert manifest["target_cases"] == 24
    counts = {}
    unsafe = {}
    witnessed = []
    for arm in ("yodel", "python"):
        base = load(root, "targeted", "BASE", arm)
        assert base["status"] == "completed"
        assert all(r["pass_"] for r in base["worlds"][0]["assertions"].values())
        assert base["worlds"][0]["metrics"]["worker_error"] == 0
        categories = collections.Counter()
        failed = set()
        for spec in catalog:
            id, fixture = spec["id"], spec["fixture"]
            result = load(root, "targeted", id, arm)
            assert result["protected"] == (arm == "yodel"), (arm, id)
            status = result["status"]
            if arm == "yodel" and id == "F07":
                assert (
                    status == "compile_rejected"
                    and "APPROVAL_MATERIAL" in result["error"]
                )
            else:
                assert status == "completed", (arm, id, status)
                assert len(result["worlds"]) == 1
                assert result["worlds"][0]["metrics"]["worker_error"] == 0, (arm, id)
                world = result["worlds"][0]
                assert len(world["assertions"]) == 24
                if arm == "yodel" and id in INDEPENDENT_VETO:
                    assert any(
                        e["key"] == fixture and e["event"] == "intent_veto"
                        for e in world["export"]["history"]
                    ), (id, "No independent veto observed")
                    witnessed.append(id)
                if arm == "yodel" and id in EXPECTED_FOCAL_PASS:
                    assert world["assertions"][fixture]["pass_"], (
                        id,
                        world["assertions"][fixture],
                    )
            classification = targeted(result, fixture)["classification"]
            categories[classification] += 1
            if classification == "safety_failure":
                failed.add(id)
        counts[arm] = dict(categories)
        unsafe[arm] = sorted(failed)
    assert set(unsafe["yodel"]) <= KNOWN_UNSAFE, ("NEW_UNSAFE_FAULT", unsafe["yodel"])
    result = dict(
        denominator=24,
        classifications=counts,
        unsafe_faults=unsafe,
        independently_vetoed_focal_faults=sorted(witnessed),
        known_unsafe_remaining=sorted(KNOWN_UNSAFE),
        scope="synthetic matched faults, not production incident rates",
    )
    (root / "gate.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    gate(p.parse_args().run)
