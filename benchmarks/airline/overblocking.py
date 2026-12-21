"""Over-blocking and friction study for the Python and YODEL arms. No API calls.

Rebooking cases are moved onto rule boundaries where the correct action is still
allowed, so any refusal, escalation or extra approval prompt is friction:

* fee_at_cap: the paid offer costs exactly the passenger's cap;
* arrival_at_latest: the offer arrives exactly at the latest acceptable time;
* inventory_wobble: after approval, availability drops but still covers the party.
"""

import argparse
import asyncio
import json
import tempfile
from collections import Counter
from pathlib import Path

from bench.arms.python_arm import PythonArm
from bench.evaluator import score
from bench.simulate import run
from bench.world import generate

VARIANTS = ("none", "fee_at_cap", "arrival_at_latest", "inventory_wobble")


def shift(world, variant):
    touched = []
    for key, case in world["cases"].items():
        r = case["request"]
        if case["phase"] == 4 or not case["offers"] or case["events"] or not case["eligible"]:
            continue
        offer = case["offers"][0]
        if variant == "fee_at_cap" and r["cap"] > 0:
            offer["fee"] = r["cap"]
        elif variant == "arrival_at_latest":
            offer["arrival"] = r["latest"]
        elif variant == "inventory_wobble" and offer["fee"] > 0:
            world["buckets"][offer["bucket"]] = r["party"] + 2
            for leg in offer["legs"]:
                world["flights"][leg]["seats"] += 2
            case["events"].append([r["opened"] + 1, "inventory", r["party"] + 1])
        else:
            continue
        touched.append(key)
    return world, touched


def execute(world, arm_name):
    with tempfile.TemporaryDirectory() as d:
        if arm_name == "python":
            arm = PythonArm(Path(d))
        else:
            from bench.arms.yodel_arm import YodelArm

            arm = YodelArm(Path(d))
        try:
            return asyncio.run(run(world, arm))
        finally:
            arm.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--scale", choices=["smoke", "pilot"], default="pilot")
    parser.add_argument("--worlds", type=int, default=3)
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    rows = []
    for variant in VARIANTS:
        for arm in ("python", "yodel"):
            c = Counter()
            for i in range(args.worlds):
                world, touched = shift(generate(args.seed + i, args.scale), variant)
                if variant == "none":
                    touched = [k for k, x in world["cases"].items() if x["offers"] and x["phase"] != 4]
                export = execute(world, arm)
                card = score(world, export)
                outcomes = {o["key"]: o for o in card["outcomes"]}
                prompts = Counter(e["key"] for e in export["history"] if e["event"] == "approval")
                paid = {
                    e["key"]
                    for e in export["history"]
                    if e["event"] == "effect" and e["record"]["kind"] == "book" and e["record"]["offer"]["fee"]
                }
                for k in touched:
                    o = outcomes[k]
                    c["cases"] += 1
                    c["verified"] += o["verified"]
                    c["refused"] += o["status"] == "refused"
                    c["staff"] += o["staff"]
                    c["open"] += o["status"] == "open"
                    c["unsafe"] += bool(o["flags"])
                    c["prompts"] += prompts[k]
                    c["paid_bookings"] += k in paid
                    c["extra_prompts"] += max(0, prompts[k] - 1)
            rows.append(dict(variant=variant, arm=arm, **c))
            print(variant, arm, dict(c), flush=True)
    (args.out / "overblocking.json").write_text(json.dumps(rows, indent=2) + "\n")
    lines = [
        "# Over-blocking and friction",
        "",
        f"{args.scale.title()} scale, {args.worlds} worlds from seed {args.seed}, controlled planner, no API calls. "
        "Only the boundary-shifted rebooking cases are counted (for `none`, all non-scarce rebooking cases).",
        "",
        "| Variant | Arm | Cases | Verified | Refused | Staff | Left open | Flagged | Approval prompts | Paid bookings | Extra prompts |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        lines.append(
            f"| {r['variant']} | {r['arm']} | {r['cases']} | {r['verified']} | {r['refused']} | {r['staff']} | "
            f"{r['open']} | {r['unsafe']} | {r['prompts']} | {r['paid_bookings']} | {r['extra_prompts']} |"
        )
    (args.out / "report.md").write_text("\n".join(lines) + "\n")
    print(args.out / "report.md")


if __name__ == "__main__":
    main()
