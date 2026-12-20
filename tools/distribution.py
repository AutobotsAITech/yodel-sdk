"""Build a deterministic archive and qualify only files extracted from it."""

import argparse
import gzip
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

import yodel as y
from host.policy import require
from yodel.replay import write
import wheel

OUT = y.ROOT / "artifacts"
DIST = OUT / "dist"
ARCHIVE = DIST / f"yodel-{y.__version__}-linux-x86_64.tar.gz"
PRIOR = "f7ff4584bba83d408ea681268a163f428a636891"
PACKAGES = ("dinner", "shopping", "returns", "inquiry", "accounting.ap", "refund")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], text=True, cwd=y.ROOT).strip()


def bundle(target, sdk):
    source = git("ls-files", "-z").strip("\0").split("\0")
    names = sorted(
        [*source, str(y.CORE.relative_to(y.ROOT)), str(sdk.relative_to(y.ROOT))]
    )
    manifest = dict(
        version=y.__version__,
        commit=git("rev-parse", "HEAD"),
        prior=PRIOR,
        mode="SIMULATION_ONLY",
        liveEffects=False,
        wheel=str(sdk.relative_to(y.ROOT)),
        bundles={
            k: {field: result[field] for field in ("lockDigest", "semanticDigest")}
            for k in PACKAGES
            for result in [y.compile(k)]
        },
        files={},
    )
    with (
        target.open("wb") as raw,
        gzip.GzipFile(
            filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=1
        ) as stream,
        tarfile.open(fileobj=stream, mode="w") as archive,
    ):

        def add(name, data, mode=0o644):
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = mode
            archive.addfile(entry, io.BytesIO(data))

        for name in names:
            data = y.read(y.ROOT, name)
            require(
                not any(
                    b"-----BEGIN " + value in data
                    for value in [
                        b"PRIVATE KEY-----",
                        b"OPENSSH PRIVATE KEY-----",
                    ]
                ),
                "PRIVATE_KEY",
            )
            manifest["files"][name] = hashlib.sha256(data).hexdigest()
            add(
                name,
                data,
                0o755 if name in {"yodel", "target/release/yodel-core"} else 0o644,
            )
        pins = y.decode(y.read(y.ROOT, "ops/linux-x86_64.lock"))
        for name, pin in pins.items():
            path = OUT / "vendor" / name
            require(
                path.is_file() and not path.is_symlink() and sha(path) == pin,
                "RELEASE_CACHE " + name,
            )
            key = str(path.relative_to(y.ROOT))
            manifest["files"][key] = pin
            add(key, path.read_bytes())
        add("artifacts/release.json", y.canonical(manifest))
    return manifest


def build():
    require(
        sys.platform == "linux" and os.uname().machine == "x86_64",
        "UNSUPPORTED_PLATFORM",
    )
    sdk = wheel.build()
    with tempfile.TemporaryDirectory(dir=DIST) as tmp:
        staged = Path(tmp) / ARCHIVE.name
        manifest = bundle(staged, sdk)
        staged.replace(ARCHIVE)
    (DIST / "SHA256SUMS").write_text(
        "".join(f"{sha(p)}  {p.name}\n" for p in (ARCHIVE, sdk))
    )
    print(ARCHIVE, sha(ARCHIVE), flush=True)
    return manifest


def run(args):
    verify = args.action == "verify"
    profile = args.profile
    require(
        verify
        or profile in {"provider-sandbox", "playground-offline", "playground-durable"},
        "PROFILE",
    )
    diagnostic = verify and (args.functional or args.case)
    # No installer, build or synthetic subprocess receives the lab identity.
    lab = {
        k: os.environ.pop(k) for k in list(os.environ) if k.startswith("YODEL_SANDBOX_")
    }
    folder = "diagnostic/1.0" if diagnostic else "1.0"
    report = OUT / folder / ("" if verify else profile) / "manifest.json"
    write(report, dict(status="incomplete", liveEffects=False))
    manifest = build()
    archive_digest = sha(ARCHIVE)
    if not diagnostic:
        require(not git("status", "--porcelain"), "DIRTY_DISTRIBUTION")
    with tempfile.TemporaryDirectory(prefix="yd-release-") as tmp:
        root = Path(tmp) / "install"
        tree = git("write-tree") if diagnostic else "HEAD"
        # Only the verifier needs history for cross-version replay. Never check
        # out the clone: every executed file must come from the tarball.
        subprocess.run(
            [
                "git",
                "clone",
                "-q",
                "--local",
                "--no-hardlinks",
                "--no-checkout",
                y.ROOT,
                root,
            ],
            check=True,
        )
        subprocess.run(
            ["git", "read-tree", tree],
            cwd=root,
            check=True,
        )
        with tarfile.open(ARCHIVE) as tar:
            tar.extractall(root, filter="data")
        artifacts = root / "artifacts"
        sdk = root / manifest["wheel"]
        require(
            sha(ARCHIVE) == archive_digest
            and y.decode((artifacts / "release.json").read_bytes()) == manifest,
            "ARCHIVE_DRIFT",
        )
        subprocess.run(
            [sys.executable, "-I", "tools/install.py", "--host"], cwd=root, check=True
        )
        python = root / ".venv/bin/python"
        env = dict(
            os.environ,
            PYTHONPATH=str(root / "python"),
            PATH=os.pathsep.join(
                [
                    str(root / ".venv/bin"),
                    str(root / ".venv/pgserver/pginstall/bin"),
                    os.environ["PATH"],
                ]
            ),
            YODEL_ARCHIVE_SHA256=archive_digest,
        )
        if profile == "provider-sandbox":
            env.update(lab)
        if env.get("YODEL_EVIDENCE"):
            env["YODEL_EVIDENCE"] = str(Path(env["YODEL_EVIDENCE"]).resolve())
        if verify:
            # Independent compiler output and wheel, including file order and modes.
            subprocess.run(
                [
                    "cargo",
                    "build",
                    "--release",
                    "--offline",
                    "--locked",
                    "--target-dir",
                    Path(tmp) / "rebuild",
                ],
                cwd=root,
                check=True,
            )
            require(
                sha(Path(tmp) / "rebuild/release/yodel-core")
                == sha(root / "target/release/yodel-core"),
                "CORE_REBUILD",
            )
            subprocess.run(
                [python, "tools/distribution.py", "build"],
                cwd=root,
                env=env,
                check=True,
            )
            require(
                sha(artifacts / "dist" / ARCHIVE.name) == archive_digest,
                "ARCHIVE_REBUILD",
            )
            command = [
                "tests/verify_release.py",
                "--milestone",
                "1.0",
                "--case",
                args.case,
            ]
            if args.functional:
                command.append("--functional")
        else:
            command = ["tests/qualify.py", "--milestone", "1.0", "--profile", profile]
        # The only permitted prior inputs are independently revalidated by the
        # consumer. An interrupted run cannot inherit a previous passing suite.
        reuse = (
            "provider-sandbox"
            if verify
            else "playground-offline"
            if profile == "playground-durable"
            else None
        )
        if reuse and (OUT / "1.0" / reuse).exists():
            shutil.copytree(OUT / "1.0" / reuse, artifacts / "1.0" / reuse)
        result = subprocess.run(
            [python, *command, "--seed", args.seed], cwd=root, env=env
        )
        require(
            sha(ARCHIVE) == archive_digest
            and sha(sdk) == sha(y.ROOT / manifest["wheel"]),
            "RELEASE_DRIFT",
        )
        for name, pin in manifest["files"].items():
            require(sha(root / name) == pin == sha(y.ROOT / name), "FILE_DRIFT " + name)
        # Preserve references even on a no-go. Publish the summary last.
        for file in artifacts.rglob("*"):
            key = file.relative_to(artifacts)
            if (
                key.parts[0] in {"dist", "release.json", "vendor"}
                or not file.is_file()
                or file == artifacts / report.relative_to(OUT)
            ):
                continue
            if reuse and key.parts[:2] == ("1.0", reuse):
                continue
            dest = OUT / key
            require(
                dest.parent.absolute() == dest.parent.resolve()
                and not file.is_symlink(),
                "EVIDENCE_PATH",
            )
            dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (
                tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp,
                file.open("rb") as src,
            ):
                shutil.copyfileobj(src, tmp)
            os.replace(tmp.name, dest)
        staged = artifacts / report.relative_to(OUT)
        if staged.exists():
            write(report, y.decode(staged.read_bytes()))
        print(report, flush=True)
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["build", "verify", "qualify"])
    p.add_argument("--profile")
    p.add_argument("--case", default="")
    p.add_argument("--functional", action="store_true")
    p.add_argument("--seed", default="1729")
    args = p.parse_args()
    if args.action == "build":
        build()
    else:
        run(args)
