"""Plant the second list of mistakes and see whether the rehearsal and the tests notice.

    .venv/bin/python benchmarks/safety_mutations/second.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
SDK = str(HERE.parents[1] / "python")


def play(root, *command):
    path = os.pathsep.join(filter(None, [os.environ.get("PYTHONPATH"), SDK]))
    env = dict(os.environ, PYTHONPATH=path, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(
        [sys.executable, *command], cwd=root, env=env, capture_output=True, text=True
    )
    return json.loads(p.stdout) if p.returncode == 0 else None


def one(mistake):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve() / "study"
        shutil.copytree(HERE, root, ignore=shutil.ignore_patterns("__pycache__"))
        app = root / "runner_arm/app.py"
        text = app.read_text()
        for old, new in mistake["edits"]:
            assert text.count(old) == 1, (mistake["id"], old)
            text = text.replace(old, new)
        app.write_text(text)
        scenes = play(root, "rehearse.py")
        tests = play(root, "play.py", "runner", "none")
    if scenes is None:
        scenes = {"stage": "The stage could not be set up"}
    failed = tests["failed"] if tests else dict(everyday=["crash"], thorough=[])
    return dict(id=mistake["id"], mistake=mistake["mistake"], scenes=[*scenes], **failed)


def main():
    mistakes = json.loads((HERE / "second_list.json").read_text())
    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(one, mistakes))
    for r in rows:
        print(r["id"], ", ".join(r["scenes"]) or "NOT NOTICED", "|", r["mistake"])
    for name, noticed in dict(
        rehearsal=lambda r: r["scenes"],
        everyday=lambda r: r["everyday"],
        thorough=lambda r: r["everyday"] or r["thorough"],
    ).items():
        print(f"{name}: {sum(bool(noticed(r)) for r in rows)} of {len(rows)}")


if __name__ == "__main__":
    main()
