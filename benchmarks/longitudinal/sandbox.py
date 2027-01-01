"""Containers for agent sessions and for running submitted code.

A container has no network, no API key and no hidden test. The model loop and the
grader run outside and send in one command, or one view, at a time.

    python -m benchmarks.longitudinal.sandbox      # build the images
"""

import io
import json
import os
import select
import shutil
import subprocess
import tarfile
import tempfile
import time
import uuid
from pathlib import Path, PurePosixPath

from .repo import AGENT, ARMS

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "yodel-longitudinal"
SKIP = {"docs", "__pycache__", ".pytest_cache", ".mypy_cache"}
OUTPUT = 20_000  # Characters of one command's output that the agent sees.
COMMAND_SECONDS = 120
DECIDE_SECONDS = 10
HANGS = 3
SIZE = 4_000_000  # Largest reply or repository accepted from a container.


class SandboxError(RuntimeError):
    """Docker failed. Never blame the submission for this."""


def docker(*args, data=None, timeout=60):
    try:
        run = subprocess.run(
            ["docker", *args], input=data, capture_output=True, timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        raise SandboxError(f"docker {args[0]} timed out") from exc
    if run.returncode:
        raise SandboxError(run.stderr.decode(errors="replace")[-2000:])
    return run.stdout


def build():
    """Build one image per arm. Return their ids."""
    with tempfile.TemporaryDirectory() as folder:
        context = Path(folder)
        for name in ("Cargo.toml", "Cargo.lock"):
            shutil.copy(ROOT / name, context)
        shutil.copytree(ROOT / "src", context / "src")
        ignore = shutil.ignore_patterns("__pycache__")
        shutil.copytree(ROOT / "python/yodel", context / "yodel", ignore=ignore)
        shutil.copy(Path(__file__).with_name("engine.py"), context)
        for name in ("serve.py", "yodel_tool.py", "Dockerfile"):
            shutil.copy(AGENT / name, context)
        for arm in ARMS:
            tag = f"{IMAGE}:{arm}"
            docker("build", "-q", "--target", arm, "-t", tag, folder, timeout=1800)
    return images()


def images():
    return {
        arm: docker("image", "inspect", "-f", "{{.Id}}", f"{IMAGE}:{arm}")
        .decode()
        .strip()
        for arm in ARMS
    }


def pack(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, text in sorted(files.items()):
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def unpack(data):
    """Read text files from an untrusted archive. Return (files, ignored names)."""
    files, ignored = {}, []
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for info in tar:
            path = PurePosixPath(info.name)
            if info.isdir() or SKIP & set(path.parts) or path.suffix == ".pyc":
                continue
            name = str(path)
            try:
                if not info.isreg() or path.is_absolute() or ".." in path.parts:
                    raise ValueError("not a plain file")
                files[name] = tar.extractfile(info).read().decode()
            except ValueError:  # Includes UnicodeDecodeError.
                ignored.append(name)
    return files, sorted(ignored)


def shorten(text):
    if len(text) <= OUTPUT:
        return text
    half = OUTPUT // 2
    return f"{text[:half]}\n... {len(text) - OUTPUT} characters left out ...\n{text[-half:]}"


class Sandbox:
    """One container holding one repository in /work, with a copy in /start."""

    def __init__(self, arm, files):
        self.name = f"{IMAGE}-{uuid.uuid4().hex[:12]}"
        docker(
            "run", "-d", "--rm", "--init", "--name", self.name, "--label", IMAGE,
            "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--pids-limit", "256",
            "--memory", "1g", "--memory-swap", "1g", "--cpus", "2",
            "--tmpfs", "/tmp:size=128m,mode=1777",
            "--tmpfs", "/work:size=32m,uid=10001,gid=10001,mode=755",
            "--tmpfs", "/start:size=32m,mode=755",
            f"{IMAGE}:{arm}",
        )  # fmt: skip
        try:
            data = pack(files)
            for user, folder in (("0", "/start"), ("10001", "/work")):
                self.exec("tar", "x", "-C", folder, "--no-same-owner", user=user, data=data)  # fmt: skip
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        subprocess.run(["docker", "kill", self.name], capture_output=True)

    def exec(self, *command, user="10001", data=None):
        flags = ["-i"] if data is not None else []
        return docker("exec", *flags, "-u", user, self.name, *command, data=data)

    def bash(self, command):
        """Run a shell command. Return (output, exit code)."""
        # `head` bounds the output, and `timeout` runs inside the container.
        script = f'set -o pipefail; bash -c "$1" 2>&1 | head -c {SIZE}'
        args = ["timeout", "-k", "5", str(COMMAND_SECONDS), "bash", "-c", script]
        try:
            run = subprocess.run(
                ["docker", "exec", self.name, *args, "_", command],
                capture_output=True,
                timeout=COMMAND_SECONDS + 30,
            )
        except subprocess.TimeoutExpired as exc:
            raise SandboxError("docker exec did not return") from exc
        output = shorten(run.stdout.decode(errors="replace"))
        if run.returncode in (124, 137):
            output += f"\n(stopped after {COMMAND_SECONDS} seconds)"
        elif run.returncode and not self.alive():
            raise SandboxError("the container stopped")
        return output, run.returncode

    def alive(self):
        run = subprocess.run(["docker", "inspect", self.name], capture_output=True)
        return run.returncode == 0

    def read(self, path):
        return self.exec("cat", "--", path).decode()

    def write(self, path, text):
        script = 'mkdir -p "$(dirname -- "$1")" && cat > "$1"'
        self.exec("sh", "-c", script, "_", path, data=text.encode())

    def files(self):
        return unpack(self.exec("tar", "c", "-C", "/work", "."))


class Program:
    """The submitted decide(), running in its own container.

    `error` says why it did not build, or is None.
    """

    def __init__(self, arm, files):
        self.box = Sandbox(arm, files)
        self.hangs, self.proc = 0, None
        try:
            self.error = self.start()
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.stop()
        self.box.close()

    def stop(self):
        if self.proc:
            self.proc.kill()
            self.proc.stdin.close()
            self.proc.stdout.close()
            self.proc.wait()
            self.proc = None

    def start(self):
        pipe = subprocess.PIPE
        self.buffer = b""
        self.proc = subprocess.Popen(
            ["docker", "exec", "-i", self.box.name, "python", "/opt/serve.py"],
            stdin=pipe,
            stdout=pipe,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        try:
            first = self.receive(COMMAND_SECONDS)
        except (TimeoutError, EOFError) as exc:
            if not self.box.alive():
                raise SandboxError("the container stopped") from exc
            return f"import failed: {exc}"
        return None if first.get("ready") else first.get("error", "import failed")

    def receive(self, seconds):
        end = time.monotonic() + seconds
        while b"\n" not in self.buffer:
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.proc.stdout], [], [], left)[0]:
                raise TimeoutError(f"no answer after {seconds} seconds")
            part = os.read(self.proc.stdout.fileno(), 65536)
            if not part or len(self.buffer) > SIZE:
                raise EOFError("the program stopped")
            self.buffer += part
        line, self.buffer = self.buffer.split(b"\n", 1)
        return json.loads(line)

    def __call__(self, view):
        """Return the command for one view. Raise if the program failed."""
        if self.error or self.hangs >= HANGS:
            raise RuntimeError(self.error or "the program kept hanging")
        try:
            self.proc.stdin.write(json.dumps(view).encode() + b"\n")
            reply = self.receive(DECIDE_SECONDS)
        except (TimeoutError, EOFError, BrokenPipeError):
            if not self.box.alive():
                raise SandboxError("the container stopped") from None
            self.hangs += 1
            self.stop()
            self.error = self.start()
            raise
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["command"]


if __name__ == "__main__":
    for arm, image in build().items():
        print(arm, image)
