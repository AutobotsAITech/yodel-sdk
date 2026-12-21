"""Local authoring only. No plugins, executable templates or credential resolution."""

from pathlib import Path
import tomllib
from . import Data, canonical, read, decode
from .builder import identifier

FOLDERS = "domain contracts graphs agents bindings app tests evals".split()
KINDS = dict(
    entity="domain",
    agent="agents",
    action="contracts",
    connector="bindings",
    goal="contracts",
)


def create(root: Path, files: dict[str, bytes]) -> None:
    # Preflight the whole batch, including dangling links and edited tests.
    for name, content in files.items():
        p = root / name
        if p.resolve() != p or not p.is_relative_to(root) or p.is_symlink():
            raise ValueError("PATH_ESCAPE " + name)
        if p.exists() and (not p.is_file() or read(root, name) != content):
            raise ValueError("OVERWRITE " + name)
    for name, content in files.items():
        p = root / name
        if not p.exists():
            with p.open("xb") as f:
                f.write(content)


def init(name: str) -> Data:
    root = Path.cwd() / identifier(name)
    for p in [root, *(root / f for f in FOLDERS)]:
        if p.is_symlink() or p.resolve() != p:
            raise ValueError("PATH_ESCAPE")
        p.mkdir(exist_ok=True)
    create(
        root,
        {
            "yodel.toml": f'id = "{name}"\nversion = "1.0.0"\nmodules = []\nfeatures = []\nsdk = ">=0.1,<0.2"\n'.encode(),
            "yodel.lock": b"{}\n",
        },
    )
    return dict(project=name, profile="Simulation")


def project() -> Path:
    root = Path.cwd()
    if not (root / "yodel.toml").is_file():
        choices = [
            p
            for p in root.iterdir()
            if not p.is_symlink() and p.is_dir() and (p / "yodel.toml").is_file()
        ]
        if len(choices) != 1:
            raise ValueError("PROJECT_REQUIRED")
        root = choices[0]
    identifier(tomllib.loads(read(root, "yodel.toml").decode())["id"])
    return root


def generate(kind: str, name: str) -> Data:
    identifier(name)
    root = project()
    path = f"{KINDS[kind]}/{name}.json"
    for folder in set(KINDS.values()):
        for p in (root / folder).glob("*.json"):
            other = decode(read(root, str(p.relative_to(root))))
            if other.get("id") == name and (
                p != root / path or other.get("kind") != kind
            ):
                raise ValueError("DUPLICATE_EXPORT " + name)
    missing = (
        ["effect", "authority", "issuer", "binding"]
        if kind == "action"
        else ["declaration"]
    )
    body = dict(
        kind=kind,
        id=name,
        schema=dict(
            type="object", properties={}, required=[], additionalProperties=False
        ),
        missing=missing,
    )
    create(
        root,
        {
            path: canonical(body) + b"\n",
            f"tests/{name}.test": canonical(
                dict(export=name, expect="FAIL_INCOMPLETE", missing=missing)
            )
            + b"\n",
        },
    )
    return dict(profile="Simulation", path=path, missing=missing)
