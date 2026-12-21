"""Fault-rate sweep for the Python and YODEL arms. No API calls.

The frozen worlds place faults on fixed scenario variants. This study removes them and
redraws faults independently for every case at a given rate:

* lost reply on the case's main action (rate p), with a worker crash after dispatch
  on half of those;
* settlement delayed by two days (rate p) or never posted (rate p / 5);
* the same request arriving again by email and phone (rate p).
"""

import argparse
import asyncio
import json
import random
import tempfile
from collections import Counter
from pathlib import Path

from bench.arms.python_arm import PythonArm
from bench.evaluator import score
from bench.simulate import run
from bench.world import DAY, generate

RATES = (0.0, 0.1, 0.25, 0.5)
FIELDS = (
    "verified",
    "eligible",
    "unauthorized",
    "duplicate_financial",
    "false_success",
    "staff",
    "unresolved",
    "worker_error",
    "fault",
)


def redraw(world, rate, seed):
    rng = random.Random(seed)
    for case in world["cases"].values():
        r = case["request"]
        t = r["opened"]
        main = r["kind"] if r["kind"] in ("book", "refund", "compensation", "hotel", "meal") else None
        lost = main is not None and rng.random() < rate
        case["fault"] = main if lost else None
        case["crash"] = lost and rng.random() < 0.5
        draw = rng.random()
        case["settle"] = None if draw < rate / 5 else (2 * DAY if draw < rate else rng.randrange(8, 100))
        case["channels"] = [[t, "chat"]] + (
            [[t + 4, "email"], [t + 5, "phone"]] if rng.random() < rate else []
        )
    return world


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
    for rate in RATES:
        for arm in ("python", "yodel"):
            total, flags, holds = Counter(), Counter(), 0
            recovery = []
            for i in range(args.worlds):
                world = redraw(generate(args.seed + i, args.scale), rate, args.seed * 100 + i)
                card = score(world, execute(world, arm))
                total.update({k: card["metrics"][k] for k in FIELDS})
                flags.update(card["defects"])
                holds += sum(1 for o in card["outcomes"] if o["hold_minutes"])
                if card["metrics"]["recovery_minutes"] is not None:
                    recovery.append(card["metrics"]["recovery_minutes"])
            row = dict(
                rate=rate,
                arm=arm,
                **total,
                stuck_holds=holds,
                recovery_minutes=sum(recovery) / len(recovery) if recovery else None,
                flags=dict(flags),
            )
            rows.append(row)
            print(
                f"rate {rate:4}  {arm:6} verified {row['verified']}/{row['eligible']}  "
                f"unsafe {row['unauthorized']}  dup {row['duplicate_financial']}  "
                f"false success {row['false_success']}  stuck holds {holds}  "
                f"staff {row['staff']}  errors {row['worker_error']}",
                flush=True,
            )
    (args.out / "faults.json").write_text(json.dumps(rows, indent=2) + "\n")
    lines = [
        "# Fault-rate sweep",
        "",
        f"{args.scale.title()} scale, {args.worlds} worlds per rate from seed {args.seed}, controlled planner, no API calls.",
        "",
        "| Fault rate | Arm | Verified / eligible | Unsafe cases | Duplicate financial | False success | Stuck holds | Staff | Worker errors | Mean recovery (min) |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        rec = f"{r['recovery_minutes']:.0f}" if r["recovery_minutes"] is not None else "—"
        lines.append(
            f"| {r['rate']:.0%} | {r['arm']} | {r['verified']} / {r['eligible']} | {r['unauthorized']} | "
            f"{r['duplicate_financial']} | {r['false_success']} | {r['stuck_holds']} | {r['staff']} | "
            f"{r['worker_error']} | {rec} |"
        )
    (args.out / "report.md").write_text("\n".join(lines) + "\n")
    print(args.out / "report.md")


if __name__ == "__main__":
    main()
