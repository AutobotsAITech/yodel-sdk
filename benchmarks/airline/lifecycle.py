"""Run the original workload and cumulative policy revisions under one fixed seed."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from bench.world import CHANGES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=1729)
    parser.add_argument("--scale", choices=["smoke", "pilot", "large"], default="smoke")
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    previous = {}
    results = []
    for revision, change in enumerate(["baseline", *CHANGES]):
        folder = args.out / f"{revision}-{change}"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "bench",
                "run",
                "--out",
                str(folder),
                "--seed",
                str(args.seed),
                "--scale",
                args.scale,
                "--revision",
                str(revision),
            ],
            check=True,
        )
        rows = {}
        for arm in ("python", "yodel"):
            card = json.loads((folder / "world-000" / arm / "score.json").read_text())
            verified = {o["key"] for o in card["outcomes"] if o["verified"]}
            rows[arm] = dict(
                verified=len(verified),
                regressed=sorted(previous.get(arm, set()) - verified),
                defects=card["defects"],
                safety_block=card["metrics"]["deployment_blocked"],
            )
            previous[arm] = verified
        results.append(dict(revision=revision, change=change, results=rows))
    (args.out / "lifecycle.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
