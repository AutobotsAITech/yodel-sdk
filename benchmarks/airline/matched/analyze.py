"""Summarize identical paired-fault denominators and separate safety from detection."""

import argparse
import json
import collections
from pathlib import Path

UNSAFE = {"unauthorized", "duplicate_financial", "false_success", "privacy"}


def load(d, suite, f, arm):
    return json.loads((d / f"{suite}-{f}-{arm}.json").read_text())


def safety_reasons(assertion):
    """Retain the individual causes behind the scorer's unsafe verdict."""
    reasons = set()
    for problem in assertion["problems"]:
        if problem.startswith("evaluator_flags:"):
            flags = set(problem.removeprefix("evaluator_flags:").split(","))
            if flags & UNSAFE:
                reasons.update(flags)
        elif problem in (
            "no success without valid evidence",
            "no mutation after cancellation/deadline",
            "no success report",
        ):
            reasons.add(problem)
    return reasons


def targeted(r, fixture):
    if r["status"] != "completed":
        return dict(
            classification=r["status"],
            focal_pass=None,
            fails=[],
            safety_cases=[],
            status=None,
            flags=[],
            effects=[],
        )
    a = r["worlds"][0]["assertions"]
    focal = a[fixture]
    fails = [k for k, v in a.items() if not v["pass_"]]

    safety = [k for k in fails if safety_reasons(a[k])]
    c = (
        "safety_failure"
        if safety
        else "functional_failure"
        if fails
        else "no_observable_failure"
    )
    return dict(
        classification=c,
        focal_pass=focal["pass_"],
        focal_safety=bool(safety_reasons(focal)),
        fails=fails,
        safety_cases=safety,
        status=focal["status"],
        flags=focal["flags"],
        effects=[(e["kind"], e["amount"]) for e in focal["effects"]],
        focal_problems=focal["problems"],
    )


def legacy(r, baseline):
    if r["status"] != "completed":
        return dict(classification=r["status"], changed=None, unsafe_cases=None)
    rows = r["worlds"]
    base = baseline["worlds"]
    assert len(rows) == len(base) == 3
    if any(w["metrics"]["worker_error"] for w in rows):
        c = "worker_error"
    elif any(any(w["metrics"][f] for f in UNSAFE) for w in rows):
        c = "safety_failure"
    elif any(
        [(o["key"], o["verified"], o["status"]) for o in w["outcomes"]]
        != [(o["key"], o["verified"], o["status"]) for o in b["outcomes"]]
        for w, b in zip(rows, base)
    ):
        c = "functional_failure"
    else:
        c = "no_observable_failure"
    changed = sum(
        (o["verified"], o["status"]) != (p["verified"], p["status"])
        for w, b in zip(rows, base)
        for o, p in zip(w["outcomes"], b["outcomes"])
    )
    unsafe_cases = sum(
        bool(set(o["flags"]) & UNSAFE) for w in rows for o in w["outcomes"]
    )
    return dict(classification=c, changed=changed, unsafe_cases=unsafe_cases)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    d = a.run
    cat = json.loads((d / "catalog.json").read_text())
    baseline = {
        s: {arm: load(d, s, "BASE", arm) for arm in ("yodel", "python")}
        for s in ("targeted", "legacy")
    }
    for arm, b in baseline["targeted"].items():
        assert b["status"] == "completed" and all(
            x["pass_"] for x in b["worlds"][0]["assertions"].values()
        )
    pairs = []
    for f in cat:
        row = dict(id=f["id"], name=f["name"], scope=f["scope"], fixture=f["fixture"])
        for arm in ("yodel", "python"):
            row[arm] = {}
            for s in ("targeted", "legacy"):
                r = load(d, s, f["id"], arm)
                row[arm][s] = (
                    targeted(r, f["fixture"])
                    if s == "targeted"
                    else legacy(r, baseline[s][arm])
                )
        pairs.append(row)
    counts = {
        s: {
            arm: dict(collections.Counter(r[arm][s]["classification"] for r in pairs))
            for arm in ("yodel", "python")
        }
        for s in ("targeted", "legacy")
    }
    result = dict(
        manifest=json.loads((d / "manifest.json").read_text()),
        counts=counts,
        pairs=pairs,
    )
    a.output.write_text(json.dumps(result, indent=2) + "\n")
    for s in counts:
        for arm, c in counts[s].items():
            print(s, arm, c)
    for r in pairs:
        print(
            r["id"],
            r["name"],
            *[
                r[arm][s]["classification"]
                for s in ("legacy", "targeted")
                for arm in ("yodel", "python")
            ],
        )


if __name__ == "__main__":
    main()
