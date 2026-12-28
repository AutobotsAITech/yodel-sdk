"""Check shipped policies and flag changes needing review against a PR base."""

import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def cli(*args):
    raw = subprocess.check_output([ROOT / "yodel", *args], cwd=ROOT)
    return json.loads(raw)


def projects(root):
    return {
        path.parent.relative_to(root)
        for folder in ("examples", "packages")
        for path in (root / folder).rglob("module.yodel")
    }


def check(previous):
    current = projects(ROOT)
    before = projects(previous) if previous else current
    if not current:
        raise ValueError("No shipped policies")
    review = False
    for project in sorted(current | before):
        print(project, flush=True)
        path = ROOT / project
        if project in current:
            cli("check", path, "--strict")
            if (path / "cases.json").is_file():
                count = cli("test", path)["passed"]
                if count < 1:
                    raise ValueError(f"Empty scenarios for {project}")
                print(f"  Passed {count} scenarios")
        if project not in current or project not in before:
            review = True
            print("  Added or removed policy")
        elif previous:
            diff = cli("diff", previous / project, path, "--json")
            if diff["reviewRequired"] or any(
                row["effect"] in {"looser", "unclear"} for row in diff["rules"]
            ):
                review = True
                print(json.dumps(diff["rules"], indent=2))
    return review


def main(base):
    with tempfile.TemporaryDirectory() as work:
        previous = None
        if base:
            previous = Path(work).resolve()
            archive = previous / "base.tar"
            subprocess.run(
                ["git", "archive", "--output", archive, base, "examples", "packages"],
                cwd=ROOT,
                check=True,
            )
            with tarfile.open(archive) as files:
                files.extractall(previous, filter="data")
        review = check(previous)
        print(f"review={str(review).lower()}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
