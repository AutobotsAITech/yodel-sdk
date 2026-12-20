"""Cumulative SDK and sandbox verification. Independent adoption is a separate gate."""

import argparse
from hashlib import sha256
import subprocess
import unittest
import yodel as y
from yodel.replay import write
from host.policy import require
from verify import timed, stats
import gateway_cases
import sdk_cases
import continuity_cases


def core():
    return y.digest(
        {
            str(p.relative_to(y.ROOT)): sha256(p.read_bytes()).hexdigest()
            for folder in ("src", "python", "migrations", "schemas")
            for p in sorted((y.ROOT / folder).rglob("*"))
            if p.suffix in {".py", ".rs", ".json", ".sql"}
        }
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--milestone", choices=["0.8", "0.8.1", "0.8.2"], required=True)
    parser.add_argument("--case")
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args()
    root = y.ROOT / "artifacts" / ("diagnostic" if args.case else args.milestone)
    gateway_cases.ROOT_OUT = root / "gateway"
    manifest = dict(
        status="incomplete",
        core=core(),
        seed=args.seed,
        commit=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        adoption="Independent review and comparison pending",
    )
    write(root / "manifest.json", manifest)
    owners = y.decode(y.read(y.ROOT / "playground", "owners.json"))
    cases = {
        k
        for k, v in owners.items()
        if "v0.8" <= v <= "v" + args.milestone and (not args.case or k == args.case)
    }
    require(cases, "UNKNOWN_CASE")
    suite = unittest.TestSuite()
    done = set()
    for cls in [sdk_cases.Author, sdk_cases.Operations, continuity_cases.Continuity]:
        for test in unittest.defaultTestLoader.loadTestsFromTestCase(cls):
            match = cases.intersection(test._testMethodName.split("_"))
            if match or (not args.case and cls == continuity_cases.Continuity):
                done.update(match)
                suite.addTest(test)
    if suite.countTestCases():
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        require(result.wasSuccessful() and not result.skipped, "SDK")
    if not args.case:
        manifest["cold"] = {}
        for name in ["dinner", "shopping", "returns", "inquiry"]:
            samples = stats(
                [
                    timed(lambda: subprocess.check_output(["./yodel", "check", name]))
                    for _ in range(100)
                ]
            )
            require(samples["p95Us"] <= 2000000, "CHECK_LATENCY")
            manifest["cold"][name] = samples
            write(root / name / "schemas.json", y.inputs(name)["exports"])
    require(cases == done, "UNCOVERED " + str(cases - done))
    manifest.update(
        status="diagnostic" if args.case else "automated_checks_passed",
        cases=sorted(done),
    )
    write(root / "manifest.json", manifest)


if __name__ == "__main__":
    main()
