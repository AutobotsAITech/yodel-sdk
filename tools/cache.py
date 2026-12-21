"""Prefetch the reviewed release inputs for this platform. Never called during verification."""

import hashlib
import json
from pathlib import Path
import ssl
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from install import target

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "artifacts/vendor"
SYSTEM_ROOTS = Path("/etc/ssl/cert.pem")


def trust():
    # python.org builds for macOS ship no CA roots. Use the system's.
    context = ssl.create_default_context()
    if not context.cert_store_stats()["x509_ca"] and SYSTEM_ROOTS.is_file():
        context.load_verify_locations(SYSTEM_ROOTS)
    return context


def fetch(name, pin, context):
    if name.endswith(".whl"):
        package, version, *_ = name.split("-")
        with urlopen(
            f"https://pypi.org/pypi/{package}/{version}/json",
            timeout=30,
            context=context,
        ) as metadata:
            entry = next(
                r
                for r in json.load(metadata)["urls"]
                if r["filename"] == name and r["digests"]["sha256"] == pin
            )
        url = entry["url"]
        if not url.startswith("https://files.pythonhosted.org/"):
            raise ValueError("WHEEL_HOST")
    else:
        url = f"https://github.com/temporalio/cli/releases/download/v1.6.2/{name}"
    with (
        urlopen(url, timeout=120, context=context) as source,
        NamedTemporaryFile(dir=VENDOR, delete=False) as dest,
    ):
        digest = hashlib.sha256()
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
            dest.write(chunk)
    if digest.hexdigest() != pin:
        raise ValueError("CACHE_DRIFT " + name)
    Path(dest.name).replace(VENDOR / name)


if __name__ == "__main__":
    VENDOR.mkdir(parents=True, exist_ok=True)
    context = trust()
    lock = ROOT / "ops" / (target() + ".lock")
    for name, pin in json.loads(lock.read_bytes()).items():
        path = VENDOR / name
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != pin:
            print("Fetching", name, flush=True)
            fetch(name, pin, context)
