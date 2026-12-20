"""Only named, data-only test assets may enter the offline profile."""

from hashlib import sha256
from pathlib import Path

from . import ROOT, decode, read


def fixture(base: Path, name: str) -> bytes:
    lock = decode(read(ROOT / "playground", "registry.lock"))
    key = str((base / name).relative_to(ROOT))
    if key not in lock:
        raise ValueError("UNREGISTERED_FIXTURE")
    raw = read(base, name)
    if sha256(raw).hexdigest() != lock[key]:
        raise ValueError("FIXTURE_LOCK " + key)
    return raw
