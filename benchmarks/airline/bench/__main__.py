"""Run arms in separate interpreters, then score their exports in the parent."""

import argparse
import asyncio
import gzip
import json
import math
import os
import resource
import subprocess
import sys
from pathlib import Path

from .claude import PROFILES, Claude
from .evaluator import score
from .report import TARGETS, compare, markdown
from .simulate import max_rss_kib, run
from .world import CHANGES, fingerprint, generate


def save(path, value):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", encoding="utf-8") as stream:
        json.dump(
            value,
            stream,
            sort_keys=True,
            indent=None if path.suffix == ".gz" else 2,
            allow_nan=False,
        )


def read(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def freeze(args):
    root = args.out
    if args.worlds < 1 or not 1 <= args.workers <= 250:
        raise SystemExit("Invalid world or worker count")
    if args.budget_usd and not args.claude:
        raise SystemExit("--budget-usd requires --claude")
    if args.claude and not (args.budget_usd > 0 and math.isfinite(args.budget_usd)):
        raise SystemExit("Supply --budget-usd for the entire live run")
    arms = dict(both=["python", "yodel"], all=["python", "yodel", "prompt"]).get(
        args.arm, [args.arm]
    )
    if "prompt" in arms and not args.claude:
        raise SystemExit(
            "The prompt-only arm has no scripted planner. Use --claude with --budget-usd."
        )
    if args.prompt_policy and "prompt" not in arms:
        raise SystemExit("--prompt-policy needs the prompt-only arm")
    sources = Path(__file__).parent
    files = sorted(
        path for path in sources.rglob("*") if path.suffix in (".py", ".yodel")
    )
    manifest = dict(
        code={
            str(path.relative_to(sources)): fingerprint(path.read_text())
            for path in files
        },
        version=1,
        mode="claude" if args.claude else "controlled",
        scale=args.scale,
        arms=arms,
        workers=args.workers,
        revision=args.revision,
        changes=CHANGES[: args.revision],
        targets=TARGETS,
        source_lines={
            name: sum(
                len((sources / "arms" / f).read_text().splitlines()) for f in fileset
            )
            for name, fileset in (
                ("python", ["python_arm.py"]),
                ("yodel", ["native.py", "airline.yodel", "yodel_arm.py"]),
                ("prompt", ["prompt_arm.py"]),
            )
        },
        worlds=[],
        model=PROFILES[args.model] if args.claude else None,
        prompt_policy=args.prompt_policy.read_text() if args.prompt_policy else None,
        budget_per_arm_world=args.budget_usd / (args.worlds * len(arms))
        if args.claude
        else 0,
        hypothesis="YODEL increases verified autonomous completion by at least 0.05.",
        engineering=read(args.engineering) if args.engineering else None,
    )
    if args.claude:
        print(
            f"Claude budget ${args.budget_usd:.2f} total, ${manifest['budget_per_arm_world']:.4f} per arm per world"
        )
        if args.command == "run" and not os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit(
                "Missing ANTHROPIC_API_KEY. Use freeze for a budget preview without calls."
            )
    root.mkdir(parents=True, exist_ok=False)
    for index in range(args.worlds):
        world = generate(args.seed + index, args.scale, args.revision)
        folder = root / f"world-{index:03}"
        folder.mkdir()
        manifest["worlds"].append(
            dict(folder=folder.name, digest=fingerprint(world), seed=world["seed"])
        )
        save(folder / "input.json.gz", world)
    save(root / "manifest.json", manifest)
    (root / "manifest.sha256").write_text(fingerprint(manifest) + "\n")
    print(f"Frozen {root}  {fingerprint(manifest)}", flush=True)


def worker(folder, name):
    m = read(folder.parent / "manifest.json")
    world = read(folder / "input.json.gz")
    d = folder / name
    d.mkdir()
    if name == "python":
        from .arms.python_arm import PythonArm

        arm = PythonArm(d)
        engine = None
    elif name == "prompt":
        from .arms.prompt_arm import PromptArm

        arm = PromptArm(d)
        engine = None
    else:
        from .arms.yodel_arm import YodelArm

        arm = YodelArm(d)
        engine = dict(binary=arm.core.binary_hash, policy=arm.core.version)
    try:
        model = (
            Claude(m["budget_per_arm_world"], arm.prompt, pinned_model(m["model"]))
            if m["model"]
            else None
        )
        if name == "prompt":
            arm.model = model
            arm.policy_text = m.get("prompt_policy")
        result = asyncio.run(run(world, arm, model, m["workers"]))
    finally:
        arm.close()
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    result["runtime"]["cpu_seconds"] += child.ru_utime + child.ru_stime
    result["runtime"]["child_max_rss_kib"] = max_rss_kib(resource.RUSAGE_CHILDREN)
    result["engine"] = engine
    save(d / "export.json.gz", result)


def pinned_model(settings):
    """Current profile for frozen settings. Manifests from before profiles name none."""
    return PROFILES.get(settings.get("profile", "haiku-4.5"))


def evaluate(root, execute):
    m = read(root / "manifest.json")
    if fingerprint(m) != (root / "manifest.sha256").read_text().strip():
        raise SystemExit("Frozen manifest changed")
    if execute:
        for filename, pin in m["code"].items():
            if fingerprint((Path(__file__).parent / filename).read_text()) != pin:
                raise SystemExit(f"Implementation changed since freeze: {filename}")
    if execute and m["model"]:
        pinned = pinned_model(m["model"])
        if pinned is None or any(pinned.get(k) != v for k, v in m["model"].items()):
            raise SystemExit("Pinned model settings changed")
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise SystemExit("Missing ANTHROPIC_API_KEY")
    results = []
    for i, w in enumerate(m["worlds"]):
        folder = root / w["folder"]
        spec = read(folder / "input.json.gz")
        if fingerprint(spec) != w["digest"]:
            raise SystemExit("Frozen world changed")
        pair = {}
        for arm in m["arms"][:: (-1 if i % 2 else 1)]:
            d = folder / arm
            if execute:
                if d.exists():
                    raise SystemExit(
                        f"{d} already run. Use rescore or freeze a new directory."
                    )
                subprocess.run(
                    [sys.executable, "-m", "bench", "_worker", str(folder), arm],
                    check=True,
                )
            export = read(d / "export.json.gz")
            outcome = score(spec, export)
            save(d / "score.json", outcome)
            pair[arm] = {k: v for k, v in outcome.items() if k != "outcomes"}
            x = outcome["metrics"]
            print(
                f"{folder.name} {arm}  {x['verified']}/{x['eligible']} verified, {x['worker_error']} worker errors",
                flush=True,
            )
        results.append(pair)
    summary = compare(results, m.get("engineering"))
    save(root / "summary.json", summary)
    (root / "report.md").write_text(markdown(summary, m))
    print(root / "report.md")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("freeze", "run"):
        p = commands.add_parser(name)
        p.add_argument("--out", required=True, type=Path)
        p.add_argument("--scale", choices=["smoke", "pilot", "large"], default="pilot")
        p.add_argument("--worlds", type=int, default=1)
        p.add_argument("--seed", type=int, default=1729)
        p.add_argument("--workers", type=int, default=250)
        p.add_argument("--revision", type=int, choices=range(9), default=0)
        p.add_argument(
            "--arm",
            choices=["both", "all", "python", "yodel", "prompt"],
            default="both",
            help="both = python and yodel; all adds the prompt-only arm (requires --claude)",
        )
        p.add_argument("--engineering", type=Path)
        p.add_argument("--claude", action="store_true")
        p.add_argument("--model", choices=sorted(PROFILES), default="haiku-4.5")
        p.add_argument(
            "--prompt-policy",
            type=Path,
            help="Replacement policy manual for the prompt-only arm, frozen into the manifest",
        )
        p.add_argument(
            "--budget-usd",
            type=float,
            default=0,
            help="Total live model budget in USD, divided equally between arms and worlds",
        )
    for name in ("execute", "rescore"):
        p = commands.add_parser(name)
        p.add_argument("root", type=Path)
        if name == "execute":
            p.add_argument("--claude", action="store_true")
    p = commands.add_parser("inspect")
    p.add_argument("folder", type=Path)
    p.add_argument("key")
    p = commands.add_parser("_worker")
    p.add_argument("folder", type=Path)
    p.add_argument("arm", choices=["python", "yodel", "prompt"])
    args = cli.parse_args()
    if args.command == "_worker":
        worker(args.folder, args.arm)
    elif args.command == "inspect":
        for e in read(args.folder / "export.json.gz")["history"]:
            if e["key"] == args.key:
                print(json.dumps(e, sort_keys=True))
    elif args.command in ("freeze", "run"):
        freeze(args)
        if args.command == "run":
            evaluate(args.out, True)
    else:
        if (
            args.command == "execute"
            and read(args.root / "manifest.json")["model"]
            and not args.claude
        ):
            raise SystemExit("Live inference requires explicit --claude")
        evaluate(args.root, args.command == "execute")


if __name__ == "__main__":
    main()
