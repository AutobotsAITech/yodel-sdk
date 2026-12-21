"""Authenticate the owner's detached signature and recheck the release inventory."""

import argparse
from pathlib import Path
import subprocess
import time

import yodel as y
from candidate import sha, reviewed, PROVIDER, check_profile, OFFLINE, DURABLE
from delivery import validate_owner, read
from host.policy import require
from reviews import review, REQUIRED
from provider_sandbox import check, opaque


def verify_files(root, files):
    for key, pin in files.items():
        file = root / key
        require(
            file.resolve() == file and file.is_relative_to(root) and sha(file) == pin,
            "EVIDENCE_DRIFT " + key,
        )


def verify(root, allowed, owner, now):
    require(opaque(owner), "OWNER_ID")
    path = root / "manifest.json"
    raw = path.read_bytes()
    subprocess.run(
        [
            "ssh-keygen",
            "-Y",
            "verify",
            "-f",
            allowed,
            "-I",
            owner,
            "-n",
            "yodel-release-1.0",
            "-s",
            str(path) + ".sig",
        ],
        input=raw,
        check=True,
    )
    report = y.decode(raw)
    required = (
        {row["profile"] for row in reviewed()}
        | set(REQUIRED)
        | {
            "controls",
            "installation",
            "stop-rollback",
            "references",
            "compatibility",
            "load",
            "external-inputs",
            "redaction",
            "owner",
            "matched-performance",
            "accounting-quality",
            "inquiry-quality",
        }
    )
    require(
        required <= report["checks"].keys()
        and report["status"] == "review-required"
        and not report["blockers"]
        and report["ids"] == report["completeIds"] == 160
        and not report["blockedRows"]
        and all(value == "passed" for value in report["checks"].values())
        and report["liveEffects"] is False
        and report["decisions"]
        == dict(
            distribution="review-required",
            apiFreeze="review-required",
            liveActivation="disabled",
            productionAccounting="disabled",
        ),
        "NO_GO",
    )
    binding = report["candidate"]
    dist = root.parent / "dist"
    require(
        not binding["dirty"]
        and sha(dist / "yodel-0.1.0-linux-x86_64.tar.gz") == binding["archive"]
        and sha(dist / "yodel_sdk-0.1.0-py3-none-linux_x86_64.whl") == binding["build"],
        "STALE_RELEASE",
    )
    verify_files(root, report["evidence"])
    plan = read(root / "plan.json")
    require(
        plan["candidate"] == binding
        and plan["rows"] == reviewed()
        and y.digest(plan) == report["plan"],
        "PLAN",
    )
    for name in (OFFLINE, DURABLE):
        profile = read(root / name / "manifest.json")
        require(
            profile["candidate"] == binding and profile["status"] == "passed",
            "STALE_PROFILE",
        )
        check_profile(name, profile["records"])
    for profile in ["offline", "host", "sdk", "controlled-journal", "operations"]:
        index = read(root / (profile + ".json"))
        require(index["candidate"] == binding, "STALE_INDEX")
        for item in index["records"].values():
            verify_files(root.parent, {item["path"]: item["digest"]})
    data = read(root / "owner.json")
    require(
        data["owner"] == owner and y.digest(data) == report["ownerReview"],
        "WRONG_SIGNER",
    )
    validate_owner(data, binding, now)
    require(
        review(read(root / "review.json"), binding, now).keys() == REQUIRED.keys(),
        "REVIEW",
    )
    sandbox = read(root / PROVIDER / "manifest.json")
    require(
        sandbox["candidate"] == binding and opaque(sandbox["nonce"]), "STALE_SANDBOX"
    )
    lab = root / PROVIDER / sandbox["nonce"]
    request = read(lab / "request.json")
    require(
        request["candidate"] == y.digest(binding)
        and request["nonce"] == sandbox["nonce"],
        "SANDBOX_REQUEST",
    )
    check(read(lab / "receipt.json"), request, now)
    print("Authenticated release evidence for", binding["archive"], "SIMULATION_ONLY")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--allowed-signers", type=Path, required=True)
    p.add_argument("--owner", required=True)
    args = p.parse_args()
    verify(y.ROOT / "artifacts/1.0", args.allowed_signers, args.owner, int(time.time()))
