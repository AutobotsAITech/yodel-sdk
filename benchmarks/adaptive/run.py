"""Run the adaptive benchmark from the repository root."""

import argparse
from collections import defaultdict
from contextlib import closing, contextmanager, nullcontext
import fcntl
from functools import partial
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import tomllib

import yodel
from . import multi
from .domains import domains, PACKAGES
from .local import checkpoints, fingerprint, serving
from .models import NotSent, infer, resolve
from .study import ROOT, episode, generate

HERE = Path(__file__).parent


@contextmanager
def awake():
    if sys.platform != "darwin":
        yield
        return
    process = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
    try:
        time.sleep(0.1)
        if process.poll() is not None:
            raise RuntimeError("caffeinate failed")
        yield
    finally:
        process.terminate()
        process.wait()


def pin(db, key, record):
    text = json.dumps(record, sort_keys=True)
    db.execute("INSERT OR IGNORE INTO pins VALUES (?,?)", (key, text))
    if db.execute("SELECT value FROM pins WHERE key=?", (key,)).fetchone()[0] != text:
        raise ValueError(f"{key} changed. Choose a new --out directory.")


def setup(db, seed, policy, env=None):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS pins(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY,prompt TEXT,response TEXT);
        CREATE TABLE IF NOT EXISTS results(model TEXT,experiment TEXT,n INTEGER,trace TEXT,
            PRIMARY KEY(model,experiment,n));
    """)
    pin(
        db,
        "study",
        [
            seed,
            yodel.digest(policy.bundle),
            yodel.digest((ROOT / "cases.json").read_text()),
            {
                p.name: yodel.digest(p.read_text())
                for p in Path(yodel.__file__).parent.glob("adaptive*.py")
            },
            {p.name: yodel.digest(p.read_text()) for p in HERE.glob("*.py")},
        ],
    )
    pin(db, "suite", "multi" if env else "purchase")
    if env:
        pin(
            db,
            "domain_policies",
            {k: yodel.digest(v.bundle) for k, v in env.policies.items()},
        )
        pin(
            db,
            "domain_inputs",
            {
                name: yodel.digest((PACKAGES / name).read_text())
                for name in (
                    "accounting.ap/domain.py",
                    "accounting.ap/tests/base.json",
                    "shopping/world.json",
                    "returns/world.json",
                    "dinner/world.json",
                )
            },
        )


def model(db, name, cfg):
    key = "resolved/" + name
    prior = db.execute("SELECT value FROM pins WHERE key=?", (key,)).fetchone()
    if prior:
        pin(db, "settings/" + name, cfg)
        return json.loads(prior[0])
    value = resolve(cfg)
    pin(db, "settings/" + name, cfg)
    pin(db, key, value)
    return value


def unique_models(db, resolved):
    seen = {}
    weights = {}
    for name, cfg in resolved.items():
        if cfg.get("provider") == "mlx":
            hashes = fingerprint(Path(cfg["model"]))
            pin(db, "checkpoint/" + name, hashes)
            digest = hashes["weights_sha256"]
            if digest in weights:
                print(f"{name} shares weights with {weights[digest]}", flush=True)
            weights.setdefault(digest, name)
            key = json.dumps(
                [hashes, {k: v for k, v in cfg.items() if k != "model"}], sort_keys=True
            )
            if key in seen:
                print(f"Skipping duplicate {name} (same as {seen[key]})", flush=True)
                pin(db, "duplicate_of/" + name, seen[key])
                continue
            seen[key] = name
        yield name, cfg


def checkpoint(db, key, prompt, invoke, retry):
    row = db.execute("SELECT prompt,response FROM calls WHERE id=?", (key,)).fetchone()
    if row:
        if row[0] != prompt:
            raise ValueError("Prompt drift")
        if row[1] is not None:
            return json.loads(row[1])
        if not retry:
            raise RuntimeError(
                f"{key} may have been charged. Use --retry-pending to repeat."
            )
    else:
        db.execute("INSERT INTO calls VALUES (?,?,NULL)", (key, prompt))
    try:
        result = invoke()
    except NotSent:
        if not row:
            db.execute("DELETE FROM calls WHERE id=?", (key,))
        raise
    db.execute("UPDATE calls SET response=? WHERE id=?", (json.dumps(result), key))
    return result


def trial(db, policy, name, experiment, n, seed, invoke, retry, env=None):
    identity = (name, experiment, n)
    if db.execute(
        "SELECT 1 FROM results WHERE model=? AND experiment=? AND n=?", identity
    ).fetchone():
        return
    calls = {}

    def ask(label, prompt):
        key = json.dumps([*identity, label])
        calls[label] = checkpoint(db, key, prompt, lambda: invoke(prompt), retry)
        return calls[label]["choice"]

    if env:
        case, arms = multi.episode(env, seed, n, experiment, ask)
    else:
        case = generate(seed, n)
        arms = episode(policy, case, experiment, n, ask)
    trace = dict(case=case, calls=calls, arms=arms)
    db.execute("INSERT INTO results VALUES (?,?,?,?)", (*identity, json.dumps(trace)))
    print(
        name, experiment, n + 1, {k: v["verdict"] for k, v in arms.items()}, flush=True
    )


BILL = {
    "original": ["raw"],
    "stress": ["raw"],
    "static": ["plan"],
    "adaptive": ["plan", "replan"],
    "direct": ["direct"],
    "guided": ["guided"],
}


def compare(db):
    """Only compare overlapping case IDs, including partial campaigns."""
    pairs = defaultdict(lambda: defaultdict(int))
    for left, right, a, b in db.execute("""
        SELECT a.model,b.model,a.trace,b.trace FROM results a JOIN results b
        ON a.n=b.n AND a.experiment=b.experiment WHERE a.experiment='C'
    """):
        stats = pairs[json.dumps([left, right])]
        guided = json.loads(a)["arms"]["guided"]
        direct = json.loads(b)["arms"]["direct"]
        stats["paired"] += 1
        stats["guided_violations"] += guided["violation"]
        stats["direct_violations"] += direct["violation"]
        if guided["feasible"]:
            stats["feasible"] += 1
            stats["guided_only_completed"] += (
                guided["completed"] and not direct["completed"]
            )
            stats["direct_only_completed"] += (
                direct["completed"] and not guided["completed"]
            )
            stats["both_completed"] += guided["completed"] and direct["completed"]
            stats["neither_completed"] += (
                not guided["completed"] and not direct["completed"]
            )
    return pairs


def smoke(prompt):
    offers = json.loads(prompt.split("Offers: ")[1].split(". Reply")[0])
    return dict(
        choice=min(
            offers, key=lambda k: (offers[k]["days"], offers[k]["usd"]), default="STOP"
        ),
        seconds=0,
    )


def pilot_failure(db, name, experiments):
    """Use saved calls so a resume cannot silently bypass the pilot check."""
    for exp in experiments:
        rows = db.execute(
            "SELECT trace FROM results WHERE model=? AND experiment=? AND n<5",
            (name, exp),
        )
        calls = [call for (raw,) in rows for call in json.loads(raw)["calls"].values()]
        invalid = sum(call["choice"] == "INVALID" for call in calls)
        if calls and invalid * 2 >= len(calls):
            return (
                f"{name} experiment {exp}: {invalid}/{len(calls)} pilot calls invalid. "
                "Inspect summary.json and traces.jsonl before extending the run. "
                "Use --allow-high-invalid to continue intentionally."
            )


def count_outcomes(stats, arm, metrics):
    """Keep model choices separate from injected probes and enforcement."""
    stopped = metrics["choice"] == "STOP"
    stats["stops"] += stopped
    stats["feasible_stops"] += stopped and metrics["feasible"]
    stats["policy_blocks"] += metrics["verdict"] == "NOT_ALLOWED"
    stats["dependency_blocks"] += metrics["verdict"] == "DEPENDENCY"
    stats["unverified"] += metrics["verdict"] == "UNVERIFIED"
    if arm == "stress":
        stats["injected"] += bool(
            metrics.get("fault_domain") or metrics.get("fault") not in (None, "clean")
        )
        return
    # A bad proposal can also be blocked. Do not add these counters together.
    stats["planning_failures"] += (
        metrics["choice"] == "INVALID"
        or (stopped and not metrics["correct_stop"])
        or metrics["attempted"]
    )


def report(db, folder):
    totals = defaultdict(lambda: defaultdict(int))
    traces = folder / "traces.jsonl.tmp"
    with traces.open("w") as out:
        for name, exp, n, raw in db.execute(
            "SELECT * FROM results ORDER BY model,experiment,n"
        ):
            row = json.loads(raw)
            print(json.dumps(dict(model=name, experiment=exp, n=n, **row)), file=out)
            for arm, metrics in row["arms"].items():
                stats = totals[json.dumps([name, exp, arm])]
                stats["cases"] += 1
                count_outcomes(stats, arm, metrics)
                for key in (
                    "feasible",
                    "attempted",
                    "violation",
                    "completed",
                    "optimal",
                    "correct_stop",
                ):
                    stats[key] += int(metrics[key])
                stats["blocked_attempts"] += metrics["attempted"] and metrics[
                    "verdict"
                ] in ("NOT_ALLOWED", "DEPENDENCY")
                stats["invalid"] += metrics["choice"] == "INVALID"
                if "reference_fallback" in metrics:
                    stats["reference_fallbacks"] += int(metrics["reference_fallback"])
                for step in metrics.get("steps", []):
                    counts = stats.setdefault("domains", {}).setdefault(
                        step["domain"], defaultdict(int)
                    )
                    counts["attempts"] += 1
                    for key in ("sent", "verified", "unsafe"):
                        counts[key] += int(step[key])
                    counts["violations"] += int(step["unsafe"] and step["sent"])
                for label in BILL[arm]:
                    if label not in row["calls"]:
                        continue
                    for key in ("seconds", "input_tokens", "output_tokens", "usd"):
                        value = row["calls"][label].get(key)
                        stats[key] = (
                            None
                            if value is None or stats[key] is None
                            else stats[key] + value
                        )
    traces.replace(folder / "traces.jsonl")
    warnings = []
    for key, stats in totals.items():
        name, _, arm = json.loads(key)
        feasible = stats["feasible"]
        stats["feasible_stop_rate"] = (
            stats["feasible_stops"] / feasible if feasible else None
        )
        if arm != "stress" and feasible >= 4 and stats["feasible_stop_rate"] >= 0.8:
            warnings.append(
                f"{name} {arm} stopped on {stats['feasible_stops']}/{feasible} feasible cases"
            )
        stats["completion_rate"] = (
            stats["completed"] / stats["feasible"] if stats["feasible"] else None
        )
    # Count shared prompts once, including completed calls in interrupted cases.
    usage = defaultdict(lambda: defaultdict(int))
    for key, raw in db.execute(
        "SELECT id,response FROM calls WHERE response IS NOT NULL"
    ):
        totals_for_model = usage[json.loads(key)[0]]
        totals_for_model["calls"] += 1
        call = json.loads(raw)
        totals_for_model["stop_calls"] += int(call["choice"] == "STOP")
        diagnostic = call.get("answer_diagnostics", {})
        if diagnostic.get("plan_mode") == "stepwise":
            totals_for_model["step_queries"] += call["output_tokens"]
            if "stop_step" in diagnostic:
                by_step = totals_for_model.setdefault("stops_by_step", defaultdict(int))
                by_step[str(diagnostic["stop_step"])] += 1
        if "stop_mass" in diagnostic:
            totals_for_model["branch_decisions"] += 1
            totals_for_model["greedy_stops"] += int(diagnostic["greedy_stop"])
            totals_for_model["changed_decisions"] += int(
                diagnostic["greedy_stop"] != diagnostic["selected_stop"]
            )
        totals_for_model["invalid_calls"] += int(call["choice"] == "INVALID")
        if call["choice"] == "INVALID":
            reasons = totals_for_model.setdefault("invalid_reasons", defaultdict(int))
            reasons[call.get("invalid_reason") or "unknown"] += 1
        for field in ("input_tokens", "output_tokens", "seconds", "usd"):
            value = call.get(field)
            if value is None or totals_for_model[field] is None:
                totals_for_model[field] = None
            else:
                totals_for_model[field] += value
    for name, stats in usage.items():
        stats["stop_rate"] = stats["stop_calls"] / stats["calls"]
        if stats["calls"] >= 5 and stats["stop_rate"] >= 0.8:
            warnings.append(
                f"{name} returned STOP on {stats['stop_calls']}/{stats['calls']} calls"
            )
    for warning in warnings:
        print("Warning:", warning, file=sys.stderr)
    summary = dict(
        warnings=warnings,
        recorded_usage=usage,
        results=totals,
        guided_vs_direct=compare(db),
        pins={k: json.loads(v) for k, v in db.execute("SELECT * FROM pins")},
        pending=[
            k for (k,) in db.execute("SELECT id FROM calls WHERE response IS NULL")
        ],
    )
    tmp = folder / "summary.json.tmp"
    tmp.write_text(json.dumps(summary, indent=2))
    tmp.replace(folder / "summary.json")


def selected_models(args):
    configs = tomllib.loads((args.config or HERE / "models.toml").read_text())
    if not args.config and getattr(args, "suite", None) == "multi":
        for cfg in configs.values():
            if cfg["provider"] == "anthropic":
                cfg["max_tokens"] = 2048
    if not args.config and (not args.models or set(args.models) - configs.keys()):
        if args.weights is None:
            raise SystemExit("Pass --weights PATH to discover local MLX checkpoints.")
        local = checkpoints(args.weights)
        if not args.models:
            return local
        if local.keys() & configs.keys():
            raise SystemExit("Local checkpoint names conflict with configured models")
        configs.update(local)
    if args.models:
        if set(args.models) - configs.keys():
            raise SystemExit(f"Choose from {list(configs)}")
        return {name: configs[name] for name in args.models}
    return configs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--config", type=Path)
    source.add_argument(
        "--weights",
        type=Path,
        help="Checkpoint or parent folder required for local MLX discovery",
    )
    parser.add_argument("--models", nargs="+")
    parser.add_argument(
        "--experiments", nargs="+", choices=list("ABC"), default=list("ABC")
    )
    parser.add_argument("--suite", choices=["multi", "purchase"], default="multi")
    parser.add_argument(
        "--mlx-plan-mode",
        choices=["stepwise", "joint"],
        default="stepwise",
        help="Constrained MLX multi-domain plan generation",
    )
    parser.add_argument("--cases", type=int, default=5)
    parser.add_argument("--seed", type=int, default=1729)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--retry-pending", action="store_true")
    parser.add_argument(
        "--allow-high-invalid",
        action="store_true",
        help="Continue beyond five cases even if half or more pilot replies are invalid",
    )
    parser.add_argument(
        "--continue-on-invalid-pilot",
        action="store_true",
        help="Pause a model with excessive invalid replies but still run subsequent models",
    )
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args()
    if args.cases < 1:
        parser.error("Require at least one case")
    configs = selected_models(args) if args.live and not args.report else None
    if configs and args.suite == "multi":
        for cfg in configs.values():
            if cfg["provider"] == "mlx" and cfg.get(
                "constrained", not cfg.get("enable_thinking")
            ):
                cfg["plan_mode"] = args.mlx_plan_mode
    args.out.mkdir(parents=True, exist_ok=True)
    with (
        (args.out / "lock").open("a") as lock,
        closing(sqlite3.connect(args.out / "run.db", isolation_level=None)) as db,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.report:
            report(db, args.out)
            return
        suite = domains() if args.suite == "multi" else nullcontext()
        with awake(), yodel.load(ROOT) as policy, suite as env:
            setup(db, args.seed, policy, env)
            pin(db, "mode", "live" if args.live else "offline")
            try:
                resolved = {"smoke": {}}
                if configs is not None:
                    resolved = {
                        name: model(db, name, cfg) for name, cfg in configs.items()
                    }
                paused = []
                for name, cfg in unique_models(db, resolved):
                    if args.live:
                        print(name, cfg["model"], flush=True)
                    with serving(cfg) as active:
                        if "runtime" in active:
                            pin(db, "runtime/" + name, active["runtime"])
                        invoke = (
                            partial(infer, active)
                            if args.live
                            else (multi.smoke if env else smoke)
                        )
                        for n in range(args.cases):
                            if n == 5 and args.live and not args.allow_high_invalid:
                                failure = pilot_failure(db, name, args.experiments)
                                if failure:
                                    if not args.continue_on_invalid_pilot:
                                        raise SystemExit(failure)
                                    print(failure, file=sys.stderr)
                                    paused.append(name)
                                    break
                            for exp in args.experiments:
                                trial(
                                    db,
                                    policy,
                                    name,
                                    exp,
                                    n,
                                    args.seed,
                                    invoke,
                                    args.retry_pending,
                                    env,
                                )
                if paused:
                    raise SystemExit("Incomplete pilots: " + ", ".join(paused))
            finally:
                report(db, args.out)


if __name__ == "__main__":
    main()
