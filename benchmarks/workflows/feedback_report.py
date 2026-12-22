"""Offline scoring for paired submissions before and after one compiler round."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import re

import yodel

from . import (
    batch_checks,
    batch_replay,
    feedback,
    hard_checks,
    races,
    stage_checks,
    stage_replay,
)
from .arms import workflow_catalog
from .report import compare


def load_pair(directory, task, arm, trial, model, seed):
    name = f"{task}-{trial}-{arm}"
    first, review = [
        json.loads((directory / f"{name}{suffix}.json").read_text())
        for suffix in ("", "-review")
    ]
    expected = feedback.metadata(task, arm, trial, model, seed)
    expected["model"] = model
    if any(first.get(k) != v for k, v in expected.items()):
        raise ValueError(f"First submission mismatch: {name}")
    build = feedback.diagnostic(task, arm, first["text"])
    expected.update(first_source=first["text"], prompt=review["prompt"])
    # The model saw the compiler messages of the day. They have been reworded
    # since, so only the outcome has to match.
    outcome = build.split(".")[0] + "."
    asked = review["prompt"]
    if (
        any(review.get(k) != v for k, v in expected.items())
        or not asked.startswith(outcome)
        or not asked.endswith(feedback.review_prompt(""))
    ):
        raise ValueError(f"Review mismatch: {name}")
    return first, review


def metrics(sessions):
    result = compare(sessions)
    for stats in result["arms"].values():
        built = stats["sessions"] - stats["build_failures"]
        stats.update(built=built, behavioral_failures=built - stats["full_successes"])
    unbuilt = {(s["task"], s["trial"]) for s in sessions if "build_error" in s}
    paired = [s for s in sessions if (s["task"], s["trial"]) not in unbuilt]
    result["pairs_both_built"] = compare(paired)["pairs"] if paired else {}
    return result


def fence_probe(arm, source):
    """Diagnostic only. Strip a single whole-response code fence, never prose."""
    pattern = r"```(?:" + arm + r")?[ \t]*\r?\n(.*?)\r?\n```"
    match = re.fullmatch(pattern, source.strip(), re.DOTALL | re.IGNORECASE)
    return match[1] if match and "```" not in match[1] else source


def probe_result(suite, task, arm, source, result):
    clean = fence_probe(arm, source)
    if clean == source:
        return result
    return suite.score(task, arm, clean)


def evaluate(directory, staged=False, parallel=False):
    suite = batch_replay if parallel else stage_replay if staged else races
    tasks = suite.SCRIPTS if staged or parallel else races.HARD
    first_task = next(iter(tasks))
    header = json.loads((directory / f"{first_task}-1-python.json").read_text())
    model, seed = header["model"], header["seed"]
    initial, final = [], []
    probes = {"first": [], "final": []}
    for trial, task, arms in feedback.plan(seed, staged, parallel):
        for arm in arms:
            first, review = load_pair(directory, task, arm, trial, model, seed)
            source = feedback.final_source(first, review)
            before = suite.score(task, arm, first["text"])
            changed = source != first["text"]
            after = suite.score(task, arm, source) if changed else before
            meta = dict(task=task, arm=arm, trial=trial, submission=yodel.digest(first))
            initial.append(
                dict(**meta, **before, usage=first["usage"], seconds=first["seconds"])
            )
            usage = {
                k: first["usage"][k] + review["usage"][k]
                for k in ("input_tokens", "output_tokens")
            }
            final.append(
                dict(
                    **meta,
                    **after,
                    changed=changed,
                    review=yodel.digest(review),
                    usage=usage,
                    seconds=round(first["seconds"] + review["seconds"], 3),
                )
            )
            if staged or parallel:
                for key, raw, result, row in [
                    ("first", first["text"], before, initial[-1]),
                    ("final", source, after, final[-1]),
                ]:
                    row["stop"] = first["stop"] if key == "first" else review["stop"]
                    cleaned = probe_result(suite, task, arm, raw, result)
                    probes[key].append(
                        dict(
                            **meta,
                            **cleaned,
                            usage=row["usage"],
                            seconds=row["seconds"],
                            stripped=cleaned is not result,
                        )
                    )
    changes = {}
    for arm in ("python", "yodel"):
        rows = [(a, b) for a, b in zip(initial, final, strict=True) if a["arm"] == arm]
        changes[arm] = dict(
            changed=sum(b["changed"] for a, b in rows),
            builds_fixed=sum(
                "build_error" in a and "build_error" not in b for a, b in rows
            ),
            gained=sum(not a["passed"] and b["passed"] for a, b in rows),
            lost=sum(a["passed"] and not b["passed"] for a, b in rows),
        )
    summary = dict(first=metrics(initial), final=metrics(final), changes=changes)
    if staged or parallel:
        summary["fence_probe"] = {}
        for stage, rows in probes.items():
            summary["fence_probe"][stage] = dict(
                metrics=metrics(rows),
                stripped=[
                    (r["task"], r["trial"], r["arm"]) for r in rows if r["stripped"]
                ],
                failures=[
                    dict(
                        task=r["task"],
                        trial=r["trial"],
                        arm=r["arm"],
                        reason=r.get("build_error")
                        or [c["name"] for c in r["cases"] if not c["passed"]],
                    )
                    for r in rows
                    if not r["passed"]
                ],
            )
    return dict(
        model=model,
        seed=seed,
        max_tokens_per_turn=feedback.LIMIT,
        python=platform.python_version(),
        compiler=hashlib.sha256(yodel.CORE.read_bytes()).hexdigest(),
        catalogs={task: yodel.digest(workflow_catalog(task)) for task in tasks},
        schedules=suite.schedules() if staged or parallel else races.schedules(tasks),
        summary=summary,
        first=initial,
        final=final,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--concurrent", action="store_true", help="Grade concurrent batches"
    )
    group.add_argument(
        "--staged", action="store_true", help="Grade multi-stage programs"
    )
    args = parser.parse_args()
    (
        batch_checks
        if args.concurrent
        else stage_checks
        if args.staged
        else hard_checks
    ).check()
    report = evaluate(args.directory, args.staged, args.concurrent)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    for stage in ("first", "final"):
        for s in report[stage]:
            failed = [c["name"] for c in s["cases"] if not c["passed"]]
            print(
                stage,
                s["task"],
                s["trial"],
                s["arm"],
                s.get("build_error") or failed or "PASS",
            )
        print(stage, report["summary"][stage]["arms"])
    print("changes", report["summary"]["changes"])
