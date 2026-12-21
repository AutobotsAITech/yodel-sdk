"""Execute the locked matrix and keep external and local findings separate."""

import argparse
from pathlib import Path
import os
import platform
import subprocess
import sys
import tempfile
import time
import unittest
import yodel as y
from yodel.replay import write
from host.policy import PRIVATE_KEY, require
from candidate import OFFLINE, DURABLE, PROVIDER, declare, identity, sha, check_profile
import gateway_cases
import qualify
import test_release
from compatibility import compatibility

ARTIFACTS = y.ROOT / "artifacts"


def read(path):
    return y.decode(path.read_bytes())


def execute(script, *args):
    subprocess.run([sys.executable, "tests/" + script + ".py", *args], check=True)


def inherited(name, version, seed, quick):
    script = {"offline": "verify", "host": "verify_host", "sdk": "verify_sdk"}[name]
    args = ["--milestone", version, "--seed", str(seed)]
    folder = ARTIFACTS / version
    if quick:
        folder = (
            ARTIFACTS
            / "diagnostic"
            / {"offline": "offline", "host": "", "sdk": "sdk"}[name]
        )
        args.append("--functional")
    execute(script, *args)
    manifest = read(folder / "manifest.json")
    expected = (
        "diagnostic"
        if "--functional" in args
        else "automated_checks_passed"
        if name == "sdk"
        else "passed"
    )
    require(manifest["status"] == expected and manifest["seed"] == seed, "INHERITED")
    return folder, manifest


def archived(root, source, plan, name, observed):
    expected = {
        (r["case"] + "." if name == "controlled-journal" else "") + r["variant"]
        for r in plan["rows"]
        if r["profile"] == name
    }
    require(
        expected <= set(observed),
        "MISSING " + name + " " + str(expected - set(observed)),
    )
    # Reference only evidence for this execution. A prior successful run cannot
    # fill a missing row after a failed or interrupted suite.
    evidence = {}
    for variant in sorted(expected):
        path = source / "manifest.json"
        if name == "controlled-journal":
            case, schedule = variant.split(".", 1)
            path = (
                source / "AP/portability.json"
                if case == "S06"
                else source / "AP" / case / (schedule + ".json")
            )
            if case in {"AP05", "AP10", "AP11", "AP12", "AP13", "AP14"}:
                require(read(path)["witness"]["index"]["complete"], "MISSING_INDEX")
        elif name in {"operations", "host", "sdk"}:
            trace = source / "gateway" / (variant.split(".")[-1] + ".json")
            if name != "sdk" or ".Operations." in variant:
                path = trace
        evidence[variant] = dict(
            path=str(path.relative_to(ARTIFACTS)), digest=sha(path)
        )
    write(root / (name + ".json"), dict(candidate=plan["candidate"], records=evidence))


def operational(root, case):
    gateway_cases.ROOT_OUT = root / "gateway"
    tests = [
        t
        for group in unittest.defaultTestLoader.loadTestsFromModule(test_release)
        for t in group
        if not case or case in t._testMethodName.split("_")
    ]
    require(tests, "UNKNOWN_CASE")
    ids = [t.id() for t in tests]
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(tests))
    require(
        result.wasSuccessful()
        and not result.skipped
        and not result.expectedFailures
        and result.testsRun == len(ids),
        "OPERATIONS",
    )
    return ids


def playground(name, plan, version, diagnostic):
    seed = plan["candidate"]["seed"]
    args = ["--milestone", version, "--profile", name, "--seed", str(seed)]
    folder = ARTIFACTS / version
    if diagnostic:
        args.append("--diagnostic")
        folder = ARTIFACTS / "diagnostic" / version
    execute("qualify", *args)
    path = folder / name / "manifest.json"
    report = read(path)
    require(
        report["status"] == "passed" and report["candidate"] == plan["candidate"],
        "STALE_PROFILE",
    )
    check_profile(name, report["records"])
    return path


def external(root, plan, checks):
    from provider_sandbox import check, opaque
    from evaluation import evaluate
    from reviews import review, REQUIRED

    binding = plan["candidate"]
    lab = ARTIFACTS / ("1.0" if "archive" in binding else "0.9") / PROVIDER
    try:
        report = read(lab / "manifest.json")
        require(
            report["status"] == "passed" and report["candidate"] == binding, "STALE"
        )
        require(opaque(report["nonce"]), "NONCE")
        receipt = read(lab / report["nonce"] / "receipt.json")
        request = read(lab / report["nonce"] / "request.json")
        require(request["nonce"] == report["nonce"], "NONCE")
        require(
            request["candidate"] == y.digest(binding)
            and y.digest(receipt) == report["receipt"],
            "BINDING",
        )
        check(receipt, request, int(time.time()))
        checks[PROVIDER] = "passed"
    except (OSError, KeyError, TypeError, ValueError):
        checks[PROVIDER] = "blocked"
    # Independent reviews are external inputs, never inferred from test success.
    checks.update(dict.fromkeys(REQUIRED, "blocked"))
    for domain in ("inquiry", "accounting"):
        checks[domain + "-quality"] = "blocked"
    if not os.getenv("YODEL_EVIDENCE"):
        return
    evidence = Path(os.environ["YODEL_EVIDENCE"])
    if (evidence / "review.json").exists():
        data = read(evidence / "review.json")
        require(y.digest(data) == os.getenv("YODEL_REVIEW_DIGEST"), "UNPINNED_REVIEW")
        checks.update(review(data, binding, int(time.time())))
        write(root / "review.json", data)
    for domain in ("inquiry", "accounting"):
        if not (evidence / (domain + "-labels.json")).exists():
            continue
        labels = read(evidence / (domain + "-labels.json"))
        require(
            labels["candidate"] == y.digest(binding)
            and y.digest(labels) == os.getenv("YODEL_" + domain.upper() + "_COHORT"),
            "UNPINNED_COHORT",
        )
        result = evaluate(
            domain,
            labels,
            read(evidence / (domain + "-runs.json")),
            plan["targets"]["quality"],
            binding["seed"],
        )
        write(root / (domain + "-quality.json"), result)
        checks[domain + "-quality"] = "passed" if result["passed"] else "failed"


def findings(plan, checks):
    required = {row["profile"] for row in plan["rows"]}
    failures = sorted(
        (required - checks.keys()) | {k for k, v in checks.items() if v != "passed"}
    )
    blocked = [
        dict(row, status=checks.get(row["profile"], "blocked"))
        for row in plan["rows"]
        if checks.get(row["profile"]) != "passed"
    ]
    return dict(
        blockers=failures,
        blockedRows=blocked,
        ids=160,
        completeIds=160 - len({r["case"] for r in blocked}),
        apiFreeze="blocked" if failures else "review-required",
        workflowReadiness="simulation-only",
        liveEffects=False,
        apSandbox=checks.get("controlled-journal", "blocked"),
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--milestone", choices=["0.9", "1.0"], default="0.9")
    p.add_argument("--case")
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--functional", action="store_true")
    args = p.parse_args()
    diagnostic = args.functional or args.case
    release = args.milestone == "1.0"
    require(not release or "YODEL_ARCHIVE_SHA256" in os.environ, "RELEASE_REQUIRED")
    root = ARTIFACTS / ("diagnostic" if diagnostic else "") / args.milestone
    manifest = root / "manifest.json"
    write(manifest, dict(status="incomplete", liveEffects=False))
    wheel = qualify.artifact()
    plan = declare(root, wheel, args.seed)
    binding = plan["candidate"]
    if args.case:
        owners = {r["case"]: r["owner"] for r in plan["rows"]}
        require(args.case in owners, "UNKNOWN_CASE")
        owner = owners[args.case]
        if owner == "v0.9" or args.case in {"I03", "I04"}:
            operational(root, args.case)
        if owner != "v0.9":
            script, version = (
                ("verify", "0.3")
                if owner <= "v0.3"
                else ("verify_host", "0.7")
                if owner <= "v0.7"
                else ("verify_sdk", "0.8.2")
            )
            execute(
                script,
                "--milestone",
                version,
                "--case",
                args.case,
                "--seed",
                str(args.seed),
            )
        write(manifest, dict(status="diagnostic", case=args.case, candidate=binding))
        return
    require(diagnostic or not binding["dirty"], "DIRTY_CANDIDATE")
    require(identity(qualify.artifact(), args.seed) == binding, "NONREPRODUCIBLE_BUILD")
    checks = {}
    report = dict(
        status="incomplete",
        candidate=binding,
        plan=y.digest(plan),
        checks=checks,
        machine=dict(
            platform=platform.platform(),
            python=platform.python_version(),
            limits={
                f: Path("/sys/fs/cgroup", f).read_text().strip()
                for f in ("cpu.max", "memory.max")
                if Path("/sys/fs/cgroup", f).exists()
            },
        ),
    )
    write(manifest, report)

    def run(name, fn):
        print("Checking", name, flush=True)
        try:
            fn()
            checks[name] = "passed"
        except Exception:
            import traceback

            traceback.print_exc()
            checks[name] = "failed"
        write(manifest, report)

    def suite(name, version):
        source, summary = inherited(name, version, args.seed, args.functional)
        require(summary["commit"] == binding["commit"], "REVISION")
        observed = summary["testIds"]
        archived(root, source, plan, name, observed)
        if name == "sdk":
            archived(
                root, source, plan, "controlled-journal", summary["journalVariants"]
            )
            checks["controlled-journal"] = "passed"

    def operations():
        archived(root, root, plan, "operations", operational(root, None))
        sample = read(
            root
            / "gateway/test_O03_telemetry_loss_never_blocks_runs_or_changes_replay.json"
        )["stages"][-1]
        write(
            root / "dashboard.json",
            dict(candidate=binding, profile="queue-outage", **sample),
        )

    def replay():
        folder = Path(tempfile.mkdtemp(dir=root, prefix="compat-"))
        compatibility(folder, args.seed, binding["prior"])
        report["compatibility"] = folder.name

    run(
        "controls",
        lambda: subprocess.run(
            [
                sys.executable,
                "-m",
                "unittest",
                "discover",
                "-s",
                "tests",
                "-p",
                "test_controls.py",
            ],
            check=True,
        ),
    )
    if release:
        import delivery

        run("installation", lambda: delivery.installed(root, binding))
        run("stop-rollback", lambda: delivery.drills(root))
    run("operations", operations)
    run("compatibility", replay)
    for name, version in [("offline", "0.3"), ("host", "0.7"), ("sdk", "0.8.2")]:
        run(name, lambda: suite(name, version))
    for profile in [OFFLINE, DURABLE]:
        run(profile, lambda: playground(profile, plan, args.milestone, diagnostic))
    if release:
        run("references", lambda: delivery.references(root, args.functional))
    if args.functional:
        checks["load"] = "skipped"
    else:
        import load_release

        run("load", lambda: load_release.run(root / "load", plan["targets"]))
    run("external-inputs", lambda: external(root, plan, checks))

    if release:
        import performance

        delivery.signoff(root, binding, checks)
        performance.baseline(root, plan, checks)

    def scan():
        for path in root.rglob("*.json"):
            raw = path.read_bytes()
            require(
                not any(
                    s in raw
                    for s in (
                        b"YODEL_SEEDED_SECRET",
                        b"password=",
                        b"Authorization: Bearer",
                    )
                )
                and not PRIVATE_KEY.search(raw),
                "SECRET",
            )

    run("redaction", scan)
    require(
        identity(wheel, args.seed) == binding and read(root / "plan.json") == plan,
        "CANDIDATE_DRIFT",
    )
    report["evidence"] = {
        str(path.relative_to(root)): sha(path)
        for path in sorted(root.rglob("*.json"))
        if path != manifest
        and not any(
            parent.name.startswith("compat-")
            and parent.name != report.get("compatibility")
            for parent in path.parents
        )
    }
    report.update(findings(plan, checks))
    report["status"] = (
        "diagnostic"
        if diagnostic
        else "blocked"
        if report["blockers"]
        else "review-required"
    )
    if release:
        report.update(delivery.summary(root, report, diagnostic))
    write(manifest, report)
    print(
        "v" + args.milestone, report["status"], manifest, "blockers", report["blockers"]
    )
    if "failed" in checks.values() or (not diagnostic and report["blockers"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
