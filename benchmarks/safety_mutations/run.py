"""Plant each mistake in both versions and see which tools notice.

    .venv/bin/python benchmarks/safety_mutations/run.py

It calls no model and needs no network.
"""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SDK = str(ROOT / "python")
sys.path.insert(0, str(HERE))
from mistakes import GONE, HARMLESS, MISTAKES, RUNNER  # noqa: E402

FILES = ["attacks.py", "mistakes.py", "tests.json", "rulediff.py", "play.py", "rehearse.py"]
FOLDERS = ["common", "python_arm", "yodel_arm", "runner_arm"]
# Derived from the request like YODEL's, instead of random.
DERIVED = [
    ("python_arm/host.py", "        operation = str(uuid4())\n        line, now", "        operation = derived(self.request.job, self.terms)\n        line, now"),
    ("python_arm/host.py", "class Step(str, Enum):", 'def derived(job: str, terms: Terms) -> str:\n    """The same request always gets the same operation."""\n    return str(uuid5(NAMESPACE_OID, f"{job} {terms}"))\n\n\nclass Step(str, Enum):'),
    ("python_arm/host.py", "from uuid import uuid4\n", "from uuid import NAMESPACE_OID, uuid4, uuid5\n"),
]


def fingerprint():
    h = hashlib.sha256()
    for p in sorted([HERE / f for f in FILES] + [p for f in FOLDERS for p in (HERE / f).rglob("*") if p.suffix in (".py", ".yodel", ".json", ".toml")]):
        h.update(str(p.relative_to(HERE)).encode() + p.read_bytes())
    for name in ("runner.py", "runs.py", "rehearsal.py"):
        h.update(name.encode() + (ROOT / "python/yodel" / name).read_bytes())
    return h.hexdigest()


def sh(cmd, cwd):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", MYPYPATH=f".:{SDK}")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [os.environ.get("PYTHONPATH"), SDK]))
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=600)
    return p.returncode, (p.stdout + p.stderr).strip()


def one(args, item):
    name, arm, edits, variant = item
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for f in FILES:
            shutil.copy(HERE / f, root)
        for f in FOLDERS:
            shutil.copytree(HERE / f, root / f, ignore=shutil.ignore_patterns("__pycache__"))
        for file, old, new in (DERIVED if variant else []) + edits:
            p = root / file
            text = p.read_text()
            assert text.count(old) == 1, (name, arm, file, old)
            p.write_text(text.replace(old, new))
        row = dict(id=name, arm=arm + variant, files=sorted({e[0] for e in edits}))
        code, text = sh([*shlex.split(args.mypy), arm + "_arm", "common"], root)
        errors = [x for x in text.splitlines() if ": error:" in x and x.startswith((arm + "_arm", "common"))]
        if code and not errors and "error:" not in text:
            raise SystemExit(f"mypy didn't run: {text[-500:]}")
        row["types"] = errors
        if arm != "python":
            cli, policy = shlex.split(args.yodel), root / f"{arm}_arm/policy"
            code, text = sh([*cli, "check", "--strict", "."], policy)
            row["compile"] = text[:600] if code else None
            if code:
                return row
            code, text = sh([*cli, "verify", "."], policy)
            row["verify"] = text[:300] if code else None
            old = HERE / f"{arm}_arm/policy"
            code, text = sh([*cli, "diff", str(old), str(policy), "--json"], root)
            rows = json.loads(text)
            rows = rows if isinstance(rows, list) else rows.get("rules", rows.get("rows", rows.get("changes")))
            row["review"] = [dict(rule=r["rule"], effect=r["effect"]) for r in rows]
            for level in ("looser", "unclear"):
                row["gate_" + level] = sh([*cli, "diff", str(old), str(policy), "--fail-on", level], root)[0] != 0
        else:
            code, text = sh([sys.executable, "rulediff.py", str(HERE / "python_arm/rules.py"), "python_arm/rules.py"], root)
            if "looser" not in text:
                raise SystemExit(f"rulediff: {text[-800:]}")
            row.update(gate_looser=code == 1, gate_unclear=code in (1, 2), review=text)
        if arm == "runner":
            code, text = sh([sys.executable, "rehearse.py"], root)
            row["rehearsal"] = json.loads(text) if not code else dict(stage=text[-300:])
        code, text = sh([sys.executable, "play.py", arm, name], root)
        if code:
            row["broken"] = text[-600:]
        else:
            row.update(json.loads(text))
        return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--yodel", default=shlex.quote(str(ROOT / "yodel")))
    p.add_argument(
        "--mypy",
        default=f"{shlex.quote(sys.executable)} -m mypy --strict --cache-dir .mypy",
    )
    p.add_argument("--out", type=Path, default=HERE / "results.json")
    p.add_argument("--jobs", type=int, default=4)
    args = p.parse_args()
    mark = fingerprint()
    print("inputs", mark, flush=True)
    items = [("baseline", a, [], v) for a, v in (("python", ""), ("python", "+"), ("yodel", ""), ("runner", ""))]
    for group in (MISTAKES, HARMLESS):
        for name, e in group.items():
            items += [(name, "python", e["python"], ""), (name, "yodel", e["yodel"], "")]
            if group is MISTAKES:
                items.append((name, "python", e["python"], "+"))
                if name not in GONE:
                    items.append((name, "runner", RUNNER[name], ""))
    with ThreadPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(lambda i: one(args, i), items))
    for r in rows:
        # A fault in an unmodified version would count as catching every mistake.
        if r["id"] == "baseline":
            faults = [r["types"], r.get("compile"), r.get("verify"), r.get("broken")]
            faults += [r.get("rehearsal"), *r.get("failed", {}).values()]
            if any(faults):
                raise SystemExit(f"The unmodified {r['arm']} version fails: {faults}")
    args.out.write_text(json.dumps(dict(inputs=mark, rows=rows), indent=1) + "\n")
    print(len(rows), "runs saved to", args.out)


if __name__ == "__main__":
    main()
