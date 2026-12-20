"""One public compiler response and one review turn. No hidden grader imports."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import random
import re
import time

from . import concurrent, hard, stages
from .arms import Native, compile_python, workflow_catalog
from .sample import MODEL, LIMIT, sonnet


def plan(seed, staged=False, parallel=False):
    suite = concurrent if parallel else stages if staged else hard
    rng = random.Random(seed)
    for trial in range(1, 4):
        for task in suite.BRIEFS:
            yield trial, task, rng.sample(["python", "yodel"], 2)


def diagnostic(task, arm, source):
    try:
        if arm == "python":
            if task in concurrent.BRIEFS:
                compile_python(
                    source, tuples=True, signature="state, proposal, receipt"
                )
            elif task in stages.WRITES:
                compile_python(source, tuples=True, signature="state, receipt")
            else:
                compile_python(source, tuples=True)
        else:
            Native(source, workflow_catalog(task))
    except (SyntaxError, ValueError, RecursionError) as error:
        message = str(error)
        where = re.search(r"module.yodel:(\d+)\.\.", message)
        if where:
            pos = int(where[1])
            lines = source.splitlines()
            index = source.encode()[:pos].count(b"\n")
            if index < len(lines):
                message += f"\nLine {index + 1}: {lines[index]}"
        return "Build failed. " + message
    return "Build succeeded."


def review_prompt(build):
    return (
        build
        + """
This is your only review round. No behavioral tests were run. Check the
original requirements and the build result. Return the complete corrected
source without markdown, or exactly KEEP to retain the first submission."""
    )


def final_source(first, review):
    return first["text"] if review["text"].strip() == "KEEP" else review["text"]


def metadata(task, arm, trial, model, seed):
    suite = (
        concurrent
        if task in concurrent.BRIEFS
        else stages
        if task in stages.WRITES
        else hard
    )
    return dict(
        task=task,
        arm=arm,
        trial=trial,
        requested_model=model,
        seed=seed,
        max_tokens=LIMIT,
        prompt=suite.prompt(task, arm),
    )


def turn(path, meta, messages, generate):
    if path.exists():
        saved = json.loads(path.read_text())
        if any(saved.get(k) != v for k, v in meta.items()):
            raise ValueError(f"Changed session in {path}")
        return saved
    start = time.monotonic()
    result = generate(meta["requested_model"], messages)
    elapsed = round(time.monotonic() - start, 3)
    record = dict(**meta, **result, seconds=elapsed)
    with path.open("x") as out:
        json.dump(record, out, indent=2)
        out.write("\n")
    print(path.name, result["stop"], elapsed, flush=True)
    return record


def collect_pair(directory, generate, model, seed, pair):
    trial, task, arms = pair
    for arm in arms:
        name = f"{task}-{trial}-{arm}"
        meta = metadata(task, arm, trial, model, seed)
        messages = [dict(role="user", content=meta["prompt"])]
        first = turn(directory / f"{name}.json", meta, messages, generate)
        feedback = review_prompt(diagnostic(task, arm, first["text"]))
        messages = [
            *messages,
            dict(role="assistant", content=first["text"] or "(empty submission)"),
            dict(role="user", content=feedback),
        ]
        meta["prompt"] = feedback
        meta["first_source"] = first["text"]
        turn(directory / f"{name}-review.json", meta, messages, generate)


def collect(
    directory, generate=sonnet, model=MODEL, seed=1729, staged=False, parallel=False
):
    directory.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = [
            pool.submit(collect_pair, directory, generate, model, seed, pair)
            for pair in plan(seed, staged, parallel)
        ]
        for result in results:
            result.result()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--seed", type=int, default=1729)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--concurrent", action="store_true", help="Collect concurrent batches"
    )
    group.add_argument(
        "--staged", action="store_true", help="Collect the multi-stage cohort"
    )
    args = parser.parse_args()
    collect(args.directory, sonnet, args.model, args.seed, args.staged, args.concurrent)
