"""Discover local MLX checkpoints and serve one at a time in isolated processes."""

from contextlib import contextmanager
import hashlib
import json
import re
import select
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import URLError

from .models import NotSent, request


def checkpoints(root):
    root = root.expanduser().resolve()
    found = {}
    for directory, children, files in os.walk(root):
        children[:] = sorted(d for d in children if not d.startswith((".venv", ".git")))
        if "config.json" not in files or not any(
            f.endswith(".safetensors") for f in files
        ):
            continue
        path = Path(directory)
        name = str(path.relative_to(root)) if path != root else root.name
        found[name] = dict(provider="mlx", model=str(path), max_tokens=64)
    if not found:
        raise SystemExit(
            f"No MLX checkpoints under {root}. Use --weights to select a folder "
            "containing config.json, tokenizer files and .safetensors weights."
        )
    return found


def server_binary():
    binary = Path(sys.executable).with_name("mlx_lm.server")
    if binary.is_file():
        return str(binary)
    binary = shutil.which("mlx_lm.server")
    if not binary:
        raise SystemExit(
            "Install MLX-LM with uv pip install --python .venv/bin/python mlx-lm"
        )
    return binary


@contextmanager
def serving(cfg):
    if cfg.get("provider") != "mlx":
        yield cfg
        return

    if cfg.get("constrained"):
        with constrained(cfg) as active:
            yield active
        return

    path = Path(cfg["model"]).expanduser().resolve()
    binary = server_binary()
    host = "127.0.0.1"
    with socket.socket() as sock:
        sock.bind((host, 0))
        port = sock.getsockname()[1]
    base = f"http://{host}:{port}/v1"
    env = dict(os.environ, HF_HUB_OFFLINE="1")
    env.pop("ANTHROPIC_API_KEY", None)
    process = subprocess.Popen(
        [binary, "--model", str(path), "--host", host, "--port", str(port)],
        env=env,
    )
    try:
        deadline = time.monotonic() + 600
        while process.poll() is None:
            if time.monotonic() >= deadline:
                raise SystemExit(f"Timed out loading {path}")
            try:
                listing = request(base + "/models", dict(provider="chat", timeout=2))
            except (NotSent, URLError, TimeoutError):
                time.sleep(0.5)
                continue
            if not any(m["id"] == str(path) for m in listing["data"]):
                raise SystemExit(f"MLX server did not advertise {path}")
            yield dict(cfg, provider="chat", url=base + "/chat/completions")
            return
        raise SystemExit(
            f"MLX server exited while loading {path} ({process.returncode})"
        )
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def fingerprint(folder):
    """Stream weights once. Include filenames so shard assignments matter."""
    weights = hashlib.sha256()
    settings = hashlib.sha256()
    if not any(p.is_file() for p in folder.glob("*.safetensors")):
        raise ValueError(f"No safetensors in {folder}")
    paths = list(folder.iterdir())
    paths.extend((folder / "chat_templates").glob("*.jinja"))
    for path in sorted(paths):
        if not path.is_file() or path.suffix not in {
            ".safetensors",
            ".json",
            ".jinja",
            ".model",
            ".txt",
            ".tiktoken",
        }:
            continue
        digest = weights if path.suffix == ".safetensors" else settings
        digest.update(str(path.relative_to(folder)).encode() + b"\0")
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return dict(
        weights_sha256=weights.hexdigest(), metadata_sha256=settings.hexdigest()
    )


def worker_python(launcher, env):
    # A pip --user entry point lives in a scripts-only directory on macOS.
    # Preserve venv symlinks and never execute arbitrary shebang arguments.
    with launcher.open("rb") as stream:
        header = stream.readline(4096).decode(errors="replace").strip()
    match = re.fullmatch(
        r"#!\s*(?:/usr/bin/env\s+)?((?:/.*/)?python(?:3(?:\.\d+)?)?)", header
    )
    candidates = [
        match[1] if match else None,
        str(launcher.with_name("python")),
        str(launcher.with_name("python3")),
        sys.executable,
        getattr(sys, "_base_executable", None),
        "python3",
    ]
    probe = (
        "from importlib.util import find_spec; "
        "raise SystemExit(0 if find_spec('mlx_lm') and find_spec('mlx') else 1)"
    )
    seen = set()
    for candidate in candidates:
        python = shutil.which(candidate) if candidate else None
        if not python or python in seen:
            continue
        seen.add(python)
        # Prefer isolation. -E -P still excludes PYTHONPATH and the working
        # directory, but permits the interpreter's own user site-packages.
        for flags in (["-I"], ["-E", "-P"]):
            command = [python, *flags]
            try:
                result = subprocess.run(
                    [*command, "-c", probe], env=env, capture_output=True, timeout=15
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode == 0:
                return command
    raise SystemExit(
        f"Cannot locate Python with mlx and mlx_lm for {launcher}. "
        "Install MLX-LM with uv pip install --python .venv/bin/python mlx-lm"
    )


@contextmanager
def constrained(cfg):
    env = dict(os.environ, HF_HUB_OFFLINE="1")
    env.pop("ANTHROPIC_API_KEY", None)
    with subprocess.Popen(
        [
            *worker_python(Path(server_binary()), env),
            str(Path(__file__).with_name("constrained.py")),
            cfg["model"],
        ],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:

        def read():
            ready, _, _ = select.select(
                [process.stdout], [], [], cfg.get("timeout", 600)
            )
            if not ready:
                raise TimeoutError("MLX worker timed out")
            line = process.stdout.readline()
            if not line:
                raise RuntimeError(
                    "MLX worker exited. Check the checkpoint and MLX-LM environment."
                )
            return json.loads(line)

        def decode(prompt, width, *, single_step=False):
            request = dict(
                prompt=prompt,
                width=width,
                limit=cfg["max_tokens"],
                single_step=single_step,
            )
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            return read()

        try:
            info = read()
            print("MLX constrained decoding", info, flush=True)
            yield dict(cfg, decode=decode, runtime=info)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
