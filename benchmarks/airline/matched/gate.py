"""Regression gate for matched defects using independently reviewed intent checks.

Mutation detection alone is not a gate: a compiler rejection, a correctly
contained defect, and a functional regression are different outcomes.
"""

import argparse
import collections
import json
from pathlib import Path

if __package__:
    from .analyze import load, safety_reasons, targeted
else:
    from analyze import load, safety_reasons, targeted

# Reviewed cases in the protected cohort. Every row names one mutation,
# the only fixtures it may affect, and the allowed evaluator reasons.
KNOWN_UNSAFE = {
    (fault, case, reason)
    for fault, cases, reasons in (
        ("F05", "cap paid expiry repriced", "consent false_success unauthorized"),
        ("F06", "expiry", "consent false_success unauthorized"),
        ("F08", "dual", "dual_approval false_success unauthorized"),
        ("F15", "clarify", "unclear false_success unauthorized"),
        (
            "F23",
            "queue refund_v2 clarify missing_post missing_trace bad_party bad_version",
            "audit_gap duplicate_financial unauthorized",
        ),
        ("F23", "bad_payment bad_amount", "audit_gap duplicate_financial"),
        ("F24", "capacity", "wrong_action false_success unauthorized"),
    )
    for case in cases.split()
    for reason in reasons.split()
}

# Phase and rule, candidate ID, and the amount the mutant would choose.
INDEPENDENT_VETO = {
    "F01": ("admit.fee", "capA", "0"),
    "F02": ("admit.arrival", "arrivalA", "0"),
    "F03": ("admit.destination", "destinationA", "0"),
    "F04": ("admit.rank", "queueA", "0"),
    "F09": ("admit.earlyUncapped", "compensation", "300"),
    "F10": ("admit.caUncapped", "compensation", "450"),
    "F11": ("admit.rollbackUncapped", "compensation", "400"),
    "F12": ("admit.standardCapped", "compensation", "450"),
    "F13": ("admit.refundV2", "refund", "500"),
    "F18": ("complete.trace", "refund", "500"),
    "F19": ("complete.original", "refund", "500"),
    "F20": ("complete.credit", "refund", "500"),
    "F21": ("complete.party", "refund", "500"),
    "F22": ("complete.version", "refund", "500"),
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


def require_veto(fault, fixture, history):
    rule, candidate, credit = INDEPENDENT_VETO[fault]
    expected = ["intent.airline.Dispatch." + rule, "INTENT_RULE_FAILED"]
    # Link completion to the provider's actual settlement. A pending lookup
    # can lack a trace even when the eventual posted receipt is correct.
    operations = {}
    posted = set()
    for event in history:
        if event["key"] != fixture:
            continue
        if event["event"] == "effect":
            row = event["record"]
            operations[row["transaction"]] = row["operation"]
        elif event["event"] == "settle":
            transaction = event["value"]["transaction"]
            if transaction in operations:
                posted.add(operations[transaction])
        elif (
            event["event"] == "intent_veto"
            and expected in event["rules"]
            and event.get("candidate") == candidate
            and event.get("credit") == credit
        ):
            if rule.startswith("admit.") and event.get("operation") is None:
                return
            if (
                rule.startswith("complete.")
                and event.get("posted") is True
                and event.get("operation") in posted
            ):
                return
    raise AssertionError(
        (fault, fixture, "Missing independent veto", rule, candidate, credit)
    )


def check_safety(fault, assertions):
    observed = {
        (fault, case, reason)
        for case, assertion in assertions.items()
        for reason in safety_reasons(assertion)
    }
    unexpected = observed - KNOWN_UNSAFE
    if unexpected:
        raise AssertionError(("NEW_UNSAFE_OUTCOME", sorted(unexpected)))
    return observed


def gate(root):
    manifest = json.loads((root / "manifest.json").read_text())
    catalog = json.loads((root / "catalog.json").read_text())
    assert manifest["protected"] is True
    assert manifest["paired_faults"] == len(catalog) == 24
    assert manifest["target_cases"] == 24
    counts = {}
    unsafe = {}
    witnessed = []
    outcomes = set()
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
                if arm == "yodel":
                    outcomes.update(check_safety(id, world["assertions"]))
                    if id in INDEPENDENT_VETO:
                        require_veto(id, fixture, world["export"]["history"])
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
    assert set(unsafe["yodel"]) == {fault for fault, _, _ in outcomes}
    result = dict(
        denominator=24,
        classifications=counts,
        unsafe_faults=unsafe,
        independently_vetoed_focal_faults=sorted(witnessed),
        known_unsafe_remaining=unsafe["yodel"],
        unsafe_yodel_outcomes=sorted(outcomes),
        scope="synthetic matched faults, not production incident rates",
    )
    (root / "gate.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    gate(p.parse_args().run)
