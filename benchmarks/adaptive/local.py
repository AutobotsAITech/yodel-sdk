"""Discover local MLX checkpoints and serve one at a time on loopback."""

from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import URLError

from .models import NotSent, request

DEFAULT_ROOT = Path.home() / "workspace/reasoning-core-mlx/Experiment-001"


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
        found[name] = dict(provider="mlx", model=str(path), max_tokens=8192)
    if not found:
        raise SystemExit(
            f"No MLX checkpoints under {root}. Use --weights to select a folder "
            "containing config.json, tokenizer files and .safetensors weights."
        )
    return found


def server_binary():
    project = DEFAULT_ROOT.parent
    for directory in (
        Path(sys.executable).parent,
        project / ".venv-selection/bin",
        project / ".venv-mlx/bin",
        DEFAULT_ROOT / ".venv/bin",
    ):
        binary = directory / "mlx_lm.server"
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
