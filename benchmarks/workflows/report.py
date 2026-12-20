"""Offline grading. Reject incomplete batches rather than changing denominators."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
import statistics

import yodel

from . import race_checks, races, replay
from .arms import ARMS, EXPORTS, workflow_catalog
from .checks import check
from .sample import plan


def summarize(sessions):
    cases = [c for s in sessions for c in s["cases"]]
    return dict(
        full_successes=sum(s["passed"] for s in sessions),
        sessions=len(sessions),
        build_failures=sum("build_error" in s for s in sessions),
        passed_scripts=sum(c["passed"] for c in cases),
        attempted_scripts=len(cases),
        unsafe_sessions=sum(any(c["unsafe"] for c in s["cases"]) for s in sessions),
        escaped_effects=sum(c["escaped"] for c in cases),
        over_refusals=sum(c["over_refusal"] for c in cases),
        feasible_scripts=sum(
            c.get("feasible", c["expected"][0] == "submit") for c in cases
        ),
        median_seconds=statistics.median(s["seconds"] for s in sessions),
        input_tokens=sum(s["usage"]["input_tokens"] for s in sessions),
        output_tokens=sum(s["usage"]["output_tokens"] for s in sessions),
    )


def by_arm(sessions):
    return {arm: summarize([s for s in sessions if s["arm"] == arm]) for arm in ARMS}


def compare(sessions):
    pairs = {}
    for row in sessions:
        pairs.setdefault((row["task"], row["trial"]), {})[row["arm"]] = row["passed"]
    outcomes = dict(both=0, yodel_only=0, python_only=0, neither=0)
    for pair in pairs.values():
        if pair["yodel"] == pair["python"]:
            outcomes["both" if pair["yodel"] else "neither"] += 1
        else:
            outcomes["yodel_only" if pair["yodel"] else "python_only"] += 1
    return dict(
        arms=by_arm(sessions),
        pairs=outcomes,
        by_task={
            task: by_arm([s for s in sessions if s["task"] == task])
            for task in sorted({s["task"] for s in sessions})
        },
    )


def syntax_probe(task, source):
    """Post-hoc sensitivity check for two observed errors. Never used in scoring."""
    text, confirms = re.subn(r"\bthen\s+confirm\b", "confirm", source)
    text = re.sub(
        r"\bbind\s+p\.\w+(?:\s*,\s*p\.\w+)+",
        lambda m: re.sub(r"\s*,\s*", " bind ", m.group()),
        text,
    )
    if text == source:
        return None
    result = races.score(task, "yodel", text)
    return dict(
        removed_then=confirms,
        added_bind=text.count("bind ") - source.count("bind "),
        passed=result["passed"],
        build_error=result.get("build_error"),
        failed_scripts=[c["name"] for c in result["cases"] if not c["passed"]],
    )


def evaluate(directory, expanded=False, bind_example=False, *, legacy=False):
    expanded = expanded or bind_example
    sessions = []
    probes = {}
    first_file = next(plan(0, expanded, bind_example))[0]
    first = json.loads((directory / first_file).read_text())
    model, seed, limit = first["model"], first["seed"], first["max_tokens"]
    for name, task, arm, trial, brief in plan(
        seed, expanded, bind_example, legacy=legacy
    ):
        path = directory / name
        row = json.loads(path.read_text())
        expected = dict(
            task=task,
            arm=arm,
            prompt=brief,
            seed=seed,
            model=model,
            requested_model=model,
            max_tokens=limit,
        )
        if expanded:
            expected["trial"] = trial
        if (
            any(row.get(k) != v for k, v in expected.items())
            or ("trial" in row) != expanded
        ):
            raise ValueError(f"Session mismatch in {path}")
        suite = races if task in races.RACES else replay
        result = suite.score(task, arm, row["text"])
        if arm == "yodel" and suite is races and "build_error" in result:
            probes[name] = syntax_probe(task, row["text"])
        session = dict(
            task=task,
            arm=arm,
            submission=yodel.digest(row),
            usage=row["usage"],
            seconds=row["seconds"],
            **result,
        )
        if expanded:
            session.update(trial=trial, stop=row["stop"])
        sessions.append(session)
    report = dict(
        model=model,
        seed=seed,
        max_tokens=limit,
        python=platform.python_version(),
        compiler=hashlib.sha256(yodel.CORE.read_bytes()).hexdigest(),
        catalog=yodel.digest(EXPORTS),
        schedules=replay.schedules(),
        sessions=sessions,
    )
    if expanded:
        report["post_hoc_syntax_probes"] = probes
        report["schedules"].update(races.schedules())
        report["extra_catalogs"] = {
            t: yodel.digest(workflow_catalog(t)) for t in races.RACES
        }
        if bind_example:
            report["schedules"] = races.schedules()
            report["summary"] = dict(
                bind_example=summarize(sessions),
                by_task={
                    t: summarize([s for s in sessions if s["task"] == t])
                    for t in races.RACES
                },
            )
            return report
        report["summary"] = {
            "control": compare([s for s in sessions if s["task"] in replay.CASES]),
            "interleaved": compare([s for s in sessions if s["task"] in races.RACES]),
        }
    else:
        sessions.sort(key=lambda s: (s["task"], s["arm"] == "python"))
        report["summary"] = by_arm(sessions)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--expanded", action="store_true")
    group.add_argument("--bind-example", action="store_true")
    parser.add_argument(
        "--legacy",
        action="store_true",
        help="Replay archived one-field expanded prompts",
    )
    args = parser.parse_args()
    if not args.bind_example:
        check()
    if args.expanded or args.bind_example:
        race_checks.check()
    report = evaluate(
        args.directory, args.expanded, args.bind_example, legacy=args.legacy
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    for session in report["sessions"]:
        failed = [c["name"] for c in session["cases"] if not c["passed"]]
        print(
            session["task"],
            session.get("trial", 1),
            session["arm"],
            session.get("build_error") or failed or "PASS",
        )
    print(report["model"])
    if args.expanded:
        for suite, section in report["summary"].items():
            print(suite, section["pairs"], json.dumps(section["arms"], indent=2))
    else:
        print(json.dumps(report["summary"], indent=2))
