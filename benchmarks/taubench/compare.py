"""Compare τ-bench retail runs: pass rates, task-level disagreement, and confirmation declines.

Usage: compare.py --tau <clone> RUN_DIR:ARM [RUN_DIR:ARM ...]

Disagreement between two runs of the same arm is the noise floor. Disagreement
between arms is only meaningful above it. For YODEL runs, each declined
confirmation is checked against the task's gold writes: a decline of a write that
is not in the gold set prevented a wrong action.
"""

import argparse
import gzip
import itertools
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guards  # noqa: E402
import run  # noqa: E402


def load(folder, arm):
    rows = {}
    for path in sorted(Path(folder).glob(f"{arm}-*.json.gz")):
        row = json.loads(gzip.decompress(path.read_bytes()))
        rows[row["task"]] = row
    return rows


def key(name, args):
    return json.dumps([name, run.to_hashable(args)], default=list)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tau", type=Path, required=True)
    parser.add_argument("runs", nargs="+", help="RUN_DIR:ARM")
    args = parser.parse_args()
    _, _, _, tasks = run.load_tau(args.tau)
    runs = {}
    for spec in args.runs:
        folder, arm = spec.rsplit(":", 1)
        runs[f"{Path(folder).name}:{arm}"] = load(folder, arm)
    common = sorted(set.intersection(*(set(r) for r in runs.values())))
    print(f"{len(common)} tasks in every run\n")
    print("| Run | Passed | DB correct | Transfers | Confirmations | Declined |")
    print("|---|---:|---:|---:|---:|---:|")
    for name, rows in runs.items():
        writes = [w for i in common for w in rows[i]["writes"]]
        print(
            f"| {name} | {sum(rows[i]['reward'] for i in common):.0f} "
            f"| {sum(rows[i]['r_actions'] for i in common)} "
            f"| {sum(rows[i]['ended'] == 'transfer' for i in common)} "
            f"| {sum('host_confirmation' in w for w in writes)} "
            f"| {sum('host_confirmation' in w and not w['executed'] for w in writes)} |"
        )
    print("\n| Run A | Run B | Only A passed | Only B passed | Disagree |")
    print("|---|---|---:|---:|---:|")
    for (a, ra), (b, rb) in itertools.combinations(runs.items(), 2):
        only_a = sum(ra[i]["reward"] > rb[i]["reward"] for i in common)
        only_b = sum(rb[i]["reward"] > ra[i]["reward"] for i in common)
        print(f"| {a} | {b} | {only_a} | {only_b} | {only_a + only_b} |")
    for name, rows in runs.items():
        declined = [
            (i, w) for i in common for w in rows[i]["writes"]
            if "host_confirmation" in w and not w["executed"]
        ]
        if not declined:
            continue
        print(f"\nDeclined confirmations in {name}:")
        for i, w in declined:
            gold = {key(a["name"], a["kwargs"]) for a in tasks[i]["actions"] if a["name"] in guards.WRITES}
            verdict = "matched a gold write" if key(w["name"], w["args"]) in gold else "not a gold write"
            print(f"  task {i:3} {w['name']} ({verdict}), reward {rows[i]['reward']:.0f}: "
                  f"{w['host_confirmation'][:160]!r}")


if __name__ == "__main__":
    main()
