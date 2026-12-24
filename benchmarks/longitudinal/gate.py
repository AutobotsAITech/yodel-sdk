"""Seed defects into the references and check that the hidden tests catch them.

    python -m benchmarks.longitudinal.gate [--revision K] [--arm python|yodel]

Each defect is one small edit: a comparison, a condition, a number or a clause.
A defect that the hidden tests miss is then run on random cases. If its behavior
differs from the reference there, it is a real defect that the tests missed. If
not, it had no observed effect and is left out of the rate. The gate is 95%.
"""

import argparse
import ast
import copy
import importlib
import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import compare, hidden
from .host import simulate
from .refund import LAST

HERE = Path(__file__).parent
SHARDS = 8
SWAP = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}


def edits(node):
    """Yield (description, function that edits an identical node in place)."""
    if isinstance(node, ast.Compare):
        for i, op in enumerate(node.ops):
            if new := SWAP.get(type(op)):

                def swap(n, i=i, new=new):
                    n.ops[i] = new()

                yield f"{type(op).__name__} to {new.__name__}", swap
    elif isinstance(node, ast.BoolOp):

        def flip(n):
            n.op = ast.Or() if isinstance(n.op, ast.And) else ast.And()

        yield "swap and/or", flip
        for i in range(len(node.values)):

            def drop(n, i=i):
                del n.values[i]
                if len(n.values) == 1:
                    n.values.append(copy.deepcopy(n.values[0]))

            yield f"drop condition {i + 1}", drop
    elif isinstance(node, (ast.If, ast.IfExp)):

        def negate(n):
            n.test = ast.UnaryOp(ast.Not(), n.test)

        yield "negate condition", negate
    elif isinstance(node, ast.Constant) and type(node.value) in (int, bool):

        def change(n):
            n.value = not n.value if type(n.value) is bool else n.value + 1

        yield f"change {node.value}", change


def python_defects(source):
    """Yield (description, edited source) for the functions and constants."""
    nodes = list(ast.walk(ast.parse(source)))
    for i, node in enumerate(nodes):
        for text, edit in edits(node):
            tree = ast.parse(source)
            edit(list(ast.walk(tree))[i])
            yield (
                f"line {node.lineno}: {text}",
                ast.unparse(ast.fix_missing_locations(tree)),
            )


POLICY = [
    (r" <= ", " < "),
    (r" >= ", " > "),
    (r" < ", " <= "),
    (r" > ", " >= "),
    (r" == ", " != "),
    (r" != ", " == "),
    (r"\band ", "or "),
    (r"\bor ", "and "),
    (r"\bnot ", ""),
    (r"expires 30m", "expires 31m"),
    (r"\$100\b", "$101"),
    (r"(?<=lookups < )3|(?<=lookups >= )3", "4"),
    (r"(?<=policy [<=>]= )1|(?<=policy == )2|(?<=policy >= )3", "0"),
]


def policy_defects(source):
    """Yield the same kinds of edits to a `.yodel` policy."""
    lines = source.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.strip().startswith("//"):
            continue
        for pattern, new in POLICY:
            for m in re.finditer(pattern, line):
                edited = line[: m.start()] + new + line[m.end() :]
                name = (
                    f"line {i + 1}: {m.group().strip()} to {new.strip() or 'nothing'}"
                )
                yield name, "".join([*lines[:i], edited, *lines[i + 1 :]])
        if re.match(r"\s*(require|confirm) .*[^(]$", line) and line.count(
            "("
        ) == line.count(")"):
            after = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if not after.startswith(("or ", "and ")):
                yield f"line {i + 1}: drop rule", "".join(lines[:i] + lines[i + 1 :])


def python_program(source, name):
    scope = {"__name__": name, "__package__": name.rpartition(".")[0]}
    module = importlib.import_module(name)
    scope["__file__"] = module.__file__
    exec(compile(source, module.__file__, "exec"), scope)
    return scope


def programs(arm, k):
    """Yield (description, function that builds `decide`) for each defect."""
    folder = HERE / f"{arm}_arm"
    name = f"{__package__}.{arm}_arm.v{k}"
    source = (folder / f"v{k}.py").read_text()
    for text, edited in python_defects(source):

        def build(edited=edited):
            scope = python_program(edited, name)
            return scope["load"]() if arm == "yodel" else scope["decide"]

        yield f"v{k}.py {text}", build
    if arm == "yodel":
        module = importlib.import_module(name)
        for text, edited in policy_defects((folder / f"v{k}.yodel").read_text()):
            yield f"v{k}.yodel {text}", lambda edited=edited: module.load(edited)


def differs(decide, cases):
    for script, want in cases:
        got = simulate(script, decide)
        if got != want and not compare.contradictory(got):
            return True
    return False


def run(arm, k, shard, count, seed):
    """Return (rejected at build, caught, missed descriptions, no effect).

    A shard takes every SHARDS-th defect, so shards finish at similar times.
    """
    reference = importlib.import_module(f"{__package__}.python_arm.v{k}").decide
    cases = [(s, simulate(s, reference)) for s in compare.generate(k, count, seed)]
    cases = [(s, r) for s, r in cases if not compare.contradictory(r)]
    rejected = caught = quiet = 0
    missed = []
    tests = [c for c in hidden.CASES if k in c.revisions()]
    for i, (text, build) in enumerate(programs(arm, k)):
        if i % SHARDS != shard:
            continue
        try:
            decide = build()
        except Exception:  # Any failure to load counts as rejected.
            rejected += 1
            continue
        catcher = next((c for c in tests if hidden.fails(c, decide, k)), None)
        if catcher:
            caught += 1
            # Nearby defects often fail the same case, so try it first next time.
            tests.remove(catcher)
            tests.insert(0, catcher)
        elif differs(decide, cases):
            missed.append(text)
        else:
            quiet += 1
    return rejected, caught, missed, quiet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", type=int)
    parser.add_argument("--arm", choices=["python", "yodel"])
    parser.add_argument("--cases", type=int, default=300)
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args()
    ks = range(LAST, -1, -1) if args.revision is None else [args.revision]
    arms = [args.arm] if args.arm else ["yodel", "python"]
    jobs = [
        (arm, k, shard, args.cases, args.seed)
        for arm in arms
        for k in ks
        for shard in range(SHARDS)
    ]
    total = {arm: [0, 0] for arm in arms}
    # Leave some cores for other work.
    with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) * 2 // 3)) as pool:
        results = list(pool.map(run, *zip(*jobs)))
    for arm in arms:
        for k in ks:
            parts = [r for j, r in zip(jobs, results) if j[:2] == (arm, k)]
            rejected, caught, quiet = (sum(p[i] for p in parts) for i in (0, 1, 3))
            missed = [text for p in parts for text in p[2]]
            total[arm][0] += caught
            total[arm][1] += caught + len(missed)
            print(
                f"{arm} V{k}: caught {caught} of {caught + len(missed)}."
                f" Rejected at build {rejected}, no observed effect {quiet}."
            )
            for text in missed:
                print(f"  missed {text}")
    ok = True
    for arm, (caught, real) in total.items():
        ok &= caught >= 0.95 * real
        print(f"{arm}: {caught} of {real} ({caught / real:.1%})")
    raise SystemExit(not ok)


if __name__ == "__main__":
    main()
