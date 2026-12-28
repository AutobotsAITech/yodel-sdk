"""Local authoring only. No plugins, executable templates or credential resolution."""

from collections.abc import Callable
import hashlib
from pathlib import Path
import re
import tomllib
from . import ROOT, Data, canonical, digest, directory, parse_exports, read, decode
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


TEMPLATES = {
    "purchase": "examples/purchase",
    "simple": "examples/purchase",
    "runner": "examples/runner",
}


def start(name: str, template: str) -> Data:
    """Copy a small policy that already works, renamed for this project."""
    source = ROOT / TEMPLATES[template]
    root = Path.cwd() / identifier(name)
    if root.is_symlink() or root.resolve() != root:
        raise ValueError("PATH_ESCAPE")
    files = {}
    for file in ("yodel.toml", "module.yodel", "exports.json", "cases.json"):
        short = template == "simple" and file == "module.yodel"
        text = read(source, "simple.yodel" if short else file).decode()
        text = text.replace(f"{source.name}.core", f"{name}.core")
        if template == "runner" and file == "exports.json":
            text = text.replace("runner.PlaceOrder", f"{name}.PlaceOrder")
        text = text.replace(f'id = "{source.name}"', f'id = "{name}"')
        files[file] = text.encode()
    files["yodel.lock"] = canonical(pins(files.__getitem__)) + b"\n"
    root.mkdir(exist_ok=True)
    create(root, files)
    return dict(
        project=name,
        files=sorted(files),
        next=[f"cd {name}", "yodel check", "yodel test", "edit module.yodel"],
    )


def pins(load: Callable[[str], bytes]) -> Data:
    """The lock for an exports file and everything it depends on."""
    lock: Data = {}

    def visit(file: str, expected: str | None, above: tuple[str, ...]) -> None:
        raw = load(file)
        ex = parse_exports(raw)
        name = ex["module"]
        if name in above:
            raise ValueError("IMPORT_CYCLE")
        if expected not in (None, name):
            raise ValueError(f"IMPORT {file} says it is {name}")
        lock[name] = dict(
            version=ex["version"],
            dependencies=ex["dependencies"],
            rawDigest=hashlib.sha256(raw).hexdigest(),
            semanticDigest=digest(ex),
        )
        for dep, pin in ex["dependencies"].items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", dep):
                raise ValueError("IMPORT")
            if dep not in lock:
                visit(f"{dep}.json", dep, (*above, name))
            if lock[dep]["semanticDigest"] != pin:
                raise ValueError(
                    f"DEPENDENCY {name} expects {dep} {pin[:12]} and found "
                    f"{lock[dep]['semanticDigest'][:12]}"
                )

    visit("exports.json", None, ())
    return lock


def relock(root: Path) -> Data:
    """Accept the exports as they are now. Review what changed before you commit."""
    path = root / "yodel.lock"
    old = decode(read(root, "yodel.lock")) if path.exists() else {}
    new = pins(lambda file: read(root, file))
    if old != new:
        path.write_bytes(canonical(new) + b"\n")
    changed = [
        dict(
            package=name,
            old=old.get(name, {}).get("semanticDigest"),
            new=new.get(name, {}).get("semanticDigest"),
        )
        for name in sorted(old.keys() | new.keys())
        if old.get(name) != new.get(name)
    ]
    return dict(locked=sorted(new), changed=changed)


def locate(name: str | None) -> Path:
    """A shipped package by name, any folder with a policy, or the project here."""
    if name is None:
        return project()
    folder = Path(name)
    if "/" in name or (folder / "exports.json").is_file():
        return folder.resolve()
    return directory(name)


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
    missing = ["effect", "issuer", "binding"] if kind == "action" else ["declaration"]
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
