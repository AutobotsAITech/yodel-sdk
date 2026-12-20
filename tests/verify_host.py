"""Cumulative host gate. Run through make verify to include isolated offline checks."""

import argparse
import asyncio
import catalog_cases
import continuity_cases
import load_continuity
import paired
from hashlib import sha256
import platform
import subprocess
import unittest
import gateway_cases
import checkout_cases
import load_gateway
from host.sandbox import pg_bin
from host.policy import PRIVATE_KEY, require
from yodel import ROOT, decode
from yodel.registry import fixture
from yodel.simulation import registry, simulate
from yodel.oracle import assert_run
from yodel.replay import write


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--milestone", choices=["0.4", "0.5", "0.6", "0.7"], required=True
    )
    parser.add_argument("--case")
    parser.add_argument("--seed", type=int, default=1729)
    parser.add_argument(
        "--functional", action="store_true", help="Diagnostic run without load cohorts"
    )
    args = parser.parse_args()
    owners = decode(fixture(ROOT / "playground", "owners.json"))
    selected = {k for k, v in owners.items() if "v0.4" <= v <= "v" + args.milestone}
    if args.case:
        require(
            args.case in owners and owners[args.case] <= "v" + args.milestone, "CASE"
        )
        if args.case not in selected:
            subprocess.run(
                ["./yodel", "test", "--case", args.case, "--seed", str(args.seed)],
                check=True,
            )
            return
        selected = {args.case}
    diagnostic = args.functional or args.case
    root = ROOT / "artifacts" / ("diagnostic" if diagnostic else args.milestone)
    gateway_cases.ROOT_OUT = root / "gateway"
    report = dict(
        status="incomplete",
        milestone=args.milestone,
        seed=args.seed,
        profile="simulation-only",
        commit=output("git", "rev-parse", "HEAD"),
        dirty=bool(output("git", "status", "--porcelain")),
        build=sha256((ROOT / "target/release/yodel-core").read_bytes()).hexdigest(),
        registry=sha256((ROOT / "playground/registry.lock").read_bytes()).hexdigest(),
        requirements=sha256((ROOT / "requirements.lock").read_bytes()).hexdigest(),
        postgres=output(pg_bin("initdb"), "--version"),
        python=platform.python_version(),
        migrations={
            p.name: sha256(p.read_bytes()).hexdigest()
            for p in sorted((ROOT / "migrations").glob("*.sql"))
        },
    )
    write(root / "manifest.json", report)
    suite = unittest.TestSuite()
    index = {k: [] for k in sorted(selected)}
    for version, cls in [
        ("0.4", gateway_cases.Dinner),
        ("0.5", checkout_cases.Checkout),
        ("0.6", catalog_cases.CatalogCases),
        ("0.7", continuity_cases.Continuity),
    ]:
        if args.milestone < version:
            continue
        for test in unittest.defaultTestLoader.loadTestsFromTestCase(cls):
            matches = selected.intersection(test._testMethodName.split("_"))
            if not args.case or matches:
                suite.addTest(test)
                for case in matches:
                    index[case].append(test.id())
    for case, entry in registry().items():
        if case not in selected:
            continue
        for variant in entry["variants"]:
            result = simulate(case, variant, args.seed)
            assert_run(result)
            index[case].append(case + "." + variant)
            write(root / "offline" / case / (variant + ".json"), result)
    write(root / "test-index.json", index)
    require(
        all(index.values()), "uncovered " + str([k for k, v in index.items() if not v])
    )
    report["testIds"] = [t.id() for t in suite]
    if suite.countTestCases():
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        require(result.wasSuccessful() and not result.skipped, "host suite failed")
        report["tests"] = result.testsRun
    if args.milestone == "0.7" and (not args.case or args.case.startswith("SIM")):
        report["temporal"] = output("temporal", "--version")
        report["shared"] = asyncio.run(
            paired.paired(root / "shared", args.seed, args.case, shared=True)
        )
    if args.milestone == "0.7" and (not args.case or args.case in registry()):
        report["temporal"] = output("temporal", "--version")
        report["pairs"] = asyncio.run(
            paired.paired(root / "paired", args.seed, args.case)
        )
    if not diagnostic:
        baseline = decode((ROOT / "artifacts/0.3/manifest.json").read_bytes())
        require(
            baseline["status"] == "passed"
            and baseline["commit"] == report["commit"]
            and baseline["seed"] == args.seed,
            "offline gate",
        )
        load_gateway.run(root / "load", min(args.milestone, "0.5"))
        if args.milestone >= "0.6":
            load_continuity.fanout(root / "load")
        if args.milestone >= "0.7":
            load_continuity.burst(root / "load")
    for path in root.rglob("*.json"):
        data = path.read_bytes()
        require(
            not any(
                marker in data
                for marker in (
                    b"password=",
                    b"YODEL_SEEDED_SECRET",
                )
            )
            and not PRIVATE_KEY.search(data),
            "secret in artifact",
        )
    report.update(status="diagnostic" if diagnostic else "passed", cases=len(index))
    write(root / "manifest.json", report)
    print(f"Host checks {report['status']}. Evidence in {root}")


if __name__ == "__main__":
    main()
