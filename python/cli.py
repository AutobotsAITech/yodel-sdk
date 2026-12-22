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
from yodel import Data, describe, inquiry, vectors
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


def strict(args: argparse.Namespace, bundle: Data) -> None:
    warnings = [c for c in bundle["checks"] if c["result"] == "WARNING"]
    if args.strict and warnings:
        raise ValueError(
            "\n".join(f"{c['code']} {c['rule']} {c['detail']}" for c in warnings)
        )


def execute(args: argparse.Namespace) -> Any:
    cmd = args.command
    from yodel import project

    if cmd == "init":
        return project.init(args.name)
    if cmd == "generate":
        return project.generate(args.kind, args.name)
    if cmd == "describe":
        bundle = yodel.compile(args.package)
        exports, _ = yodel.closure(yodel.directory(args.package))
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
        exports, lock = yodel.closure(root)
        bundle = yodel.call(
            "compile",
            module=project.tomllib.loads(yodel.read(root, "yodel.toml").decode())["id"],
            file="module.yodel",
            source=yodel.read(root, "module.yodel").decode(),
            exports=exports,
            lock=lock,
        )
        strict(args, bundle)
        return bundle
    if cmd == "check":
        result: Data = {}
        for name in [args.package] if args.package else [*DEFAULTS, "inquiry"]:
            bundle = yodel.compile(name)
            strict(args, bundle)
            result[name] = (
                bundle
                if args.full
                else {k: bundle[k] for k in ["semanticDigest", "lockDigest", "checks"]}
            )
        return result
    if cmd == "diff":
        return yodel.diff(
            yodel.compile(args.package),
            yodel.compile(
                args.package,
                yodel.read(yodel.directory(args.package), args.source).decode(),
            ),
        )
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
    parser = argparse.ArgumentParser(
        prog="yodel",
        description="Simulation • reserve dinner, buy headphones, return shoes",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ["demo", "simulate", "explain", "test"]:
        p = sub.add_parser(cmd)
        p.add_argument("package", nargs="?", choices=list(DEFAULTS))
        p.add_argument("--case", "--fixture", dest="case")
        p.add_argument("--seed", type=int, default=1729)
        p.add_argument("--variant")
        p.add_argument("--list", action="store_true")
        p.add_argument("--step", action="store_true")
    sub.add_parser("init").add_argument("name")
    p = sub.add_parser("generate")
    p.add_argument("kind", choices=["entity", "action", "goal", "connector", "agent"])
    p.add_argument("name")
    p = sub.add_parser("check")
    p.add_argument("package", nargs="?")
    p.add_argument("--full", action="store_true")
    p.add_argument("--strict", action="store_true", help="fail on compiler warnings")
    p = sub.add_parser("describe")
    p.add_argument("package")
    p.add_argument(
        "--format", choices=["docs", "completions", "cases", "model"], default="docs"
    )
    p.add_argument("--record")
    p.add_argument("--prefix", default="")
    p = sub.add_parser("diff")
    p.add_argument("package")
    p.add_argument("source")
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
        detail = f"Simulation failed • {e}"
        if args.command == "replay":
            detail += f"\nReproduce with yodel replay --run {args.run}"
        parser.exit(1, detail + "\n")


if __name__ == "__main__":
    main()
