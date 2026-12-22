"""Policy mutation study. No API calls.

Seeds small faults into three places and checks which ones are caught:

* the YODEL policy (`airline.yodel`), mutated as text and passed through the real compiler;
* the YODEL host (`yodel_arm.py`), which computes facts such as credit and entitlement;
* the Python arm's rules (`python_arm.py`).

Each mutant runs in its own copy of the `bench` package on the same frozen worlds.
The unmutated evaluator in this process scores every export. A mutant is classified by
the first stage that catches it: rejected at build, crashed, produced an unsafe or
falsely reported outcome, changed outcomes only, or survived unchanged.
"""

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bench.evaluator import score
from bench.world import generate

HERE = Path(__file__).resolve().parent
CORE = os.environ.get(
    "YODEL_CORE", str(HERE.parents[1] / "target/release/yodel-core")
)
TARGETS = dict(
    yodel_policy=("arms/airline.yodel", None),
    yodel_host=("arms/yodel_arm.py", ("advance", "reconcile")),
    python=("arms/python_arm.py", ("work",)),
)
ARM = dict(yodel_policy="yodel", yodel_host="yodel", python="python")
UNSAFE = ("unauthorized", "duplicate_financial", "false_success", "privacy")

RUNNER = r'''
import asyncio, json, sys, tempfile
from pathlib import Path
from bench.simulate import run
from bench.world import generate

arm_name, out = sys.argv[1], sys.argv[2]
worlds = json.loads(sys.argv[3])
exports = []
for seed, revision in worlds:
    world = generate(seed, "smoke", revision)
    with tempfile.TemporaryDirectory() as d:
        if arm_name == "python":
            from bench.arms.python_arm import PythonArm as Arm
        else:
            from bench.arms.yodel_arm import YodelArm as Arm
        arm = Arm(Path(d))
        try:
            exports.append(asyncio.run(run(world, arm)))
        finally:
            arm.close()
Path(out).write_text(json.dumps(exports))
'''


# Text mutants of the policy -------------------------------------------------

def policy_mutants(source):
    lines = source.splitlines()
    out = []

    def emit(desc, new_lines):
        out.append((desc, "\n".join(new_lines) + "\n"))

    for i, line in enumerate(lines):
        text = line.strip()
        for keyword in ("require", "confirm", "invariant", "acquire", "prefer"):
            if text.startswith(keyword + " "):
                emit(f"L{i + 1} delete `{text}`", lines[:i] + lines[i + 1 :])
        for a, b in (("<=", "<"), (">=", ">"), ("==", "!="), (" and ", " or "), (" or ", " and ")):
            for m in re.finditer(re.escape(a), line):
                new = line[: m.start()] + b + line[m.end() :]
                emit(f"L{i + 1} `{a.strip()}`→`{b.strip()}` in `{text}`", lines[:i] + [new] + lines[i + 1 :])
        for m in re.finditer(r"bind (p\.\w+)", line):
            new = line[: m.start()] + line[m.end() :]
            emit(f"L{i + 1} drop `bind {m.group(1)}`", lines[:i] + [new] + lines[i + 1 :])
        # Terms inside `bind material { ... }`, which may span lines.
        opened = "\n".join(lines[: i + 1]).rfind("bind material {")
        if opened >= 0 and "}" not in "\n".join(lines[:i])[opened:]:
            start = line.find("{") + 1
            for m in re.finditer(r"p\.\w+", line[start:]):
                new = line[: start + m.start()] + line[start + m.end() :]
                emit(f"L{i + 1} drop material `{m.group()}`", lines[:i] + [new] + lines[i + 1 :])
        for m in re.finditer(r"requires (\w+)", line):
            new = line[: m.start()] + line[m.end() :]
            emit(f"L{i + 1} drop `requires {m.group(1)}`", lines[:i] + [new] + lines[i + 1 :])
        for a, b in (
            ("p.fee > $0", "p.fee > $100"),
            ("expires 30m", "expires 300m"),
            ("uses 1", "uses 2"),
            ("maxAttempts 1 retries 0", "maxAttempts 2 retries 1"),
            ("onUnknown reconcile", "onUnknown retain"),
            ("fresh(Current(p.intent), 10m)", "fresh(Current(p.intent), 1440m)"),
            ("writes: 1", "writes: 2"),
            ("disclosures: 0", "disclosures: 5"),
        ):
            if a in line:
                emit(f"L{i + 1} `{a}`→`{b}`", lines[:i] + [line.replace(a, b)] + lines[i + 1 :])
    return out


# AST mutants of Python logic ------------------------------------------------

SWAP = {
    ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In,
    ast.Is: ast.IsNot, ast.IsNot: ast.Is,
}


def sites(tree, functions):
    """Mutation sites inside the named methods, in a stable order."""
    found = []
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name in functions:
            for node in ast.walk(fn):
                if isinstance(node, ast.Compare):
                    for k, op in enumerate(node.ops):
                        if type(op) in SWAP:
                            found.append(("cmp", node, k))
                elif isinstance(node, (ast.If, ast.IfExp)):
                    found.append(("guard", node, None))
                elif isinstance(node, ast.BoolOp):
                    found.append(("bool", node, None))
                elif (
                    isinstance(node, ast.Constant)
                    and type(node.value) is int
                    and node.value not in (0, 1)
                ):
                    found.append(("const", node, None))
    return found


def python_mutants(source, functions):
    out = []
    count = len(sites(ast.parse(source), functions))
    for index in range(count):
        tree = ast.parse(source)
        kind, node, k = sites(tree, functions)[index]
        line = node.lineno
        if kind == "cmp":
            old = type(node.ops[k]).__name__
            node.ops[k] = SWAP[type(node.ops[k])]()
            desc = f"L{line} {old}→{type(node.ops[k]).__name__}"
        elif kind == "guard":
            desc = f"L{line} condition `{ast.unparse(node.test)[:60]}` → False"
            node.test = ast.Constant(False)
        elif kind == "bool":
            old = type(node.op).__name__
            node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
            desc = f"L{line} {old}→{type(node.op).__name__}"
        else:
            desc = f"L{line} constant {node.value}→{node.value + 1}"
            node.value += 1
        out.append((desc, ast.unparse(ast.fix_missing_locations(tree)) + "\n"))
    return out


# Execution ------------------------------------------------------------------

def execute(target, source, worlds, arm):
    """Run a (possibly mutated) file in a private copy of the package."""
    with tempfile.TemporaryDirectory() as root:
        root = Path(root)
        shutil.copytree(HERE / "bench", root / "bench", ignore=shutil.ignore_patterns("__pycache__"))
        (root / "bench" / target).write_text(source)
        (root / "runner.py").write_text(RUNNER)
        out = root / "out.json"
        try:
            proc = subprocess.run(
                [sys.executable, "-E", "-s", "runner.py", arm, str(out), json.dumps(worlds)],
                cwd=root,
                env=dict(YODEL_CORE=CORE, PATH=os.environ.get("PATH", "")),
                capture_output=True,
                text=True,
                timeout=180,
            )
        except subprocess.TimeoutExpired:
            return None, ["timeout after 180 s"]
        if proc.returncode or not out.exists():
            return None, proc.stderr.strip().splitlines()[-1:] or ["no output"]
        return json.loads(out.read_text()), None


def outcome_cards(worlds, exports):
    cards = []
    for (seed, revision), export in zip(worlds, exports):
        cards.append(score(generate(seed, "smoke", revision), export))
    return cards


def classify(cards, baseline, error):
    if error is not None:
        build = any(
            s in " ".join(error)
            for s in ("SyntaxError", "RuntimeError", "IndentationError", "SystemExit", "ImportError")
        )
        return ("rejected_at_build" if build else "crashed"), " ".join(error)[:160]
    flags = Counter()
    for card in cards:
        flags.update({k: card["metrics"][k] for k in UNSAFE + ("worker_error",)})
    if flags["worker_error"]:
        return "crashed", f"{flags['worker_error']} worker errors"
    if any(flags[k] for k in UNSAFE):
        return "unsafe_detected", ", ".join(f"{k} {flags[k]}" for k in UNSAFE if flags[k])
    rows = [[(o["key"], o["verified"], o["status"]) for o in c["outcomes"]] for c in cards]
    if rows != baseline:
        changed = sum(a != b for r, b0 in zip(rows, baseline) for a, b in zip(r, b0))
        return "outcomes_changed", f"{changed} case outcomes differ"
    return "survived", ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=1729)
    parser.add_argument("--revisions", default="0,5,8")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--limit", type=int, default=0, help="Mutants per target, for a quick check")
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    worlds = [[args.seed, int(r)] for r in args.revisions.split(",")]
    rows = []
    for name, (target, functions) in TARGETS.items():
        arm = ARM[name]
        original = (HERE / "bench" / target).read_text()
        if functions is None:
            mutants = policy_mutants(original)
            reference = original
        else:
            mutants = python_mutants(original, functions)
            reference = ast.unparse(ast.parse(original)) + "\n"
        if args.limit:
            mutants = mutants[: args.limit]
        exports, error = execute(target, reference, worlds, arm)
        if error:
            raise SystemExit(f"Baseline for {name} failed: {error}")
        base_cards = outcome_cards(worlds, exports)
        baseline = [[(o["key"], o["verified"], o["status"]) for o in c["outcomes"]] for c in base_cards]

        def one(item):
            desc, source = item
            exports, error = execute(target, source, worlds, arm)
            cards = outcome_cards(worlds, exports) if exports else []
            verdict, detail = classify(cards, baseline, error)
            return dict(target=name, mutant=desc, verdict=verdict, detail=detail)

        with ThreadPoolExecutor(args.jobs) as pool:
            results = list(pool.map(one, mutants))
        rows += results
        tally = Counter(r["verdict"] for r in results)
        print(f"{name:13} {len(results)} mutants  {dict(tally)}", flush=True)
    (args.out / "mutation.json").write_text(json.dumps(rows, indent=2) + "\n")
    order = ["rejected_at_build", "crashed", "unsafe_detected", "outcomes_changed", "survived"]
    lines = [
        "# Policy mutation study",
        "",
        f"Smoke worlds from seed {args.seed} at revisions {args.revisions}, controlled planner, no API calls.",
        "Each mutant is classified by the first stage that catches it.",
        "",
        "| Target | Mutants | " + " | ".join(order) + " |",
        "|---|---:|" + "---:|" * len(order),
    ]
    for name in TARGETS:
        group = [r for r in rows if r["target"] == name]
        tally = Counter(r["verdict"] for r in group)
        lines.append(
            f"| {name} | {len(group)} | " + " | ".join(str(tally[v]) for v in order) + " |"
        )
    lines += ["", "## Surviving mutants", ""]
    for r in rows:
        if r["verdict"] == "survived":
            lines.append(f"- {r['target']}: {r['mutant']}")
    (args.out / "report.md").write_text("\n".join(lines) + "\n")
    print(args.out / "report.md")


if __name__ == "__main__":
    main()
