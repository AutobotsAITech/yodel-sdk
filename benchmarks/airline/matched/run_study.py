"""Subprocess-run paired edits, persist every arm separately, and cap runtime."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from catalog import CATALOG, apply, make_world
from bench.world import generate, fingerprint

HERE = Path(__file__).resolve().parent


def run_one(repo, core, out, spec, arm, suite, timeout, protected):
    ident = spec["id"] if spec else "BASE"
    dst = out / f"{suite}-{ident}-{arm}.json"
    data = out / (
        "targeted-worlds.json" if suite == "targeted" else "legacy-worlds.json"
    )
    args = dict(
        fault=ident, arm=arm, suite=suite, protected=protected and arm == "yodel"
    )
    t = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="matched-") as td:
        td = Path(td)
        shutil.copytree(
            repo / "benchmarks/airline/bench",
            td / "bench",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copy2(HERE / "worker.py", td / "worker.py")
        if spec:
            m = spec[arm]
            p = td / "bench" / m["file"]
            p.write_text(apply(p.read_text(), m))
        partial = td / "result.json"
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-E",
                    "-s",
                    "worker.py",
                    arm,
                    str(data),
                    str(partial),
                    suite,
                    "1" if protected else "0",
                    str(repo / "python"),
                ],
                cwd=td,
                env=dict(YODEL_CORE=str(core), PATH=os.environ.get("PATH", "")),
                timeout=timeout,
                capture_output=True,
                text=True,
            )
            if partial.exists():
                args.update(json.loads(partial.read_text()))
            if proc.returncode:
                args.update(status="worker_error", error=proc.stderr[-1600:])
            elif not partial.exists():
                args.update(status="worker_error", error="no result")
        except subprocess.TimeoutExpired:
            if partial.exists():
                args.update(json.loads(partial.read_text()))
            args.update(status="timeout", error=f"timeout after {timeout}s")
        args["runtime_seconds"] = time.monotonic() - t
        dst.write_text(json.dumps(args, indent=2) + "\n")
    return args


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--suite", choices=["targeted", "legacy", "both"], default="both")
    p.add_argument("--baseline-only", action="store_true")
    p.add_argument(
        "--protected",
        action="store_true",
        help="Apply the independent intent contract to YODEL only",
    )
    p.add_argument("--jobs", type=int, default=6)
    p.add_argument("--timeout", type=int, default=60)
    a = p.parse_args()
    root = a.repo.resolve()
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    core = root / "target/release/yodel-core"
    assert core.is_file()
    target = make_world()
    legacy = [generate(1729, "smoke", r) for r in (0, 5, 8)]
    # Freeze prior to running either arm, and record digest for reproducibility.
    for name, data in (
        ("targeted-worlds", [target]),
        ("legacy-worlds", legacy),
        ("catalog", CATALOG),
    ):
        f = out / (name + ".json")
        f.write_text(json.dumps(data, indent=2) + "\n")
    manifest = dict(
        commit=subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
        ).strip(),
        catalog=fingerprint(CATALOG),
        targeted=fingerprint([target]),
        legacy=fingerprint(legacy),
        jobs=a.jobs,
        timeout_seconds=a.timeout,
        protected=a.protected,
        python=sys.version,
        paired_faults=len(CATALOG),
        target_cases=len(target["cases"]),
    )
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print("Frozen", manifest, flush=True)
    suites = ["targeted", "legacy"] if a.suite == "both" else [a.suite]
    for suite in suites:
        base = [
            run_one(root, core, out, None, arm, suite, a.timeout, a.protected)
            for arm in ("yodel", "python")
        ]
        for b in base:
            print("BASE", suite, b["arm"], b["status"], flush=True)
            if b["status"] != "completed":
                raise SystemExit(b.get("error"))
            if suite == "targeted":
                failures = {
                    k: v["problems"]
                    for k, v in b["worlds"][0]["assertions"].items()
                    if not v["pass_"]
                }
                print(
                    "baseline failing fixtures",
                    b["arm"],
                    json.dumps(failures),
                    flush=True,
                )
        if a.baseline_only:
            continue
        todo = [(spec, arm) for spec in CATALOG for arm in ("yodel", "python")]

        def one(row):
            spec, arm = row
            r = run_one(root, core, out, spec, arm, suite, a.timeout, a.protected)
            print(suite, spec["id"], arm, r["status"], flush=True)
            return r

        with ThreadPoolExecutor(a.jobs) as pool:
            list(pool.map(one, todo))


if __name__ == "__main__":
    main()
