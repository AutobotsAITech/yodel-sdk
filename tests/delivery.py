"""Self-hosted release evidence. No success path grants business authority."""

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import unittest

import gateway_cases
import yodel as y
from host.policy import require
from provider_sandbox import opaque
from yodel.replay import write


def read(path):
    return y.decode(path.read_bytes())


def installed(root, binding):
    with tempfile.TemporaryDirectory() as tmp:

        def run(*args):
            return y.decode(
                subprocess.check_output(
                    [sys.executable, "-I", *args],
                    env={"PATH": os.environ["PATH"], "HOME": tmp},
                    cwd=tmp,
                    timeout=120,
                )
            )

        shadow = run(y.ROOT / "tests/shadow.py")
        write(root / "shadow-decisions.json", shadow)
        demo = run("-m", "host", "dinner", "--case", "DIN06", "--variant", "lost")
        require(
            demo["view"]["objective"] == "ACHIEVED"
            and demo["historyEvents"] > 0
            and len(demo["provider"]["calls"]) == len(demo["provider"]["effects"]) == 1,
            "INSTALLED_HOST",
        )
        write(
            root / "installed.json",
            dict(archive=binding["archive"], reproduced=True, host=demo),
        )


def drills(root):
    import test_distribution

    gateway_cases.ROOT_OUT = root / "drills"
    suite = unittest.defaultTestLoader.loadTestsFromModule(test_distribution)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    require(result.wasSuccessful() and result.testsRun and not result.skipped, "DRILL")


def references(root, quick):
    base = y.ROOT / "artifacts"
    pilot = read(
        base
        / ("diagnostic" if quick else "0.7")
        / "gateway/test_T4_A50_V02_X03_inquiry_survives_restart_within_prompt_limit.json"
    )
    stages = {s["case"]: s for s in pilot["stages"]}
    require(stages.keys() >= {"11A", "11B", "11C", "11Combined"}, "INQUIRY")
    limit = stages["11C"]
    require(
        limit["calls"] == 0
        and limit["durable"]["result"] == "BUDGET_EXHAUSTED"
        and limit["durable"]["interruptions"] == "2",
        "PROMPT_LIMIT",
    )
    journal = base / ("diagnostic/sdk" if quick else "0.8.2") / "AP"
    ap = read(journal / "AP12/lost.json")
    held = ap["witness"]["held"]
    require(
        held["operation"] == ap["calls"][0]["operation"] and len(ap["calls"]) == 1,
        "AP12",
    )
    holds = []
    for path in sorted(journal.glob("AP*/*.json")):
        state = read(path)["state"]
        if state.get("holds"):
            holds.append(
                dict(
                    schedule=path.stem,
                    case=path.parent.name,
                    operation=state.get("operation"),
                    status=state["status"],
                    holds=state["holds"],
                )
            )
    write(
        root / "inspector.json",
        dict(inquiry=stages, heldAP12=held, accountingHolds=holds),
    )


def signoff(root, binding, checks):
    checks["owner"] = "blocked"
    if not os.getenv("YODEL_EVIDENCE"):
        return
    path = Path(os.environ["YODEL_EVIDENCE"]) / "owner.json"
    if not path.exists():
        return
    try:
        data = read(path)
        require(y.digest(data) == os.getenv("YODEL_OWNER_DIGEST"), "OWNER_PIN")
        validate_owner(data, binding, int(time.time()))
        write(root / "owner.json", data)
        checks["owner"] = "passed"
    except (ValueError, KeyError, TypeError, OSError):
        checks["owner"] = "failed"


def validate_owner(data, binding, now):
    refs = data["references"]
    require(
        set(data)
        == {
            "candidate",
            "owner",
            "reviewed",
            "expires",
            "references",
            "liveEffects",
            "productionAccounting",
        }
        and data["candidate"] == y.digest(binding)
        and opaque(data["owner"])
        and data["owner"] not in refs.values()
        and type(data["reviewed"]) is int
        and type(data["expires"]) is int
        and data["reviewed"] <= now < data["expires"]
        and data["liveEffects"] is False
        and data["productionAccounting"] is False
        and set(refs)
        == {
            "inspector",
            "alertRouting",
            "releaseEvidence",
            "rollback",
            "candidateApproval",
        }
        and all(opaque(r) for r in refs.values())
        and len(set(refs.values())) == len(refs),
        "OWNER",
    )


def summary(root, report, diagnostic):
    checks = report["checks"]
    binding = report["candidate"]
    holds = []
    if checks.get("references") == "passed":
        holds.extend(read(root / "inspector.json")["accountingHolds"])
    if checks.get("stop-rollback") == "passed":
        holds.append(
            read(
                root
                / "drills/test_rollback_keeps_uncertain_hold_and_suspends_migrated_runs.json"
            )["stages"][0]["hold"]
        )
    complete = not diagnostic and not report["blockers"]
    packaged = all(
        checks.get(key) == "passed"
        for key in (
            "installation",
            "stop-rollback",
            "references",
            "compatibility",
            "redaction",
            "playground-offline",
            "playground-durable",
            "controls",
            "host",
            "offline",
            "operations",
            "sdk",
            "security",
            "owner",
        )
    )
    return dict(
        decisions=dict(
            distribution="review-required"
            if packaged and not diagnostic and not binding["dirty"]
            else "blocked",
            apiFreeze="review-required" if complete else "blocked",
            liveActivation="disabled",
            productionAccounting="disabled",
        ),
        safeMode="SIMULATION_ONLY",
        lastCompatibleBuild=binding["prior"]
        if checks.get("compatibility") == "passed"
        else None,
        ownerReview=y.digest(read(root / "owner.json"))
        if checks["owner"] == "passed"
        else None,
        syntheticHolds=holds,
        providerHolds="see protected sandbox receipt"
        if checks.get("provider-sandbox") == "passed"
        else "unknown",
        inspector="inspector.json" if checks.get("references") == "passed" else None,
        limitations=[
            "No production connector or activation",
            "Synthetic drill holds do not represent provider truth",
        ],
        signature="detached owner signature required",
    )
