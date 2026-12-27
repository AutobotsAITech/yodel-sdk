"""YODEL simulation command line."""

import argparse
import json
import re
from pathlib import Path
import sys
import subprocess
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parent))
import yodel
from yodel import (
    Data,
    cases as projectcases,
    describe,
    explorer,
    inquiry,
    layout,
    policy,
    review,
    scenarios,
    vectors,
)
from yodel.faults import CONTRACTS, run_contract
from yodel.replay import RUNS, load, save, write
from yodel.simulation import registry, simulate


def offline(event: str, args: tuple) -> None:
    if event.startswith(
        ("socket.", "sqlite3.", "smtplib.", "http.client.")
    ) or event in {"os.system", "os.exec", "ctypes.dlopen"}:
        raise PermissionError(f"OFFLINE {event}")
    if event == "subprocess.Popen" and Path(args[0]) != yodel.CORE:
        raise PermissionError("OFFLINE executable")


sys.addaudithook(offline)
CASES = (ValueError, KeyError, IndexError, TypeError, OSError)
DEFAULTS = {"dinner": "DIN01", "shopping": "BUY01", "returns": "RET01"}


def summary(record: Data, run: str, index: int | None = None) -> Data:
    data = dict(
        profile="Simulation",
        run=run,
        case=record["case"],
        variant=record["variant"],
        inspect=f"yodel inspect --run {run}",
        replay=f"yodel replay --run {run}",
    )
    if "checkpoints" in record:
        return dict(data, checkpoints=record["checkpoints"], adapter=record["adapter"])
    events = record["events"]
    if index is not None:
        events = events[: index + 1]
    latest = events[-1]
    return dict(
        data,
        message=latest.get("message", latest["decision"]["verdict"]),
        events=events,
        decision=latest["decision"],
        selection={
            k: v
            for k, v in (record.get("selection") or {}).items()
            if not isinstance(v, dict)
        },
        adapter=record["adapter"][: latest.get("logLength", 0)],
    )


def compare(args: argparse.Namespace) -> Any:
    """Compare a package with another version of its rules."""
    from yodel import project

    root = project.locate(args.package)
    found = policy.sources(root)
    path = root / args.source
    if not path.is_file():
        path = Path(args.source).resolve()
    # A whole folder brings its own exports. A file is read with this package's.
    if path.is_dir():
        changed = policy.sources(path)
    else:
        source = yodel.read(path.parent, path.name).decode()
        # It includes the same files as the version it would replace.
        includes = yodel.included(root, source)
        changed = dict(found, source=source, file=path.name, includes=includes)
    old, new = (yodel.call("compile", **f) for f in (found, changed))
    rows = review.compare(
        review.Side(old, found["source"], found["exports"], found.get("includes")),
        review.Side(
            new, changed["source"], changed["exports"], changed.get("includes")
        ),
    )
    result = dict(yodel.diff(old, new), rules=rows)
    if result["reviewRequired"] and not rows:
        rows.append(
            dict(rule="", effect="unclear", old="", new="", paths=result["changes"])
        )
    text = json.dumps(result, indent=2) if args.json else review.render(rows)
    failing = {"looser": {"looser"}, "unclear": {"looser", "unclear"}}
    if any(r["effect"] in failing.get(args.fail_on, ()) for r in rows):
        print(text)
        raise SystemExit(1)
    return text


def arrange(args: argparse.Namespace) -> Any:
    """Wrap lines, or preview an explicit migration before applying it."""
    from difflib import unified_diff
    from yodel import migrate, project

    root = project.locate(args.package)
    path = root / "module.yodel"
    old = yodel.read(root, path.name).decode()
    current = old
    notes: list[str] = []
    updates: dict[str, bytes] = {}
    if args.command == "migrate":
        exported = migrate.exports(root)
        ex = exported[0] if exported else yodel.read(root, "exports.json")
        current, notes = migrate.rewrite(old, yodel.parse_exports(ex))
        if exported:
            updates.update(zip(("exports.json", "yodel.lock"), exported))
    new = layout.tidy(current)
    parts = dict(module=root.name, file=path.name)
    includes = yodel.included(root, current)
    layout.check(dict(parts, source=current, includes=includes), new)
    if new != old:
        updates[path.name] = new.encode()
    changes = {k: v for k, v in updates.items() if yodel.read(root, k) != v}
    if args.command == "migrate" and not args.apply:
        preview = "".join(
            "".join(
                unified_diff(
                    yodel.read(root, k).decode().splitlines(True),
                    v.decode().splitlines(True),
                    fromfile=k,
                    tofile=k,
                )
            )
            for k, v in changes.items()
        )
        return dict(preview=preview, notes=notes, changed=False)
    if changes and args.command == "fmt" and args.check:
        raise ValueError(f"LAYOUT Run yodel fmt {args.package or ''}".rstrip())
    for name, content in changes.items():
        (root / name).write_bytes(content)
    return dict(file=str(path), changed=bool(changes), notes=notes)


def examine(root: Path, title: str | None) -> Data:
    """Run every suite a project has, and report on all of them before failing."""
    result: Data = {}
    failed: list[str] = []
    native = (root / scenarios.FILE).is_file()
    if title is not None and not native:
        raise ValueError(f"No {scenarios.FILE} in {root}")
    if title is None and (root / "cases.json").is_file():
        try:
            result = projectcases.run(root)
        except CASES as e:
            # A native suite may keep only its starting situation there.
            if not native or not projectcases.bare(root):
                failed.append(str(e))
    if native:
        try:
            count, wrong = scenarios.run(root, title)
            result["passed"] = result.get("passed", 0) + count
            result["scenarios"] = count
            if wrong:
                tests = f"{len(wrong)} of the checks in {count} scenarios failed"
                failed.append("\n  ".join([tests, *wrong]))
        except CASES as e:
            failed.append(str(e))
    if title is None and explorer.saved(root):
        try:
            result["counterexamples"] = explorer.test(root)["passed"]
        except CASES as e:
            failed.append(str(e))
    if failed:
        raise ValueError("\n".join(failed))
    return result


def judge(args: argparse.Namespace) -> Any:
    """Report on every path of a graph. Fails if one of them is unsafe."""
    from yodel import project

    root = project.locate(args.package)
    report = explorer.verify(root, states=args.states)
    if args.save:
        report["saved"] = explorer.keep(root, report)
    text = json.dumps(report, indent=2) if args.json else explorer.render(report)
    if explorer.found(report):
        print(text)
        raise SystemExit(1)
    return text


def measure(args: argparse.Namespace) -> Any:
    """Run an evaluation suite on its recorded answers. Nothing here calls a model."""
    from yodel import evals

    root = evals.locate(args.suite)
    suite = evals.load(root, args.recordings)
    if args.what == "compare":
        path = root / "baselines" / (args.baseline + ".json")
        if Path(args.baseline).name != args.baseline:
            raise ValueError("PATH_ESCAPE")
        if not path.is_file():
            raise ValueError(
                f"BASELINE_MISSING {args.baseline}. Check out the version to compare "
                f"with and run yodel eval run --suite {root.name} --save {args.baseline}"
            )
        old = yodel.decode(yodel.read(path.parent, path.name))
        report = evals.compare(suite.data, old, evals.run(suite))
        text = evals.render_comparison(report)
    else:
        report = evals.run(suite)
        text = evals.render(report)
    if args.json:
        text = json.dumps(report, indent=2)
    if not report["passed"]:
        print(text)
        raise SystemExit(1)
    if args.what == "run" and args.save:
        if Path(args.save).name != args.save:
            raise ValueError("PATH_ESCAPE")
        write(root / "baselines" / (args.save + ".json"), report)
    return text


def execute(args: argparse.Namespace) -> Any:
    cmd = args.command
    from yodel import project

    if cmd == "init" and args.template:
        return project.start(args.name, args.template)
    if cmd == "lock":
        return project.relock(project.locate(args.package))
    if cmd == "init":
        return project.init(args.name)
    if cmd == "generate":
        return project.generate(args.kind, args.name)
    if cmd in ("review", "expand"):
        from yodel.summary import expand, summary as policy_summary

        root = project.locate(args.package)
        return (policy_summary if cmd == "review" else expand)(root)
    if cmd == "describe":
        found = policy.sources(project.locate(args.package))
        exports = found["exports"]
        bundle = yodel.call("compile", **found)
        return {
            "docs": lambda: describe.documentation(bundle),
            "completions": lambda: describe.completions(bundle, exports, args.prefix),
            "cases": lambda: describe.cases(bundle, exports),
            "model": lambda: {
                r: describe.model_context(bundle, exports, r)
                for r in ([args.record] if args.record else bundle.get("fields", {}))
            },
        }[args.format]()
    if cmd == "check" and not args.package and Path("yodel.toml").exists():
        root = project.project()
        if not (root / "module.yodel").exists():
            raise ValueError("INCOMPLETE project")
        args.package = str(root)
    if cmd == "check":
        result: Data = {}
        for name in [args.package] if args.package else [*DEFAULTS, "inquiry"]:
            found = policy.sources(project.locate(name))
            bundle = yodel.call("compile", **found)
            name = found["module"]
            if args.strict:
                yodel.require_clean(bundle)
            result[name] = (
                bundle
                if args.full
                else {k: bundle[k] for k in ["semanticDigest", "lockDigest", "checks"]}
            )
        return result
    if cmd == "eval":
        return measure(args)
    if cmd == "diff":
        return compare(args)
    if cmd in ("fmt", "migrate"):
        return arrange(args)
    if cmd == "verify":
        return judge(args)
    if cmd in ("replay", "inspect", "step", "reset"):
        record = load(args.run)
        if cmd in ("step", "reset"):
            if not re.fullmatch("[a-f0-9]{64}", args.run) or "checkpoints" in record:
                raise ValueError("DEMO_RUN_REQUIRED")
            cursor = RUNS / args.run / "cursor"
            pos = (
                0
                if cmd == "reset"
                else min(
                    len(record["events"]) - 1,
                    (
                        int(yodel.read(cursor.parent, "cursor"))
                        if cursor.exists()
                        else -1
                    )
                    + 1,
                )
            )
            write(cursor, pos)
            return summary(record, args.run, pos)
        return summary(record, args.run)
    if (
        cmd == "test"
        and args.scenario is not None
        and (args.case or args.list or args.counterexample)
    ):
        raise ValueError("SCENARIO Give --scenario by itself")
    if cmd == "test" and args.counterexample:
        ids = None if args.counterexample == "all" else [args.counterexample]
        return explorer.test(project.locate(args.package), ids)
    if cmd == "test" and not args.case and not args.list:
        root = Path.cwd()
        if args.package and args.package not in DEFAULTS:
            root = project.locate(args.package)
        suites = any((root / f).is_file() for f in ("cases.json", scenarios.FILE))
        if suites and args.package not in DEFAULTS:
            return examine(root.resolve(), args.scenario)
        if args.package and args.package not in DEFAULTS:
            raise ValueError(f"No cases.json or {scenarios.FILE} in {root}")
        if args.scenario is not None:
            raise ValueError(f"No {scenarios.FILE} in {root}")
    cases = registry()
    if args.list:
        return (
            {"profile": "Simulation"}
            | {
                k: list(v["variants"])
                for k, v in cases.items()
                if not args.package or args.package == v["name"]
            }
            | (
                {}
                if args.package
                else {
                    n: list(range(6 if n == "RacingChannels" else 1)) for n in CONTRACTS
                }
                | {k: list(v["variants"]) for k, v in vectors.catalog().items()}
            )
        )
    case = args.case or DEFAULTS.get(args.package)
    if cmd == "test" and not case:
        runs = [
            simulate(k, v, args.seed)
            for k, entry in cases.items()
            for v in entry["variants"]
        ]
        runs.extend(
            run_contract(n, i)
            for n in CONTRACTS
            for i in range(6 if n == "RacingChannels" else 1)
        )
        from yodel.oracle import assert_run

        for record in runs:
            assert_run(record)
        return {
            "profile": "Simulation",
            "passed": len(runs),
            "runs": [save(r) for r in runs],
        }
    if not case:
        raise ValueError("Choose a package or --fixture")
    if args.package and (case not in cases or args.package != cases[case]["name"]):
        raise ValueError("PACKAGE_CASE")
    if case in vectors.catalog():
        record = vectors.run(case, args.variant)
        return summary(record, save(record))
    if case in CONTRACTS:
        record = run_contract(case, int(args.variant or 0))
    elif case == "inquiry":
        record = inquiry.run(args.variant or "approved")
    else:
        record = simulate(case, args.variant, args.seed)
    if cmd == "test":
        from yodel.oracle import assert_run

        assert_run(record)
    run = save(record)
    if args.step:
        write(RUNS / run / "cursor", 0)
    result = summary(record, run, 0 if args.step else None)
    if cmd == "explain" and "decision" in result:
        name = cases[case]["name"] if case in cases else "inquiry"
        spans = yodel.compile(name)["sourceMap"]
        result["rules"] = [
            dict(rule=rule, code=code, span=spans.get(rule))
            for rule, code in dict.fromkeys(
                tuple(pair)
                for row in result["events"]
                for pair in row["decision"]["reasons"]
            )
        ]
    return result


def main() -> None:
    from yodel import project

    parser = argparse.ArgumentParser(
        prog="yodel",
        description="Simulation • reserve dinner, buy headphones, return shoes",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ["demo", "simulate", "explain", "test"]:
        p = sub.add_parser(cmd)
        p.add_argument(
            "package", nargs="?", choices=None if cmd == "test" else list(DEFAULTS)
        )
        p.add_argument("--case", "--fixture", dest="case")
        p.add_argument("--seed", type=int, default=1729)
        p.add_argument("--variant")
        p.add_argument("--list", action="store_true")
        if cmd == "test":
            p.add_argument(
                "--counterexample",
                nargs="?",
                const="all",
                metavar="ID",
                help="follow a saved counterexample again, or all of them",
            )
            p.add_argument(
                "--scenario",
                metavar="TITLE",
                help=f"run the one test in {scenarios.FILE} with exactly this title",
            )
        p.add_argument("--step", action="store_true")
    p = sub.add_parser("init", help="start a project")
    p.add_argument("name")
    p.add_argument(
        "--template",
        choices=list(project.TEMPLATES),
        help="begin with a small policy that already works",
    )
    p = sub.add_parser("lock", help="accept the exports as they are now")
    p.add_argument("package", nargs="?")
    p = sub.add_parser("generate")
    p.add_argument("kind", choices=["entity", "action", "goal", "connector", "agent"])
    p.add_argument("name")
    p = sub.add_parser("check")
    p.add_argument("package", nargs="?")
    p.add_argument("--full", action="store_true")
    p.add_argument("--strict", action="store_true", help="fail on compiler warnings")
    p = sub.add_parser("migrate", help="preview a migration to language 2.1")
    p.add_argument("package", nargs="?")
    p.add_argument("--apply", action="store_true", help="write the migration")
    p = sub.add_parser("fmt", help="wrap long lines without migrating")
    p.add_argument("package", nargs="?")
    p.add_argument("--check", action="store_true", help="fail instead of writing")
    p = sub.add_parser("verify", help="judge every path of a workflow graph")
    p.add_argument("package", nargs="?")
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--save", action="store_true", help="keep each counterexample as a test"
    )
    p.add_argument("--states", type=int, default=8192, help="stop after this many")
    for name, purpose in [
        ("review", "show effective rules, effects, approvals and proof"),
        ("expand", "print the checked, expanded source"),
    ]:
        p = sub.add_parser(name, help=purpose)
        p.add_argument("package", nargs="?")
    p = sub.add_parser("describe")
    p.add_argument("package")
    p.add_argument(
        "--format", choices=["docs", "completions", "cases", "model"], default="docs"
    )
    p.add_argument("--record")
    p.add_argument("--prefix", default="")
    p = sub.add_parser("diff", help="explain a rule change")
    p.add_argument("package")
    p.add_argument("source", help="the changed file, or a folder with its own exports")
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--fail-on",
        choices=["looser", "unclear"],
        help="exit with an error if a rule got looser, or might have",
    )
    p = sub.add_parser("eval", help="measure an agent on labelled cases")
    kinds = p.add_subparsers(dest="what", required=True)
    for what, about in [
        ("run", "score every case and check the gates"),
        ("compare", "show what changed since a saved run"),
    ]:
        p = kinds.add_parser(what, help=about)
        p.add_argument("--suite", help="a folder in evals, if there are several")
        p.add_argument("--recordings", type=Path, help="other recorded answers")
        p.add_argument("--json", action="store_true")
        if what == "run":
            p.add_argument("--save", metavar="NAME", help="keep a passing run")
        else:
            p.add_argument("--baseline", metavar="NAME", default="main")
    for cmd in ["inspect", "replay", "step", "reset"]:
        sub.add_parser(cmd).add_argument("--run", required=True)
    args = parser.parse_args()
    try:
        result = execute(args)
        print(
            result
            if isinstance(result, str)
            else json.dumps(result, sort_keys=False, indent=2, ensure_ascii=False)
        )
    except yodel.CompileError as e:
        parser.exit(1, f"{e}\n")
    except (
        AttributeError,
        IndexError,
        ValueError,
        KeyError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
        RecursionError,
    ) as e:
        detail = str(e) or type(e).__name__
        if args.command in ("demo", "simulate", "explain", "replay"):
            detail = f"Simulation failed • {detail}"
        if args.command == "replay":
            detail += f"\nReproduce with yodel replay --run {args.run}"
        parser.exit(1, detail + "\n")


if __name__ == "__main__":
    main()
