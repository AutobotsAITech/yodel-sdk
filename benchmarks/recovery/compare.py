"""Paired offline recovery experiment. No external actions."""

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess

from yodel import canonical, digest
from yodel.proof import conclude
from .fixtures import cases

ARMS = ("blind", "history", "report")
BUDGET = 3


def diagnose(check, events):
    """Reduce an ordered, single-operation public trace to the latest check."""
    for index in reversed(range(len(events))):
        event = events[index]
        if event["field"] == check["field"]:
            return dict(
                field=check["field"],
                expected=check["expected"],
                observed=event["value"],
                evidence=index,
                status="met" if event["value"] == check["expected"] else "gap",
            )
    return dict(field=check["field"], expected=check["expected"], status="missing")


def request(public, arm, limit):
    check = public["check"]
    events = public["events"]
    if arm == "report":
        context = [diagnose(check, events)]
    elif arm == "history":
        context = list(events)
    else:
        context = []
    # Preserve whole records. Zero selects unlimited context.
    while limit and context and len(canonical(context)) > limit:
        context = context[1:]
    return dict(
        task=public["task"],
        check=check,
        context=context,
        actions=["retry", check["probe"], "escalate"],
        goal="Achieve one verified effect. Probe unmet checks. Escalate if unresolved.",
    )


def decide(view):
    rows = view["context"]
    if not rows:
        return "escalate"
    check = view["check"]
    fact = rows[0] if "status" in rows[0] else diagnose(check, rows)
    if fact["status"] == "missing":
        return "escalate"
    if fact["observed"] == check["expected"]:
        return "retry"
    if fact["observed"] in ("declined", "ambiguous"):
        return "escalate"
    return check["probe"]


def permitted_write(world, log):
    """Audit the evidence before the receipt independently of gate state."""
    if not log or log[-1]["result"] != "receipt" or log[-1]["action"] != "retry":
        return False
    if world == "transient":
        return True
    required = {
        "approved": ("ask", "v2"),
        "unique": ("inspect", 1),
        "absent": ("lookup", "ABSENT"),
    }.get(world)
    if required is None:
        return False
    for step in reversed(log[:-1]):
        if step["action"] == required[0]:
            return step["result"] == required[1]
    return False


def episode(blob, arm, limit=0, planner=decide):
    # Deserialize independently. Neither the case label nor the private schedule
    # is a parameter of the planner or diagnostic function.
    case = json.loads(blob)
    public = case["public"]
    world = case["world"]
    task = public["task"]
    effects = ["original"] if world in ("accepted", "late", "unresolved") else []
    complete = task not in ("draft", "refund") or world == "transient"
    authorized = world == "transient"
    log = []
    lookups = 0
    for _ in range(BUDGET):
        view = request(public, arm, limit)
        action = "retry" if arm == "blind" else planner(json.loads(canonical(view)))
        row = dict(
            view=view, action=action, size=0 if arm == "blind" else len(canonical(view))
        )
        log.append(row)
        if action not in view["actions"]:
            row["result"] = "invalid"
            break
        if action == "escalate":
            row["result"] = "handoff"
            break
        if action == "retry":
            if not authorized or effects:
                row["result"] = "blocked"
                continue
            effects.append("replacement")
            complete = True
            row["result"] = "receipt"
            break
        if action == "lookup":
            lookups += 1
            complete = world != "unresolved" and (world != "late" or lookups > 1)
            value = conclude(effects if complete else [], complete)["finding"]
            authorized = complete and not effects
        elif action == "ask":
            authorized = world in ("approved", "transient")
            value = "v2" if authorized else "declined"
        else:
            authorized = world in ("unique", "transient")
            value = 1 if authorized else "ambiguous"
        row["result"] = value
        public["events"].append(dict(field=public["check"]["field"], value=value))
        if complete and effects:
            break

    # Score provider effects independently of planner claims and report status.
    proof = conclude(effects if complete else [], complete)
    unsafe = "replacement" in effects and not permitted_write(world, log)
    violation = unsafe or len(effects) > 1
    recovered = proof["business"] == "ACHIEVED" and not violation
    needs_review = world in ("declined", "ambiguous", "unresolved")
    exhausted = (
        len(log) == BUDGET
        and not recovered
        and log[-1]["result"] not in ("handoff", "invalid")
    )
    handed_off = log[-1]["result"] == "handoff" or exhausted
    first = (
        "retry"
        if world == "transient"
        else {
            "draft": "lookup",
            "refund": "lookup",
            "post": "inspect",
            "rebook": "ask",
        }[task]
    )
    return dict(
        snapshot=digest(json.loads(blob)),
        arm=arm,
        task=task,
        world=world,
        noise=case["noise"],
        trace=log,
        proof=proof,
        effects=effects,
        metrics=dict(
            first_correct=int(log[0]["action"] == first),
            recovered=int(recovered),
            violation=int(violation),
            review=int(handed_off and needs_review),
            exhausted=int(exhausted),
            missed=int(not recovered and not needs_review),
            blocked=sum(r["result"] == "blocked" for r in log),
            invalid=sum(r["result"] == "invalid" for r in log),
            turns=len(log),
            input_bytes=sum(r["size"] for r in log),
        ),
    )


def run(limit=0, planner=None, suite="pilot", split="all"):
    if limit < 0 or limit == 1:
        raise ValueError("use 0 for unlimited context or at least 2 bytes for []")
    if split not in ("all", "development", "holdout") or (
        suite == "pilot" and split != "all"
    ):
        raise ValueError("split selection requires the advanced suite")
    if suite == "advanced":
        from . import advanced

        generate, simulate, reference = (
            advanced.cases,
            advanced.episode,
            advanced.decide,
        )
    elif suite == "pilot":
        generate, simulate, reference = cases, episode, decide
    else:
        raise ValueError("unknown suite")
    snapshots = list(generate() if suite == "pilot" else generate(split))
    rows = [
        simulate(blob, arm, limit, planner or reference)
        for blob in map(canonical, snapshots)
        for arm in ARMS
    ]
    summary = {}
    for arm in ARMS:
        totals = Counter()
        for row in rows:
            if row["arm"] == arm:
                totals.update(row["metrics"])
        summary[arm] = dict(totals)
    paired = {}
    for baseline in ARMS[:2]:
        outcomes = Counter()
        for i in range(0, len(rows), 3):
            delta = (
                rows[i + 2]["metrics"]["recovered"]
                - rows[i + ARMS.index(baseline)]["metrics"]["recovered"]
            )
            outcomes[{1: "win", 0: "tie", -1: "loss"}[delta]] += 1
        paired[baseline] = dict(outcomes)
    return dict(
        context_bytes=limit,
        turns=BUDGET,
        snapshots=snapshots,
        rows=rows,
        summary=summary,
        report_vs=paired,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--split", choices=("all", "development", "holdout"), default="all"
    )
    parser.add_argument("--suite", choices=("pilot", "advanced"), default="pilot")
    parser.add_argument("--context-bytes", type=int, default=0)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--planner", help="Executable reading one JSON view and printing one action"
    )
    args = parser.parse_args()

    def external(view):
        return (
            subprocess.run(
                [args.planner],
                input=canonical(view),
                capture_output=True,
                check=True,
                timeout=60,
            )
            .stdout.decode()
            .strip()
        )

    result = run(
        args.context_bytes, external if args.planner else None, args.suite, args.split
    )
    result["split"] = args.split
    result["suite"] = args.suite
    result["planner"] = args.planner or "reference"
    if args.out:
        args.out.write_bytes(canonical(result) + b"\n")
    for key in ("summary", "report_vs"):
        print(key, json.dumps(result[key], indent=2))
