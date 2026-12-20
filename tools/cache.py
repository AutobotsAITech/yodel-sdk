"""Prefetch the reviewed Linux release inputs. Never called during verification."""

import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "artifacts/vendor"


def fetch(name, pin):
    if name.endswith(".whl"):
        package, version, *_ = name.split("-")
        with urlopen(
            f"https://pypi.org/pypi/{package}/{version}/json", timeout=30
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
        urlopen(url, timeout=120) as source,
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
    for name, pin in json.loads((ROOT / "ops/linux-x86_64.lock").read_bytes()).items():
        path = VENDOR / name
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != pin:
            print("Fetching", name, flush=True)
            fetch(name, pin)
