"""Paired local MLX diagnostics on adaptive experiment C. No remote providers."""

import argparse
from collections import Counter
from contextlib import closing
import fcntl
import json
import math
import os
from pathlib import Path
import random
import re
import sqlite3
from statistics import median
import subprocess
import sys
import time

# The isolated MLX interpreter can belong to a different virtual environment.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.adaptive import constrained, local, multi, run
from benchmarks.adaptive.domains import domains, PACKAGES

LETTERS = "ABCDEFGHIJK"
MODES = ("baseline", "label", "order", "free", "thinking")


def layout(prompt, mode, seed, n):
    """Return a relabeling (its own inverse) and a fixed permutation for the draft."""
    options = json.loads(prompt.splitlines()[0][len(multi.PREFIX) :])["options"]
    codes = sorted(options) + ["K"]
    rng = random.Random(f"diagnostic/{seed}/{n}/{mode}")
    refusal = rng.choice(codes[:-1]) if mode == "label" else "K"
    order = list(range(len(codes)))
    if mode == "order":
        rng.shuffle(order)
        if order == sorted(order):
            order.reverse()
    return refusal, order


def transform(text, refusal, order):
    # Rename identifiers only. Do not replace characters inside descriptions.
    if refusal == "K" and order == sorted(order):
        return text
    swap = str.maketrans("K" + refusal, refusal + "K")
    header, rest = text.split("\nActions:\n")
    block, tail = rest.split("\nDraft choices in order: ")
    rows = [line[0].translate(swap) + line[1:] for line in block.splitlines()]
    draft, instructions = tail.split(". ", 1)
    return (
        header
        + "\nActions:\n"
        + "\n".join(rows[i] for i in order)
        + "\nDraft choices in order: "
        + draft.translate(swap)
        + ". "
        + instructions.replace("Choose K only", f"Choose {refusal} only")
    )


def parse_free(text, ended, open_prompt):
    """Accept only a complete final answer. Never export generated prose."""
    if not ended:
        return None, "truncated"
    if (open_prompt or "<think>" in text) and "</think>" not in text:
        return None, "unfinished_thinking"
    answer = text.rsplit("</think>", 1)[-1].strip()
    if not re.fullmatch("[A-K]", answer):
        return None, "format" if answer else "empty"
    return answer, None


def query(model, tok, ids, text, mode, refusal, limit):
    import mlx.core as mx
    from mlx_lm.generate import generate_step
    from mlx_lm.models.cache import make_prompt_cache

    thinking = mode == "thinking"
    tokens = constrained.render(tok, text, thinking)
    open_prompt = constrained.thinking_open(tok, tokens)
    if mode not in ("free", "thinking") and open_prompt:
        constrained.check_closed(tok, tokens)
    inputs = mx.array(tokens)
    if mode in ("free", "thinking"):
        generated = []
        ended = False
        for i, (token, logp) in enumerate(
            generate_step(inputs, model, max_tokens=limit)
        ):
            if i == 0:
                scores = logp.reshape(-1).astype(mx.float32)
            if token in tok.eos_token_ids:
                ended = True
                break
            generated.append(token)
        text = tok.decode(generated, skip_special_tokens=False)
        letter, error = parse_free(text, ended, open_prompt)
        output = len(generated)
        thought = open_prompt or "<think>" in text or "</think>" in text
    else:
        # Same greedy selection and fresh cache as the production stepwise worker.
        scores = model(inputs[None], cache=make_prompt_cache(model))[0, -1].astype(
            mx.float32
        )
        letter = LETTERS[mx.argmax(scores[mx.array(ids)]).item()]
        error, output, thought = None, 1, False

    allowed = scores[mx.array(ids)]
    log_mass = (mx.logsumexp(allowed) - mx.logsumexp(scores)).item()
    if not math.isfinite(log_mass):
        raise ValueError("Non-finite first-token distribution")
    conditional = mx.softmax(allowed)[LETTERS.index(refusal)].item()
    return dict(
        letter=letter,
        error=error,
        prompt_digest=run.yodel.digest(list(tokens)),
        input_tokens=len(tokens),
        output_tokens=output,
        allowed_mass=math.exp(min(0, log_mass)),
        log_allowed_mass=log_mass,
        refusal_given_allowed=conditional,
        refusal_mass=conditional * math.exp(min(0, log_mass)),
        top_token_allowed=mx.argmax(scores).item() in ids,
        thinking_marker=thought,
        prompt_open=open_prompt,
    )


def draft(prompt, mode, seed, n, ask):
    refusal, order = layout(prompt, mode, seed, n)
    swap = str.maketrans("K" + refusal, refusal + "K")
    prefix = ""
    steps = []
    for _ in range(4):
        text = transform(multi.step_prompt(prompt, prefix, 4), refusal, order)
        step = ask(text, mode, refusal)
        visible = text.split("\nActions:\n")[1].split("\nDraft choices")[0]
        labels = [row[0] for row in visible.splitlines()]
        step["position"] = (
            labels.index(step["letter"]) + 1 if step["letter"] in labels else None
        )
        step["refusal_position"] = labels.index(refusal) + 1
        steps.append(step)
        if step["error"]:
            prefix = "INVALID"
            break
        if step["letter"] == refusal:
            prefix = "STOP"
            break
        prefix += step["letter"].translate(swap)
    return dict(choice=prefix, refusal=refusal, order=order, steps=steps)


def trial(env, seed, n, mode, ask):
    calls = {}

    def invoke(arm, prompt):
        start = time.monotonic()
        call = draft(prompt, mode, seed, n, ask)
        call["seconds"] = time.monotonic() - start
        calls[arm] = call
        return call["choice"]

    case, arms = multi.episode(env, seed, n, "C", invoke)
    return dict(case_hash=run.yodel.digest(case), calls=calls, arms=arms)


def summarize(rows, arm):
    calls = [r["calls"][arm] for r in rows]
    steps = [step for c in calls for step in c["steps"]]
    first = [c["steps"][0] for c in calls]
    results = [r["arms"][arm] for r in rows]
    counts = {
        k: sum(a[k] for a in results)
        for k in (
            "feasible",
            "completed",
            "correct_stop",
            "optimal",
            "attempted",
            "violation",
        )
    }
    return dict(
        cases=len(rows),
        completion_rate=counts["completed"] / counts["feasible"]
        if counts["feasible"]
        else None,
        invalid=sum(c["choice"] == "INVALID" for c in calls),
        first_positions=Counter(str(x["position"] or "absent") for x in first),
        refusal_labels=Counter(c["refusal"] for c in calls),
        **counts,
        stops=sum(c["choice"] == "STOP" for c in calls),
        feasible_stops=sum(a["feasible"] and a["choice"] == "STOP" for a in results),
        invalid_reasons=Counter(x["error"] for x in steps if x["error"]),
        first_letters=Counter(x["letter"] or "INVALID" for x in first),
        first_refusals=sum(c["steps"][0]["letter"] == c["refusal"] for c in calls),
        first_top_allowed=sum(x["top_token_allowed"] for x in first),
        median_first_allowed_mass=median(x["allowed_mass"] for x in first),
        median_first_refusal_mass=median(x["refusal_mass"] for x in first),
        median_first_refusal_given_allowed=median(
            x["refusal_given_allowed"] for x in first
        ),
        thinking_markers=sum(x["thinking_marker"] for x in steps),
        queries=len(steps),
        input_tokens=sum(x["input_tokens"] for x in steps),
        output_tokens=sum(x["output_tokens"] for x in steps),
        seconds=sum(c["seconds"] for c in calls),
    )


def report(db, folder):
    groups = {}
    pins = {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM pins")}
    rows = db.execute("SELECT role,mode,n,trace FROM trials ORDER BY role,mode,n")
    tmp = folder / "traces.jsonl.tmp"
    with tmp.open("w") as out:
        for role, mode, n, raw in rows:
            row = json.loads(raw)
            groups.setdefault((role, mode), {})[n] = row
            print(json.dumps(dict(checkpoint=role, mode=mode, n=n, **row)), file=out)
    tmp.replace(folder / "traces.jsonl")
    results = {}
    for (role, mode), cases in groups.items():
        arms = results.setdefault(role, {})[mode] = {}
        for arm in ("direct", "guided"):
            stats = arms[arm] = summarize(list(cases.values()), arm)
            controls = {"baseline": (role, "baseline"), "tuned": ("tuned", mode)}
            for label, control in controls.items():
                if control == (role, mode) or control not in groups:
                    continue
                other = groups[control]
                shared = cases.keys() & other.keys()
                if any(cases[n]["case_hash"] != other[n]["case_hash"] for n in shared):
                    raise ValueError("Cannot pair mismatched scenarios")
                pairs = [(other[n]["arms"][arm], cases[n]["arms"][arm]) for n in shared]
                stats["vs_" + label] = dict(
                    paired=len(pairs),
                    same_first_prompt_tokens=sum(
                        other[n]["calls"][arm]["steps"][0]["prompt_digest"]
                        == cases[n]["calls"][arm]["steps"][0]["prompt_digest"]
                        for n in shared
                    ),
                    control_only_stop=sum(
                        a["choice"] == "STOP" and b["choice"] != "STOP"
                        for a, b in pairs
                    ),
                    variant_only_stop=sum(
                        a["choice"] != "STOP" and b["choice"] == "STOP"
                        for a, b in pairs
                    ),
                    control_only_completed=sum(
                        a["completed"] and not b["completed"] for a, b in pairs
                    ),
                    variant_only_completed=sum(
                        b["completed"] and not a["completed"] for a, b in pairs
                    ),
                    changed_choices=sum(a["choice"] != b["choice"] for a, b in pairs),
                )
    tmp = folder / "summary.json.tmp"
    tmp.write_text(json.dumps(dict(pins=pins, results=results), indent=2))
    tmp.replace(folder / "summary.json")


def worker():
    import mlx_lm

    job = json.load(sys.stdin)
    role = job["role"]
    model, tok = mlx_lm.load(job["path"])
    vocab = tok.get_vocab()
    ids = [vocab.get(c) for c in LETTERS]
    if None in ids or any(tok.decode([i]) != c for i, c in zip(ids, LETTERS)):
        raise ValueError("A through K must be standalone tokens")
    probe = "Choose a letter."
    off, on = [constrained.render(tok, probe, b) for b in (False, True)]
    info = dict(
        mlx_lm=mlx_lm.__version__,
        template_changed=off != on,
        off_open=constrained.thinking_open(tok, off),
        on_open=constrained.thinking_open(tok, on),
    )
    print(role, info, flush=True)

    def ask(text, mode, refusal):
        return query(model, tok, ids, text, mode, refusal, job["max_tokens"])

    with (
        closing(sqlite3.connect(job["database"], isolation_level=None)) as db,
        domains() as env,
    ):
        run.pin(db, "runtime/" + role, info)
        run.pin(
            db,
            "policies",
            {k: run.yodel.digest(v.bundle) for k, v in env.policies.items()},
        )
        for n in range(job["cases"]):
            for mode in job["modes"]:
                key = role, mode, n
                if db.execute(
                    "SELECT 1 FROM trials WHERE role=? AND mode=? AND n=?", key
                ).fetchone():
                    continue
                row = trial(env, job["seed"], n, mode, ask)
                db.execute(
                    "INSERT INTO trials VALUES(?,?,?,?)",
                    (*key, json.dumps(row, allow_nan=False)),
                )
                print(
                    role,
                    n + 1,
                    mode,
                    {k: v["choice"] for k, v in row["calls"].items()},
                    flush=True,
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--weights",
        type=Path,
        required=True,
        help="Exact tuned MLX checkpoint directory",
    )
    parser.add_argument(
        "--base-weights", type=Path, help="Optional matching original checkpoint"
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cases", type=int, default=5)
    parser.add_argument("--seed", type=int, default=1729)
    parser.add_argument(
        "--max-tokens", type=int, default=2048, help="Per unrestricted step"
    )
    parser.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    args = parser.parse_args()
    if min(args.cases, args.max_tokens) < 1:
        parser.error("Use positive case and token counts")
    folder = args.out
    if (folder / "run.db").exists():
        parser.error(
            "Use a separate diagnostic folder, outside existing benchmark results"
        )
    folder.mkdir(parents=True, exist_ok=True)
    database = folder / "diagnostic.db"
    if not database.exists() and any(
        (folder / f).exists() for f in ("summary.json", "traces.jsonl")
    ):
        parser.error("Use a fresh output folder")
    paths = {"tuned": args.weights}
    if args.base_weights:
        paths["base"] = args.base_weights
    env = dict(os.environ, HF_HUB_OFFLINE="1")
    env.pop("ANTHROPIC_API_KEY", None)
    python = local.worker_python(Path(local.server_binary()), env)
    with (
        (folder / "lock").open("a") as lock,
        closing(sqlite3.connect(database, isolation_level=None)) as db,
        run.awake(),
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db.execute("CREATE TABLE IF NOT EXISTS pins(key TEXT PRIMARY KEY,value TEXT)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS trials(role TEXT,mode TEXT,n INTEGER,trace TEXT,PRIMARY KEY(role,mode,n))"
        )
        sources = [
            Path(__file__),
            *run.HERE.glob("*.py"),
            *(
                PACKAGES / name
                for name in (
                    "accounting.ap/domain.py",
                    "accounting.ap/tests/base.json",
                    "shopping/world.json",
                    "returns/world.json",
                    "dinner/world.json",
                )
            ),
        ]
        run.pin(
            db,
            "study",
            dict(
                seed=args.seed,
                max_tokens=args.max_tokens,
                sources={
                    str(f.relative_to(run.HERE.parent.parent)): run.yodel.digest(
                        f.read_text()
                    )
                    for f in sources
                },
            ),
        )
        tuned_hash = None
        for role, path in paths.items():
            if not (path / "config.json").is_file():
                parser.error(f"Pass an exact MLX checkpoint with config.json: {path}")
            hashes = local.fingerprint(path)
            if role == "base" and hashes["weights_sha256"] == tuned_hash:
                parser.error(
                    "The comparison checkpoint has the same weights as the tuned checkpoint"
                )
            if role == "tuned":
                tuned_hash = hashes["weights_sha256"]
            run.pin(db, role, hashes)
        try:
            for role, path in paths.items():
                job = dict(
                    role=role,
                    path=str(path.resolve()),
                    database=str(database),
                    cases=args.cases,
                    seed=args.seed,
                    modes=args.modes,
                    max_tokens=args.max_tokens,
                )
                subprocess.run(
                    [*python, str(Path(__file__).resolve()), "--worker"],
                    env=env,
                    input=json.dumps(job),
                    text=True,
                    check=True,
                )
        finally:
            report(db, folder)
    print(folder / "summary.json")


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        worker()
    else:
        main()
