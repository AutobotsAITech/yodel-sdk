"""Run the longitudinal experiment on the refund agent. See DESIGN.md.

    python -m benchmarks.longitudinal.runner DIRECTORY --client replay
    python -m benchmarks.longitudinal.runner DIRECTORY --client live --budget 5
    python -m benchmarks.longitudinal.report DIRECTORY

`replay` applies the reference versions through the same tools and containers. It
makes no network calls, and its token counts are made up. `live` calls the paid API
and needs --budget, in dollars, which also counts earlier runs in DIRECTORY.
It also needs the Anthropic SDK, which is not in requirements.lock:

    PYTHONPATH=python uv run --no-project --python 3.12 --with anthropic==2.24.0 \\
        python -m benchmarks.longitudinal.runner ...

Running a command again continues it. Finished sessions are kept. A session that was
cut short starts over, and what it had already cost stays in calls.jsonl.
"""

import argparse
import difflib
import hashlib
import json
import random
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from . import hidden, meter, repo, sandbox, session
from .refund import LAST, REQUIREMENTS

MODELS = ("claude-sonnet-5-6", "claude-haiku-5-5")
KINDS = ("build", "chain", "reset")
TEXT = {r.id: r.text for r in REQUIREMENTS}
BUILD = """\
Build this service from its specification. Write refund.py, and any other file \
docs/guide.md lists, with tests.

"""
REVEAL = """\
Acceptance tests found problems in the current code. Fix the causes, not only these \
cases, and update the tests in the repository.

"""


def tools_digest():
    """Identify everything that must stay frozen during an experiment."""
    here = Path(__file__).parent
    names = ("refund.py", "refund_v0.md", "engine.py", "host.py", "hidden.py")
    names += ("repo.py", "session.py", "sandbox.py", "runner.py")
    paths = [here / name for name in names]
    for folder in ("agent", "python_arm", "yodel_arm"):
        paths += [p for p in (here / folder).iterdir() if p.is_file()]
    found = hashlib.sha256()
    for path in sorted(paths):
        data = path.read_bytes()
        found.update(f"{path.relative_to(here)} {len(data)}\n".encode() + data)
    return found.hexdigest()


# Grading ---------------------------------------------------------------------


def grade(arm, revision, before, after):
    """Grade `after` with the hidden tests. Return (files to carry, record).

    If it does not build, carry `before` and grade that instead.
    """
    start = time.monotonic()
    with sandbox.Program(arm, after) as new:
        error = new.error
        if revision == 0:
            failed = {} if error else hidden.failures(new, 0)
            missed = sorted(failed) if not error else ["build"]
            result = dict(regressed=[], missed=missed, remaining=[])
        elif error:
            with sandbox.Program(arm, before) as old:
                result = hidden.grade(old, old, revision)
                failed = hidden.failures(old, revision)
        else:
            with sandbox.Program(arm, before) as old:
                result = hidden.grade(old, new, revision)
                failed = hidden.failures(new, revision)
    correct = not error and not any(result.values())
    record = dict(result, build_error=error, correct=correct)
    record["failures"] = failed
    record["grading_seconds"] = round(time.monotonic() - start, 3)
    return before if error else after, record


def reveal(record):
    """Describe failures to an agent in a correction session."""
    if record["build_error"]:
        return f"{REVEAL}The code does not start: {record['build_error']}"
    lines = []
    for rule, problems in record["failures"].items():
        lines.append(f"Rule: {TEXT[rule]}")
        for p in problems[:3]:
            lines.append(f"- {p['case']}: expected {p['want']}, got {p['got']}")
            if p["error"]:
                lines.append(f"  {p['error']}")
    return REVEAL + "\n".join(lines)


def changes(before, after):
    """Return (diff text, {file: [lines added, lines removed]})."""
    text, count = [], {}
    for name in sorted(before.keys() | after.keys()):
        old = before.get(name, "").splitlines(keepends=True)
        new = after.get(name, "").splitlines(keepends=True)
        if old != new:
            lines = list(difflib.unified_diff(old, new, f"a/{name}", f"b/{name}"))
            text += [x if x.endswith("\n") else x + "\n" for x in lines]
            count[name] = [
                sum(x.startswith(sign) for x in lines[2:]) for sign in ("+", "-")
            ]
    return "".join(text), count


# Clients that cost nothing ---------------------------------------------------


class Replay:
    """Stand in for the API by writing the reference for each revision.

    It checks the runner, not a model. Token counts come from text lengths.
    """

    simulated = True

    def send(self, request):
        system, first = request["system"], request["messages"][0]["content"]
        arm = "yodel" if "refund.yodel" in system else "python"
        k = 0
        if "The policy version in the view is now" in first:
            k = int(first.split("The policy version in the view is now ")[1][0])
        turn = sum(m["role"] == "assistant" for m in request["messages"])
        content, stop = self.act(arm, k, turn, first)
        for i, block in enumerate(content):
            if block["type"] == "tool_use":
                block["id"] = f"tool-{turn}-{i}"
        size = [len(json.dumps(m)) // 4 for m in request["messages"]]
        fixed = len(json.dumps([request["tools"], system])) // 4
        cached = fixed + sum(size[:-2]) if turn else 0
        usage = dict(
            input_tokens=3,
            cache_creation_input_tokens=fixed + sum(size) - cached,
            cache_read_input_tokens=cached,
            output_tokens=len(json.dumps(content)) // 4,
        )
        model = request["model"]
        return dict(id="simulated", model=model, content=content, stop_reason=stop, usage=usage)  # fmt: skip

    def act(self, arm, k, turn, first):
        def tool(name, **data):
            return dict(type="tool_use", name=name, input=data)

        if turn == 0:
            return [tool("bash", command="cat docs/*.md; ls")], "tool_use"
        if turn == 1:
            files = self.files(arm, k)
            return [
                tool("write_file", path=name, content=text)
                for name, text in files.items()
            ], "tool_use"
        if turn == 2:
            command = "pytest -q && mypy refund.py && diff -ru /start /work | wc -l"
            if arm == "yodel":
                command = f"yodel check && {command}"
            return [tool("bash", command=command)], "tool_use"
        return [dict(type="text", text="Done.")], "end_turn"

    def files(self, arm, k):
        return repo.reference(arm, k)


# Sessions --------------------------------------------------------------------


class Runner:
    def __init__(self, root, client, budget=None, correct=True):
        self.root, self.correct = root, correct
        self.meter = meter.Meter(root / "calls.jsonl", client, budget)
        self.stop = threading.Event()
        self.lock = threading.Lock()

    def revise(self, name, kind, model, arm, k, before):
        """Run one session, grade it and save it. Return the files to carry."""
        folder = self.root / "sessions" / name
        done = folder / "result.json"
        if done.exists():
            return json.loads((folder / "carried.json").read_text())
        if self.stop.is_set():
            raise InterruptedError("another chain stopped")
        folder.mkdir(parents=True, exist_ok=True)
        attempt = len(list(folder.glob("attempt-*"))) + 1
        work = folder / f"attempt-{attempt}"
        labels = dict(session=name, kind=kind, arm=arm, revision=k, run=attempt)
        message = BUILD + repo.spec() if kind == "build" else repo.ticket(k)
        after, record = session.run(
            self.meter, model, arm, k, before, message, work, labels
        )
        carried, result = grade(arm, k, before, after)
        text, count = changes(before, after)
        (work / "changes.diff").write_text(text)
        (work / "files.json").write_text(json.dumps(after, indent=1))
        result.update(changed=count, attempt=attempt, session_record=record)
        if self.correct and not result["correct"]:
            result["correction"] = self.fix(
                name, kind, model, arm, k, after, message, result, work, labels
            )
        self.add_costs(name, attempt, result)
        details = dict(session=name, kind=kind, model=model, arm=arm, revision=k)
        (folder / "carried.json").write_text(json.dumps(carried))
        # Written last, so that its presence means the session is complete.
        partial = folder / "result.tmp"
        partial.write_text(json.dumps({**details, **result}, indent=1) + "\n")
        partial.rename(done)
        self.say(name, result)
        return carried

    def add_costs(self, name, attempt, result):
        """Copy what each session cost from the call log into its record."""
        rows = [
            r
            for r in meter.read(self.meter.path)
            if r["session"] == name and r["run"] == attempt
        ]
        for record, corrects in ((result, False), (result.get("correction"), True)):
            if record:
                own = [r for r in rows if (r["kind"] == "correction") == corrects]
                key = "session" if corrects else "session_record"
                record[key]["cost"] = meter.total(own)

    def fix(self, name, kind, model, arm, k, files, message, result, work, labels):
        """Measure what reaching correctness costs, on a copy that is thrown away."""
        rounds = []

        def again(now):
            _, found = grade(arm, k, files, now)
            left = sorted(found["failures"]) or ([] if found["correct"] else ["build"])
            rounds.append(left)
            if found["correct"] or len(rounds) >= session.ROUNDS:
                return None
            return reveal(found)

        first = f"{message}\n\nThis work was already attempted.\n\n{reveal(result)}"
        fixed, record = session.run(
            self.meter, model, arm, k, files, first, work / "correction",
            dict(labels, kind="correction", corrects=kind), again,
        )  # fmt: skip
        # A session that ran out of turns was not graded after its last edit.
        if record["end"] != "finished":
            again(fixed)
        return dict(correct=not rounds[-1], rounds=rounds, session=record)

    def say(self, name, result):
        cost = result["session_record"]["cost"]
        fix = result.get("correction")
        extra = (
            f" + ${Decimal(fix['session']['cost']['dollars']):.4f} fix" if fix else ""
        )
        state = "correct" if result["correct"] else "failing"
        if result["build_error"]:
            state = "no build"
        bad = Counter({k: len(result[k]) for k in ("regressed", "missed", "remaining")})
        with self.lock:
            print(
                f"{name:<44} {state:<9} {dict(+bad) or ''} "
                f"${Decimal(cost['dollars']):.4f} in {cost['calls']} calls{extra}",
                flush=True,
            )

    def unit(self, unit):
        kind, model, arm, number = unit
        prefix = f"{kind}/{model}/{arm}/{number}"
        try:
            if kind == "build":
                self.revise(prefix, kind, model, arm, 0, repo.blank())
            elif kind == "reset":
                index, k = number.split("-v")
                self.revise(
                    prefix, kind, model, arm, int(k), repo.reference(arm, int(k) - 1)
                )
            else:
                files = repo.reference(arm, 0)
                for k in range(1, self.revisions + 1):
                    files = self.revise(f"{prefix}/v{k}", kind, model, arm, k, files)
        except BaseException:
            self.stop.set()
            raise

    def run(self, units, revisions=LAST, jobs=1):
        self.revisions = revisions
        with ThreadPoolExecutor(jobs) as pool:
            tasks = [pool.submit(self.unit, unit) for unit in units]
            try:
                errors = [e for t in tasks if (e := t.exception())]
            except KeyboardInterrupt:
                print("Finishing the current sessions, then stopping.", flush=True)
                self.stop.set()
                raise
        # The first real cause is more useful than the chains it stopped.
        errors.sort(key=lambda e: isinstance(e, InterruptedError))
        if errors:
            raise errors[0]


def plan(models, arms, kinds, repeats, revisions, seed):
    """Independent units of work, with the arm order randomized within each repeat."""
    rng, units = random.Random(seed), []
    for kind in kinds:
        for repeat in range(1, repeats + 1):
            for model in models:
                names = [str(repeat)]
                if kind == "reset":  # V1 of a chain already starts from verified V0.
                    names = [f"{repeat}-v{k}" for k in range(2, revisions + 1)]
                for name in names:
                    for arm in rng.sample(arms, len(arms)):
                        units.append((kind, model, arm, name))
    return units


def prepare(root, client, **settings):
    """Write the configuration, or check that it has not changed."""
    config = dict(
        settings,
        simulated=client.simulated,
        effort=session.EFFORT,
        turns=session.TURNS,
        tokens=session.TOKENS,
        reply=session.REPLY,
        rounds=session.ROUNDS,
        priced=meter.PRICED,
        prices={m: [list(row) for row in rows] for m, rows in meter.PRICES.items()},
        images=sandbox.images(),
        digest=tools_digest(),
    )
    config = json.loads(json.dumps(config))
    path = root / "config.json"
    if path.exists():
        saved = json.loads(path.read_text())
        changed = sorted(k for k in config if saved.get(k) != config[k])
        if changed:
            raise SystemExit(f"Use a new directory. These changed: {changed}")
        return
    if root.exists() and any(root.iterdir()):
        raise SystemExit(f"{root} is not empty and has no config.json")
    root.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=1) + "\n")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("directory", type=Path)
    parser.add_argument("--client", choices=["replay", "live"], required=True)
    parser.add_argument("--budget", type=Decimal, help="dollars, needed for live")
    parser.add_argument("--models", nargs="+", choices=MODELS, default=list(MODELS))
    parser.add_argument("--arms", nargs="+", choices=repo.ARMS, default=list(repo.ARMS))
    parser.add_argument("--kinds", nargs="+", choices=KINDS, default=["chain"])
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument(
        "--revisions", type=int, default=LAST, choices=range(1, LAST + 1)
    )
    parser.add_argument("--no-correction", action="store_true")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args()
    if args.client == "live" and (args.budget is None or args.budget <= 0):
        parser.error("--client live spends money, so it needs --budget")
    client = meter.Live() if args.client == "live" else Replay()
    settings = dict(
        models=args.models,
        arms=args.arms,
        kinds=args.kinds,
        repeats=args.repeats,
        revisions=args.revisions,
        correction=not args.no_correction,
        seed=args.seed,
    )
    if not (args.directory / "config.json").exists():
        sandbox.build()
    prepare(args.directory, client, **settings)
    units = plan(
        args.models, args.arms, args.kinds, args.repeats, args.revisions, args.seed
    )
    runner = Runner(args.directory, client, args.budget, not args.no_correction)
    try:
        runner.run(units, args.revisions, args.jobs)
    except (
        meter.BudgetError,
        meter.RequestError,
        meter.Interrupted,
        sandbox.SandboxError,
    ) as exc:
        sys.exit(f"Stopped: {exc}\nRun the same command to continue.")
    print(f"${runner.meter.spent:.4f} at most, including earlier runs here")


if __name__ == "__main__":
    main()
