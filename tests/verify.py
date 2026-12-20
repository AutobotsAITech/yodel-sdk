"""Cumulative release checks, independent redacted evidence and local timings."""

import argparse
from hashlib import sha256
import json
import math
import os
import platform
import resource
import runpy
import subprocess
import sys
from time import perf_counter_ns
import unittest

import yodel as y
from yodel import faults, inquiry
from yodel.oracle import assert_run
from yodel.replay import write, replay, seal
from yodel.simulation import simulate, registry, Controller
from yodel.snapshot import trusted_parameters


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def output(*command):
    return subprocess.check_output(command, text=True).strip()


def stats(ns):
    n = len(ns)
    samples = sorted(ns)
    return {
        "count": n,
        "samplesNs": ns,
        "throughput": int(n * 1e9 / sum(ns)),
        **{
            f"p{p}Us": math.ceil(samples[math.ceil(n * p / 100) - 1] / 1000)
            for p in [50, 95, 99]
        },
    }


# op -> (timed samples + 8 warm-up runs in yodel-core, p95 gate in µs)
BENCHMARKS = {"compile": (108, 100000), "authorize": (10008, 5000)}


def benchmark(request):
    runs, gate = BENCHMARKS[request["op"]]
    # Allow every run to take as long as the gate, so a machine inside the
    # limit fails the gate below instead of timing out.
    timeout = 15 + runs * gate / 1e6
    trials = []
    for _ in range(3):
        start = resource.getrusage(resource.RUSAGE_CHILDREN)
        samples = y.call("benchmark", request=request, timeout=timeout)["samples"]
        end = resource.getrusage(resource.RUSAGE_CHILDREN)
        rss = int(end.ru_maxrss / (1024 if sys.platform == "darwin" else 1))
        results = stats(samples)
        results.update(
            peakKiB=rss,
            cpuMs=int(
                1000 * (end.ru_utime + end.ru_stime - start.ru_utime - start.ru_stime)
            ),
            errors=0,
            queueDepth=0,
        )
        if request["op"] == "compile":
            require(results["p95Us"] <= gate and rss <= 262144, "compile benchmark")
        else:
            require(results["p95Us"] <= gate, "authorization benchmark")
        trials.append(results)
    return trials


def timed(fn):
    start = perf_counter_ns()
    fn()
    return perf_counter_ns() - start


def check_compiler(root, report, functional):
    report["packages"] = {}
    for name in ("dinner", "shopping", "returns", "inquiry"):
        bundle = y.compile(name)
        package = runpy.run_path(str(y.directory(name) / "builder.py"))["package"]
        built = package.build()
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "builder.generated.yodel").write_text(package.source())
        require(
            bundle["semantic"] == built["semantic"] == y.compile(name)["semantic"],
            "parity " + name,
        )
        data = y.inputs(name)
        for k, v in {
            "source.json": bundle,
            "builder.json": built,
            "yodel.lock": data["lock"],
            "program.json": bundle["semantic"],
            "obligations.json": [
                c for c in bundle["checks"] if c["result"] == "RUNTIME_CHECK"
            ],
        }.items():
            write(root / name / k, v)
        report["packages"][name] = dict(
            program=bundle["semanticDigest"],
            lock=bundle["lockDigest"],
        )
        if functional:
            output("./yodel", "check", name)
        else:
            trials = benchmark(dict(data, op="compile"))
            write(root / name / "compile.json", trials)
            report["packages"][name].update(
                p95Us=[t["p95Us"] for t in trials],
                coldCliUs=timed(lambda: output("./yodel", "check", name)) // 1000,
            )
    require(
        len({x["program"] for x in report["packages"].values()}) == 4,
        "duplicate package",
    )


def archive(root, record, seed):
    data = seal(record)
    replay(data)
    path = (
        root
        / record["case"]
        / str(seed)
        / str(record["variant"])
        / "offline"
        / "run.json"
    )
    write(path, data)
    return dict(
        run=data["id"],
        replay=f"make replay RUN={path.relative_to(y.ROOT)}",
        profile="offline",
        status="passed",
    )


def parity(root, report, seed, functional):
    matrix = {}
    for case, variants in [(k, v["variants"]) for k, v in registry().items()] + [
        ("inquiry", ["search", "ambiguous", "resolved", "approved", "verified"])
    ]:
        for variant in variants:
            r = (
                inquiry.run(variant)
                if case == "inquiry"
                else simulate(case, variant, seed)
            )
            assert_run(r)
            name = "inquiry" if case == "inquiry" else registry()[case]["name"]
            fn = y.verify if "receipt" in r["snapshot"] else y.evaluate
            python = fn(name, r["snapshot"])["decision"]
            cli = json.loads(
                output(
                    "./yodel",
                    "simulate",
                    "--fixture",
                    case,
                    "--variant",
                    variant,
                    "--seed",
                    str(seed),
                )
            )
            require(python == cli["decision"] == r["decision"], case + " parity")
            matrix[case + "." + variant] = dict(
                decision=y.digest(python),
                interfaces=["Rust", "Python", "CLI"],
                verdict=python["verdict"],
            )
            report["runs"].append(archive(root, r, seed))
    write(root / "parity.json", matrix)
    write(root / "truth.json", y.call("truth"))
    write(
        root / "pilot.json",
        {c["id"]: inquiry.pilot(c) for c in faults.vectors()["pilot"]},
    )
    name = "dinner"
    original = y.inputs(name)["source"]
    write(
        root / "changes.json",
        y.diff(y.compile(name), y.compile(name, original.replace("$25", "$26"))),
    )
    c = Controller(name, {}, seed)
    snap = c.snap
    spec = dict(
        issuer="Catalog",
        tenant=snap["tenant"],
        subject=snap["subject"],
        scope="intent",
        version="1",
    )
    facts = [
        dict(
            spec,
            version=str(i + 1),
            observed=snap["instant"],
            recorded=snap["cutoff"],
            complete=True,
            value=True,
            retracted=None,
        )
        for i in range(100)
    ]
    snap["coverage"] = dict(
        spec,
        instant=snap["instant"],
        cutoff=snap["cutoff"],
        facts=facts,
        maxAge="300000",
    )
    snap["evidence"] = [y.digest(cell) for cell in facts]
    require(c.evaluate()["decision"]["verdict"] == "ALLOW", "benchmark fixture")
    if functional:
        return
    write(root / "benchmark-snapshot.json", snap)
    req = dict(op="authorize", **trusted_parameters(c.bundle, c.ex, c.snap))
    trials = benchmark(req)
    report["authorizeP95Us"] = [t["p95Us"] for t in trials]
    write(root / "authorize.json", trials)
    write(root / "python-boundary.json", stats([timed(c.evaluate) for _ in range(100)]))


def playground(root, report, seed, functional):
    for n in faults.CONTRACTS:
        for i in range(6 if n == "RacingChannels" else 1):
            r = faults.run_contract(n, i)
            report["runs"].append(archive(root, r, seed))
    for case in faults.vectors()["phaseCases"]:
        write(root / "phases" / (case["id"] + ".json"), faults.phase(case))
    write(
        root / "independent.json",
        [faults.race(r, True) for r in faults.vectors()["races"]],
    )
    for part in ("events", "hooks", "adapter", "duplicate"):
        data = seal(faults.run_contract("LostReply"))
        if part == "duplicate":
            data["record"]["adapter"].append(data["record"]["adapter"][0])
        else:
            data["record"][part].pop(0)
        try:
            replay(data)
        except ValueError as e:
            path = root / "negative" / (part + ".json")
            write(path, data)
            write(
                path.with_suffix(".failure.json"),
                dict(
                    reason=str(e), replay=f"make replay RUN={path.relative_to(y.ROOT)}"
                ),
            )
        else:
            raise ValueError("mutation survived " + part)
    graph = y.inputs("inquiry")["exports"]["graphs"]["InquiryGraph"]
    schedules = faults.generate(graph, seed)
    write(root / "generated.json", schedules)
    coverage = {}
    for name in ("inquiry", "dinner", "shopping", "returns"):
        template = next(iter(y.inputs(name)["exports"]["graphs"].values()))
        cases = faults.generate(template, seed)
        results = []
        pairs = set()
        for case in cases:
            outcome = faults.project(case)
            pairs.add((case["node"], case["tool"], case["fault"]))
            events = case["events"]
            blocked = any(
                event
                in {
                    "below",
                    "stale",
                    "upgrade",
                    "missingApproval",
                    "expired",
                    "revoked",
                }
                for event in events[: events.index("admit")]
            )
            expected = int(not blocked)
            proven = expected and case["fault"] not in ("missingProof", "reorder")
            if not (
                outcome["calls"]
                == outcome["effects"]
                == outcome["admissions"]
                == expected
                and outcome["verified"] == bool(proven)
                and outcome["holds"] == expected - int(proven)
            ):
                write(root / "divergence.json", dict(schedule=case, actual=outcome))
                raise ValueError("Generated schedule " + str(case["index"]))
            results.append(outcome)
        total = sum(max(1, len(n["tools"])) for n in template["nodes"].values()) * len(
            faults.FAULTS
        )
        coverage[name] = dict(
            count=len(cases),
            pairs=len(pairs),
            uncovered=total - len(pairs),
            manifest=y.digest(cases),
            projection=y.digest(results),
        )
        write(root / name / "generated.json", dict(cases=cases, results=results))
        require(len(pairs) == total, "generated coverage")
    report["coverage"] = coverage
    command = f"from yodel import inputs,digest;from yodel.faults import generate;from yodel.faults import project;cases=generate(inputs('inquiry')['exports']['graphs']['InquiryGraph'],{seed});print(digest([cases,[project(c) for c in cases]]))"
    for _ in range(3):
        require(
            output(sys.executable, "-c", command)
            == y.digest([schedules, [faults.project(c) for c in schedules]]),
            "seed mismatch",
        )
    if functional:
        return
    trace = seal(faults.run_contract("LostReply"))
    generate = [timed(lambda: faults.generate(graph, seed)) for _ in range(3)]
    replay_ns = [timed(lambda: [replay(trace) for _ in range(100)]) for _ in range(3)]
    require(max(generate + replay_ns) <= 10**10, "playground benchmark")
    report["playground"] = dict(
        generate1000Ns=generate, replay100Ns=replay_ns, manifest=y.digest(schedules)
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--milestone", choices=["0.1", "0.2", "0.3"], required=True)
    p.add_argument("--seed", type=int, default=1729)
    p.add_argument("--case")
    p.add_argument("--functional", action="store_true")
    args = p.parse_args()
    if args.case:
        subprocess.run(
            ["./yodel", "test", "--case", args.case, "--seed", str(args.seed)],
            check=True,
        )
        return
    require(platform.python_version() == "3.12.8", "Python pin")
    root = (
        y.ROOT
        / "artifacts"
        / ("diagnostic/offline" if args.functional else args.milestone)
    )
    revision = output("git", "rev-parse", "HEAD")
    report = dict(
        commit=revision,
        dirty=bool(output("git", "status", "--porcelain")),
        format="1.0",
        build=sha256(y.CORE.read_bytes()).hexdigest(),
        python=platform.python_version(),
        rust=output("rustc", "--version"),
        platform=platform.platform(),
        cores=os.cpu_count(),
        seed=args.seed,
        profile="offline",
        runs=[],
        status="incomplete",
    )
    write(root / "manifest.json", report)
    forbidden = []

    def audit(event, args):
        if event.startswith(
            (
                "socket.connect",
                "socket.getaddrinfo",
                "sqlite3.connect",
                "http.client.connect",
                "smtplib.connect",
            )
        ):
            forbidden.append(event)
            raise PermissionError(event)

    sys.addaudithook(audit)
    os.environ["YODEL_TEST_SENTINEL"] = "YODEL_SEEDED_SECRET"
    suite = unittest.TestSuite()
    for i in range(1, int(args.milestone[-1]) + 1):
        suite.addTests(
            unittest.defaultTestLoader.discover("tests", pattern=f"test_0{i}.py")
        )
    owners = y.decode(faults.fixture(faults.PLAY, "owners.json"))
    require(len(owners) == 160, "case index")
    tests = [t.id() for group in suite for cls in group for t in cls]
    coverage = {
        case: [name for name in tests if case in name.split(".")[-1].split("_")]
        for case, owner in owners.items()
        if owner <= "v" + args.milestone
    }
    require(
        all(coverage.values()),
        "case missing " + str([k for k, v in coverage.items() if not v]),
    )
    write(root / "test-index.json", coverage)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    require(
        result.wasSuccessful() and not result.skipped and result.testsRun,
        "tests incomplete",
    )
    report["testIds"] = tests
    report["tests"] = result.testsRun
    check_compiler(root, report, args.functional)
    if args.milestone >= "0.2":
        parity(root, report, args.seed, args.functional)
    if args.milestone == "0.3":
        playground(root, report, args.seed, args.functional)
    require(not forbidden, "unexpected external access")
    write(
        root / "io.json",
        dict(
            profile="offline",
            forbiddenPythonEvents=forbidden,
            cliEnvironment="empty",
            providers="synthetic",
            models="disabled",
        ),
    )
    for path in root.rglob("*.json"):
        require(b"YODEL_SEEDED_SECRET" not in path.read_bytes(), "secret")
    report["status"] = "diagnostic" if args.functional else "passed"
    write(root / "manifest.json", report)
    print(f"Offline checks passed. Evidence in {root}")


if __name__ == "__main__":
    main()
