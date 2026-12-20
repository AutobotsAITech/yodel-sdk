"""Compare sealed schedules with a clean installed wheel. Never reuse stale reports."""

import argparse
import candidate
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import yodel as y
from yodel.replay import write
from host.policy import PRIVATE_KEY, require

WALK = [
    ("dinner", "DIN01"),
    ("dinner", "DIN06"),
    ("shopping", "BUY03"),
    ("returns", "RET01"),
]
OFFLINE = "playground-offline"
DURABLE = "playground-durable"


def artifact():
    if "YODEL_ARCHIVE_SHA256" in os.environ:
        release = y.decode(y.read(y.ROOT, "artifacts/release.json"))
        path = y.ROOT / release["wheel"]
        require(sha(path) == release["files"][release["wheel"]], "WHEEL_DRIFT")
        return path
    path = subprocess.check_output(
        [sys.executable, "tools/wheel.py"], text=True
    ).strip()
    return Path(path)


def sha(file):
    return sha256(file.read_bytes()).hexdigest()


def clean(root, wheel, seed, *, matrix=False):
    with tempfile.TemporaryDirectory() as d:
        cwd = Path(d).resolve()
        require(not cwd.is_relative_to(y.ROOT), "INSTALL_LOCATION")
        uv = shutil.which("uv")
        subprocess.run(
            [uv, "venv", "--python", sys.executable, "--offline", "--no-cache", "env"],
            cwd=cwd,
            check=True,
        )
        python = cwd / "env/bin/python"
        subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--offline",
                "--no-cache",
                "--no-index",
                "--no-deps",
                "--python",
                python,
                wheel,
            ],
            cwd=cwd,
            check=True,
        )
        # The offline wheel includes trusted builder sources as reference material.
        # They are never imported by the simulation CLI.
        transcript = []

        def cli(*args):
            data = json.loads(
                subprocess.check_output([cwd / "env/bin/yodel", *args], env={}, cwd=cwd)
            )
            transcript.append(dict(command=["yodel", *args], result=data))
            return data

        for pkg, case in WALK:
            if case != "DIN06":
                default = cli("demo", pkg)
                require(
                    default["case"] == case[:3] + "01"
                    and default["profile"] == "Simulation",
                    "DEFAULT",
                )
            if case == "BUY03":
                blocked = cli(
                    "demo",
                    pkg,
                    "--case",
                    case,
                    "--variant",
                    "decline",
                    "--seed",
                    str(seed),
                )
                require(
                    blocked["variant"] == "decline" and not blocked["adapter"],
                    "DECLINE",
                )
            args = ["demo", pkg, "--case", case, "--seed", str(seed)]
            run = cli(*args)
            require(
                run["profile"] == "Simulation" and cli(*args) == run,
                case + " deterministic",
            )
            require(
                cli("demo", pkg, "--list")[case][0] == run["variant"], case + " default"
            )
            sealed = cwd / ".yodel/runs" / run["run"] / "run.json"
            before = sha(sealed)
            for view in ("inspect", "replay"):
                command = run[view].split()
                require(
                    command == ["yodel", view, "--run", run["run"]]
                    and cli(*command[1:]) == run,
                    case + " " + view,
                )
            reset = cli("reset", "--run", run["run"])
            require(
                reset["events"] == run["events"][:1]
                and reset["profile"] == "Simulation",
                "RESET",
            )
            for i in range(1, len(run["events"])):
                require(
                    cli("step", "--run", run["run"])["events"]
                    == run["events"][: i + 1],
                    "STEP",
                )
            require(
                sha(sealed) == before and cli("replay", "--run", run["run"]) == run,
                "IMMUTABLE",
            )
            events = {e["event"]: e for e in run["events"]}
            if pkg == "dinner":
                require(
                    events["CompleteReceipt"]["objective"] == "ACHIEVED"
                    and sum(e["kind"] == "call" for e in run["adapter"]) == 1,
                    "DINNER",
                )
                if case == "DIN06":
                    require(
                        events["NonfinalMiss"]["counters"]["activeHolds"] == 1, "MISS"
                    )
            if pkg == "shopping":
                require(
                    not events["ApprovalRequired"]["logLength"]
                    and "250.01" in events["ApprovalRequired"]["message"],
                    "PRICE",
                )
            if pkg == "returns":
                require(
                    events["Delivered"]["objective"] == "PENDING"
                    and events["Posted"]["payment"]["net"] == 8000
                    and "original" in run["message"],
                    "POSTED",
                )
        if "YODEL_ARCHIVE_SHA256" in os.environ:
            release = y.decode(y.read(y.ROOT, "artifacts/release.json"))
            for name, pins in release["bundles"].items():
                installed = cli("check", name)[name]
                require(
                    all(installed[k] == v for k, v in pins.items()),
                    "LOCK_DRIFT " + name,
                )
            for case in ("inquiry", "AP03", "AP05", "AP12", "X05"):
                record = cli("simulate", "--case", case)
                require(
                    record["profile"] == "Simulation"
                    and not record["adapter"]
                    and cli("replay", "--run", record["run"]) == record,
                    "REFERENCE " + case,
                )
        write(root / "SIM01" / "transcript.json", transcript)
        if matrix:
            shutil.copyfile(y.ROOT / "tests/packaged.py", cwd / "suite.py")
            keys = json.loads(
                subprocess.check_output(
                    [python, "-I", "suite.py", str(seed)], cwd=cwd, env={}
                )
            )
            shutil.copytree(cwd / "results", root / "matrix", dirs_exist_ok=True)
            return keys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--profile", choices=[OFFLINE, DURABLE, candidate.PROVIDER], required=True
    )
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--milestone", choices=["0.8.2", "0.9", "1.0"], required=True)
    # Diagnostic runs never write over, or reuse, release evidence.
    parser.add_argument("--diagnostic", action="store_true")
    args = parser.parse_args()
    output = (
        y.ROOT
        / "artifacts"
        / ("diagnostic" if args.diagnostic else "")
        / args.milestone
    )
    root = output / args.profile
    write(root / "manifest.json", dict(status="incomplete", profile=args.profile))
    wheel = artifact()
    plan = None
    if args.milestone == "1.0":
        require("YODEL_ARCHIVE_SHA256" in os.environ, "RELEASE_REQUIRED")
    if args.milestone in {"0.9", "1.0"}:
        plan = candidate.declare(root, wheel, args.seed)
        if args.profile == candidate.PROVIDER:
            from provider_sandbox import qualify

            qualify(root, plan)
            return
    else:
        require(args.profile != candidate.PROVIDER, "MILESTONE")
    registry = y.decode(y.read(y.ROOT, "playground/registry.lock"))
    regenerated = {k: sha256(y.read(y.ROOT, k)).hexdigest() for k in registry}
    require(registry == regenerated, "REGISTRY_DRIFT")
    write(root / "registry.json", regenerated)
    seed = args.seed
    manifest = dict(
        status="incomplete",
        profile=args.profile,
        wheel=sha(wheel),
        seed=seed,
        commit=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        registry=sha(y.ROOT / "playground/registry.lock"),
        core=sha(y.CORE),
        packages={
            k: y.compile(k)["semanticDigest"] for k in ["dinner", "shopping", "returns"]
        },
    )
    if plan:
        manifest["candidate"] = plan["candidate"]
    write(root / "manifest.json", manifest)
    expected = {
        prefix + f"0{i}" for prefix in ["DIN", "BUY", "RET", "SIM"] for i in range(1, 9)
    }
    records = {}
    if args.profile == OFFLINE:
        keys = clean(root, wheel, seed, matrix=True)
        records["SIM01"] = dict(
            walkthroughs=WALK, transcript=sha(root / "SIM01/transcript.json")
        )
        for key in keys:
            path = root / "matrix" / key / "trace.json"
            trace = y.decode(path.read_bytes())
            records[key] = dict(
                digest=sha(path),
                checkpoints=[e["event"] for e in trace["events"]],
                lock=trace["lock"],
                fixture=trace["fixture"],
                reproduce=f"make qualify M={args.milestone} PROFILE={OFFLINE} SEED={seed}",
            )
    else:
        import paired
        import continuity_cases
        import gateway_cases

        expected.remove("SIM01")
        offline = output / OFFLINE
        baseline = y.decode((offline / "manifest.json").read_bytes())
        require(
            baseline["status"] == "passed"
            and (not plan or baseline.get("candidate") == manifest["candidate"])
            and all(
                baseline[k] == manifest[k]
                for k in ["wheel", "seed", "commit", "registry", "core", "packages"]
            ),
            "STALE_OFFLINE",
        )
        if plan:
            candidate.check_profile(OFFLINE, baseline["records"])
            require(
                sha(offline / "SIM01/transcript.json")
                == baseline["records"]["SIM01"]["transcript"],
                "TRANSCRIPT_DRIFT",
            )
        gateway_cases.ROOT_OUT = root / "faults"
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(
            continuity_cases.Continuity
        )
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        require(result.wasSuccessful() and not result.skipped, "FAULTS")
        for shared in (False, True):
            folder = root / ("shared" if shared else "paired")
            runs = asyncio.run(paired.paired(folder, seed, shared=shared))
            for key in runs:
                command = (
                    f"make qualify M={args.milestone} PROFILE={DURABLE} SEED={seed}"
                )
                trace = offline / "matrix" / key / "trace.json"
                require(
                    sha(trace) == baseline["records"][key]["digest"],
                    "TRACE_DRIFT " + key,
                )
                old = y.decode(trace.read_bytes())
                path = folder / key / "pair.json"
                pair = y.decode(path.read_bytes())
                left, right = old["normalized"], pair["durable"]
                for i in range(max(len(left), len(right))):
                    require(
                        i < len(left) and i < len(right) and left[i] == right[i],
                        f"{key} divergence at checkpoint {i}. {command}",
                    )
                require(old["refs"] == pair["refs"], key + " PROOF")
                records[key] = dict(
                    digest=sha(path),
                    checkpoints=[e["event"] for e in right],
                    lock=old["lock"],
                    fixture=old["fixture"],
                    reproduce=command,
                )
        require(set(records) == set(baseline["records"]) - {"SIM01"}, "VARIANTS")
    require({k.split(".")[0] for k in records} == expected, "COVERAGE")
    for path in root.rglob("*.json"):
        data = path.read_bytes()
        require(
            not any(
                marker in data
                for marker in [
                    b"YODEL_SEEDED_SECRET",
                    b"password=",
                ]
            )
            and not PRIVATE_KEY.search(data),
            str(path),
        )
    if plan:
        candidate.check_profile(args.profile, records)
        require(candidate.identity(wheel, seed) == plan["candidate"], "CANDIDATE_DRIFT")
    manifest.update(status="passed", records=records, ids=sorted(expected))
    write(root / "manifest.json", manifest)
    print(args.profile, len(expected), "IDs,", len(records), "variants", root)


if __name__ == "__main__":
    main()
