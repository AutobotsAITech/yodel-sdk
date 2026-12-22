"""Pre-execution release inventory. A run cannot declare its own coverage."""

from hashlib import sha256
from importlib.metadata import version
import os
import platform
from pathlib import Path
import subprocess
import unittest

import yodel as y
from yodel.registry import fixture
from yodel.replay import write
from host.policy import require
from packaged import schedules

OFFLINE = "playground-offline"
DURABLE = "playground-durable"
PROVIDER = "provider-sandbox"
# First build whose shipped graphs hand over unresolved requests. Earlier
# programs have other digests.
PRIOR = "a3ec37a073644fabcdf32233b51f8e33d5980d4c"
REAL = {
    "T1": ["withdraw", "rotate", "no-guard"],
    "T2": ["late", "restart", "expired", "exhausted"],
    "T3": ["merge", "closed", "uncertain"],
    "T6": ["ack", "incomplete", "duplicate", "second", "audit-loss"],
}


def sha(file: Path):
    return sha256(file.read_bytes()).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], text=True, cwd=y.ROOT).strip()


def inventory():
    import test_01
    import test_02
    import test_03
    import test_release
    import gateway_cases
    import checkout_cases
    import catalog_cases
    import continuity_cases
    import sdk_cases

    owners = y.decode(fixture(y.ROOT / "playground", "owners.json"))
    rows = []

    def add(case, variant, profile):
        rows.append(
            dict(case=case, variant=variant, profile=profile, owner=owners[case])
        )

    for profile, classes in [
        ("offline", [test_01.Compiler, test_02.Engine, test_03.Playground]),
        (
            "host",
            [
                gateway_cases.Dinner,
                checkout_cases.Checkout,
                catalog_cases.CatalogCases,
                continuity_cases.Continuity,
            ],
        ),
        ("sdk", [sdk_cases.Author, sdk_cases.Operations]),
        ("operations", [test_release.Identity, test_release.Observability]),
    ]:
        for cls in classes:
            for test in unittest.defaultTestLoader.loadTestsFromTestCase(cls):
                for case in sorted(
                    owners.keys() & set(test._testMethodName.split("_"))
                ):
                    add(case, test.id(), profile)
    for name in sorted(schedules()):
        case = name.split(".")[0]
        for profile in (OFFLINE, DURABLE):
            add(case, name, profile)
    add("SIM01", "SIM01", OFFLINE)
    ap = y.decode(y.read(y.ROOT / "packages/accounting.ap/tests", "cases.json"))
    for case, variants in ap.items():
        for variant in variants:
            add(case, variant, "controlled-journal")
    add("S06", "swap-withdraw", "controlled-journal")
    add("S06", "independent", "adoption")
    for case, variants in REAL.items():
        for variant in variants:
            add(case, variant, PROVIDER)
    for case in ("O01", "O02", "O03"):
        add(case, "approved-destinations", "collector")
    return sorted(rows, key=lambda r: (r["case"], r["profile"], r["variant"]))


def reviewed():
    rows = inventory()
    lock = y.decode(y.read(y.ROOT / "ops", "coverage.json"))
    require(
        len({r["case"] for r in rows}) == 160 and y.digest(rows) == lock["matrix"],
        "COVERAGE_DRIFT",
    )
    for name, count in [(OFFLINE, 32), (DURABLE, 31)]:
        ids = sorted({r["case"] for r in rows if r["profile"] == name})
        require(len(ids) == count and ids == lock[name], "PLAYGROUND_DRIFT")
    return rows


def check_profile(profile, records):
    names = {r["variant"] for r in reviewed() if r["profile"] == profile}
    require(set(records) == names, "VARIANT_DRIFT")


def identity(wheel, seed):
    require(0 <= seed < 2**63, "SEED")
    tracked = {
        p: sha(y.ROOT / p) for p in git("ls-files", "-z").strip("\0").split("\0")
    }

    def tree(*prefixes):
        return y.digest({p: h for p, h in tracked.items() if p.startswith(prefixes)})

    binding = dict(
        commit=git("rev-parse", "HEAD"),
        dirty=bool(git("status", "--porcelain")),
        source=y.digest(tracked),
        build=sha(wheel),
        core=sha(y.CORE),
        adapter=tree(
            "python/host/provider.py",
            "python/host/adapter.py",
            "packages/accounting.ap/sandbox.py",
        ),
        fixtures=tree("fixtures/", "packages/", "playground/", "tests/"),
        locks={
            k: v
            for k, v in tracked.items()
            if k.endswith((".lock", "toolchain.toml", ".python-version"))
        },
        seed=seed,
        thresholds=tracked["ops/targets.json"],
        prior=PRIOR,
    )
    if "YODEL_ARCHIVE_SHA256" in os.environ:
        release = y.decode(y.read(y.ROOT, "artifacts/release.json"))
        vendors = y.decode(y.read(y.ROOT, f"ops/{release['target']}.lock"))
        require(
            release["version"] == y.__version__ == "0.1.0"
            and release["commit"] == binding["commit"]
            and release["files"]
            == {
                **tracked,
                **{"artifacts/vendor/" + name: pin for name, pin in vendors.items()},
                release["wheel"]: binding["build"],
                "target/release/yodel-core": binding["core"],
            },
            "STALE_RELEASE",
        )
        binding.update(
            archive=os.environ["YODEL_ARCHIVE_SHA256"],
            prior=release["prior"],
            release=y.digest(release),
            bundles=release["bundles"],
            target=release["target"],
            wheel=Path(release["wheel"]).name,
        )
    return binding


def declare(root, wheel, seed):
    require(
        platform.python_version() == (y.ROOT / ".python-version").read_text().strip(),
        "PYTHON_PIN",
    )
    for line in (y.ROOT / "requirements.lock").read_text().splitlines():
        if line and not line.lstrip().startswith("#"):
            package, pin = line.split("==")
            require(version(package) == pin, "PACKAGE_PIN " + package)
    rows = reviewed()
    binding = identity(wheel, seed)
    manifest = dict(
        format=1,
        candidate=binding,
        rows=rows,
        targets=y.decode(y.read(y.ROOT / "ops", "targets.json")),
    )
    write(root / "plan.json", manifest)
    return manifest
