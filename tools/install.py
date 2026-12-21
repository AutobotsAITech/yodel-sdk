"""Offline installation from an independently checksummed, freshly unpacked release."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
import subprocess
import tarfile
import venv
import zipfile


TARGETS = {("Linux", "x86_64"): "linux-x86_64", ("Darwin", "arm64"): "macos-arm64"}


def target():
    """Name the release target of this machine. Each has ops/<target>.lock."""
    machine = (platform.system(), platform.machine())
    if machine not in TARGETS:
        raise ValueError("UNSUPPORTED_PLATFORM " + "-".join(machine))
    return TARGETS[machine]


def validate(root):
    manifest = json.loads((root / "artifacts/release.json").read_bytes())
    if manifest["mode"] != "SIMULATION_ONLY" or manifest["liveEffects"] is not False:
        raise ValueError("UNSAFE_PROFILE")
    if manifest["target"] != target():
        raise ValueError("WRONG_PLATFORM " + manifest["target"])
    vendor = root / "artifacts/vendor"
    pins = json.loads((root / "ops" / (target() + ".lock")).read_bytes())
    if set(p.name for p in vendor.iterdir()) != set(pins) or any(
        manifest["files"].get("artifacts/vendor/" + k) != pin for k, pin in pins.items()
    ):
        raise ValueError("RELEASE_CACHE")
    for name, pin in manifest["files"].items():
        path = root / name
        if (
            path.resolve() != path
            or not path.is_relative_to(root)
            or sha256(path.read_bytes()).hexdigest() != pin
        ):
            raise ValueError("RELEASE_INTEGRITY " + name)
    if manifest["wheel"] not in manifest["files"] or not manifest["wheel"].endswith(
        ".whl"
    ):
        raise ValueError("WHEEL")
    return root / manifest["wheel"]


def install(host):
    root = Path(__file__).resolve().parents[1]
    wheel = validate(root)
    if platform.python_version() != (root / ".python-version").read_text().strip():
        raise ValueError("PYTHON_PIN")
    env = root / ".venv"
    if env.exists() or env.is_symlink():
        raise ValueError("FRESH_INSTALL_REQUIRED")
    python = env / "bin/python"
    venv.create(env, with_pip=True, symlinks=True)
    vendor = root / "artifacts/vendor"
    cmd = [
        python,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "install",
        "--no-cache-dir",
        "--no-index",
        "--no-deps",
        "--no-compile",
        wheel,
    ]
    if host:
        cmd.extend(["--find-links", vendor, "-r", root / "requirements.lock"])
        with zipfile.ZipFile(next(vendor.glob("pgserver-*.whl"))) as pg:
            pg.extractall(env)
        for exe in (env / "pgserver/pginstall/bin").iterdir():
            exe.chmod(0o755)
        with tarfile.open(next(vendor.glob("temporal_cli_*.tar.gz"))) as cli:
            cli.extract("temporal", env / "bin", filter="data")
    subprocess.run(cmd, check=True)
    subprocess.run(
        [python, "-I", "-c", "import yodel; print(yodel.__version__, yodel.CORE)"],
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", action="store_true")
    install(parser.parse_args().host)
