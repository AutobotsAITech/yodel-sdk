"""Collect isolated, one-shot submissions. This process never runs model output."""

import argparse
import json
import os
from pathlib import Path
import random
import ssl
import time
import urllib.error
import urllib.request

from . import advanced, tasks

MODEL = "claude-sonnet-5-5"
LIMIT = 4096


def sonnet(model, brief):
    body = dict(
        model=model,
        max_tokens=LIMIT,
        messages=brief
        if isinstance(brief, list)
        else [dict(role="user", content=brief)],
    )
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(body).encode(),
        headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(
            req, timeout=180, context=ssl.create_default_context()
        ) as res:
            data = json.load(res)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"Anthropic HTTP {exc.code}: {exc.read()[:500]}") from exc
    if data.get("type") != "message" or data["model"] != model:
        raise ValueError(f"Unexpected response from {data.get('model')}")
    return dict(
        model=data["model"],
        usage=data["usage"],
        stop=data["stop_reason"],
        text="".join(b["text"] for b in data["content"] if b["type"] == "text"),
    )


def plan(seed, expanded, bind_example=False, *, legacy=False):
    rng = random.Random(seed)
    for suite, rounds in [(tasks, 1), (advanced, 3 if expanded else 0)]:
        for trial in range(1, rounds + 1):
            for task in suite.BRIEFS:
                for arm in rng.sample(["python", "yodel"], 2):
                    if bind_example and (suite is tasks or arm != "yodel"):
                        continue
                    brief = suite.prompt(task, arm)
                    if legacy and suite is advanced:
                        brief = suite.prompt(task, arm, legacy=True)
                    label = task if suite is tasks else f"{task}-{trial}"
                    yield (
                        f"{label}-{arm}.json",
                        task,
                        arm,
                        trial,
                        brief,
                    )


def collect(directory, generate, model, seed, expanded=False, bind_example=False):
    directory.mkdir(parents=True, exist_ok=True)
    expanded = expanded or bind_example
    for name, task, arm, trial, brief in plan(seed, expanded, bind_example):
        path = directory / name
        meta = dict(
            task=task,
            arm=arm,
            prompt=brief,
            requested_model=model,
            seed=seed,
            max_tokens=LIMIT,
        )
        if expanded:
            meta["trial"] = trial
        if path.exists():
            saved = json.loads(path.read_text())
            if any(saved[k] != v for k, v in meta.items()):
                raise ValueError(
                    f"Changed experiment; choose a fresh directory: {path}"
                )
            continue
        start = time.monotonic()
        result = generate(model, brief)
        elapsed = round(time.monotonic() - start, 3)
        with path.open("x") as file:
            json.dump(dict(**meta, **result, seconds=elapsed), file, indent=2)
            file.write("\n")
        print(name, result["model"], result["stop"], elapsed, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--seed", type=int, default=1729)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--expanded", action="store_true")
    group.add_argument("--bind-example", action="store_true")
    args = parser.parse_args()
    collect(
        args.directory, sonnet, args.model, args.seed, args.expanded, args.bind_example
    )
