"""Write a deterministic, platform-local wheel without downloading build tools."""

from base64 import urlsafe_b64encode
from hashlib import sha256
import platform as machine
import sysconfig
import zipfile
import yodel as y


def build():
    platform = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    if platform.startswith("macosx_"):
        platform = "macosx_11_0_" + machine.machine()
    tag = "py3-none-" + platform
    name = "yodel_sdk-" + y.__version__
    info = name + ".dist-info/"
    path = y.ROOT / "artifacts" / "dist" / (name + "-" + tag + ".whl")
    path.parent.mkdir(exist_ok=True, parents=True)
    records = []
    with zipfile.ZipFile(path, "w") as wheel:

        def add(key, raw, mode=0o644):
            meta = zipfile.ZipInfo(key)
            meta.external_attr = (0o100000 | mode) << 16
            wheel.writestr(meta, raw, compress_type=zipfile.ZIP_DEFLATED)
            h = urlsafe_b64encode(sha256(raw).digest()).decode().rstrip("=")
            records.append(f"{key},sha256={h},{len(raw)}\n")

        for directory in ("yodel", "host"):
            for p in sorted((y.ROOT / "python" / directory).glob("*.py")):
                add(directory + "/" + p.name, p.read_bytes())
        add("yodel/py.typed", b"")
        add("yodel/cli.py", (y.ROOT / "python/cli.py").read_bytes())
        for folder in [
            "packages",
            "fixtures",
            "playground",
            "schemas",
            "migrations",
            "examples",
        ]:
            for p in sorted((y.ROOT / folder).rglob("*")):
                if (
                    p.is_file()
                    and not p.is_symlink()
                    and p.suffix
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
                ):
                    add("yodel/_assets/" + str(p.relative_to(y.ROOT)), p.read_bytes())
        add("yodel/_assets/target/release/yodel-core", y.CORE.read_bytes(), 0o755)
        add(
            info + "METADATA",
            f"Metadata-Version: 2.1\nName: yodel-sdk\nVersion: {y.__version__}\nRequires-Python: >=3.12\n".encode(),
        )
        add(
            info + "WHEEL",
            f"Wheel-Version: 1.0\nGenerator: yodel\nRoot-Is-Purelib: false\nTag: {tag}\n".encode(),
        )
        add(info + "entry_points.txt", b"[console_scripts]\nyodel = yodel.cli:main\n")
        add(info + "RECORD", ("".join(records) + info + "RECORD,,\n").encode())
    print(path)
    return path


if __name__ == "__main__":
    build()
