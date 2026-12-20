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


def core_files():
    return {
        str(p.relative_to(y.ROOT)): sha256(p.read_bytes()).hexdigest()
        for folder in ("src", "python", "migrations", "schemas")
        for p in sorted((y.ROOT / folder).rglob("*"))
        if p.suffix in {".py", ".rs", ".json", ".sql"}
    }


def core():
    return y.digest(core_files())


def check_generic_diff(baseline):
    # Remove only the exact reviewed generic changes, then reproduce the
    # original v0.8 core digest. Never rewrite the independent AP baseline.
    files = core_files()
    changes = y.decode(y.read(y.ROOT / "ops", "generic-changes.json"))
    for path, (before, after) in changes.items():
        require(files.get(path) == after, "S06 CORE_DRIFT " + path)
        if before is None:
            del files[path]
        else:
            files[path] = before
    require(y.digest(files) == baseline["core"], "S06 CORE_DRIFT")
    return changes


def reject_bad_graphs():
    for defect in ["tag", "handoff", "escalation", "bound", "bypass", "origin"]:
        data = y.inputs("accounting.ap")
        ex = data["exports"]
        graph = ex["graphs"]["InvoiceReconciliationGraph"]
        nodes = graph["nodes"]
        if defect == "tag":
            nodes["extract"]["edges"].pop("invalid")
        if defect == "handoff":
            nodes["extract"]["input"] = "APState"
        if defect == "escalation":
            ex["harnesses"]["ExtractHarness"]["writes"].append("approval")
        if defect == "bound":
            graph["bounds"]["steps"] = "0"
        if defect == "bypass":
            nodes["match"]["edges"]["vacantMatch"] = "draft"
        if defect == "origin":
            nodes["wait"]["edges"]["decision"] = "refresh"
        data["lock"]["accounting.core"]["semanticDigest"] = y.digest(ex)
        try:
            y.call("compile", **data)
        except ValueError as error:
            require("LOCK" not in str(error), "INVALID_TEST " + defect)
        else:
            raise AssertionError("Accepted graph " + defect)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--milestone", choices=["0.8", "0.8.1", "0.8.2"], required=True)
    parser.add_argument("--functional", action="store_true")
    parser.add_argument("--case")
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args()
    root = (
        y.ROOT
        / "artifacts"
        / ("diagnostic/sdk" if args.case or args.functional else args.milestone)
    )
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
    manifest["testIds"] = [t.id() for t in suite]
    if suite.countTestCases():
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        require(result.wasSuccessful() and not result.skipped, "SDK")
    if not args.case and not args.functional:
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
    if any(k.startswith("AP") or k == "S06" for k in cases):
        import ap_cases
        import jsonschema
        import runpy
        from yodel.vectors import catalog, run
        from yodel.replay import replay, seal

        baseline = y.decode(y.read(ap_cases.ROOT, "baseline.json"))
        changes = check_generic_diff(baseline)
        for file, source in [
            ("module.yodel", "reconcile.yodel.txt"),
            (
                "graphs/InvoiceReconciliationGraph.json",
                "InvoiceReconciliationGraph.json",
            ),
        ]:
            require(
                y.read(ap_cases.ROOT, file)
                == y.read(y.ROOT / "fixtures/accounting", source),
                "AP_SOURCE",
            )
        built = runpy.run_path(str(ap_cases.ROOT / "builder.py"))["build"]()
        bundle = y.compile("accounting.ap")
        require(y.compile(*built)["semantic"] == bundle["semantic"], "AP_PARITY")
        jsonschema.validate(bundle, y.decode(y.read(y.ROOT / "schemas", "ir-1.0.json")))
        reject_bad_graphs()
        write(root / "AP" / "program.json", bundle)
        for name, spec in catalog().items():
            for variant in spec["variants"]:
                record = run(name, variant)
                require(replay(seal(record)) == record, "VECTOR")
        selected = cases.intersection(set(ap_cases.CASES) | {"S06"})
        ap_cases.run(root / "AP", selected, load_trial=not args.functional)
        manifest["journalVariants"] = sorted(
            c + "." + v
            for c in selected
            if c in ap_cases.CASES
            for v in ap_cases.CASES[c]
        ) + (["S06.swap-withdraw"] if "S06" in selected else [])
        done.update(selected)
        manifest["accounting"] = dict(
            baseline=baseline,
            program=bundle["semanticDigest"],
            coreChanged=bool(changes),
            genericDiff=changes,
        )
    if "SIM01" in cases:
        import qualify

        qualify.clean(root, qualify.artifact(), args.seed)
        done.add("SIM01")
    require(cases == done, "UNCOVERED " + str(cases - done))
    manifest.update(
        status="diagnostic"
        if args.case or args.functional
        else "automated_checks_passed",
        cases=sorted(done),
    )
    write(root / "manifest.json", manifest)


if __name__ == "__main__":
    main()
