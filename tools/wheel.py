"""Write a deterministic, platform-local wheel without downloading build tools."""

from base64 import urlsafe_b64encode
from hashlib import sha256
import platform as machine
import sysconfig
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path
import zipfile
import yodel as y


def build():
    # Do not package ignored credentials, scratch fixtures or local plugins.
    tracked = (
        subprocess.check_output(["git", "ls-files", "-z"], cwd=y.ROOT)
        .decode()
        .split("\0")
    )
    with TemporaryDirectory(dir=y.ROOT) as folder:
        staged = assemble(Path(folder), tracked)
        target = y.ROOT / "artifacts" / "dist" / staged.name
        target.parent.mkdir(exist_ok=True, parents=True)
        staged.replace(target)
        print(target)
        return target


def assemble(folder, tracked):
    # Enforce the release gate even when invoked outside the Makefile.
    for key in sorted(tracked):
        path = Path(key)
        if path.name == "module.yodel" and path.parts[0] in (
            "packages",
            "examples",
            "fixtures",
        ):
            with y.load(y.ROOT / path.parent) as policy:
                y.require_clean(policy.bundle)
    platform = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    if platform.startswith("macosx_"):
        platform = "macosx_11_0_" + machine.machine()
    tag = "py3-none-" + platform
    name = "yodel_sdk-" + y.__version__
    info = name + ".dist-info/"
    path = folder / (name + "-" + tag + ".whl")
    path.parent.mkdir(exist_ok=True, parents=True)
    records = []
    with zipfile.ZipFile(path, "w") as wheel:

        def add(key, raw, mode=0o644):
            meta = zipfile.ZipInfo(key)
            meta.external_attr = (0o100000 | mode) << 16
            wheel.writestr(meta, raw, compress_type=zipfile.ZIP_DEFLATED)
            h = urlsafe_b64encode(sha256(raw).digest()).decode().rstrip("=")
            records.append(f"{key},sha256={h},{len(raw)}\n")

        for key in sorted(tracked):
            p = Path(key)
            if (
                p.parent in (Path("python/yodel"), Path("python/host"))
                and p.suffix == ".py"
            ):
                add(str(p.relative_to("python")), y.read(y.ROOT, key))
            elif key == "python/cli.py":
                add("yodel/cli.py", y.read(y.ROOT, key))
            elif key in {
                "SDK.md",
                "HOSTED.md",
                "PRODUCTION.md",
                "ops/RELEASE.md",
                "LICENSE",
                "NOTICE",
            } or (
                p.parts
                and p.parts[0]
                in {
                    "packages",
                    "fixtures",
                    "playground",
                    "schemas",
                    "migrations",
                    "examples",
                }
                and (
                    p.suffix
                    in {
                        ".json",
                        ".lock",
                        ".yodel",
                        ".txt",
                        ".md",
                        ".sql",
                        ".test",
                        ".toml",
                    }
                    or p.name == "builder.py"
                    or key == "examples/protect.py"
                )
            ):
                add("yodel/_assets/" + key, y.read(y.ROOT, key))
        add(info + "LICENSE", y.read(y.ROOT, "LICENSE"))
        add(info + "NOTICE", y.read(y.ROOT, "NOTICE"))
        add("yodel/py.typed", b"")
        add("yodel/_assets/target/release/yodel-core", y.CORE.read_bytes(), 0o755)
        add(
            info + "METADATA",
            f"Metadata-Version: 2.1\nName: yodel-sdk\nVersion: {y.__version__}\nLicense: Apache-2.0\nRequires-Python: >=3.12\n".encode(),
        )
        add(
            info + "WHEEL",
            f"Wheel-Version: 1.0\nGenerator: yodel\nRoot-Is-Purelib: false\nTag: {tag}\n".encode(),
        )
        add(info + "entry_points.txt", b"[console_scripts]\nyodel = yodel.cli:main\n")
        add(info + "RECORD", ("".join(records) + info + "RECORD,,\n").encode())
    return path


if __name__ == "__main__":
    build()
