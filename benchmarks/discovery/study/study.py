"""Which way of working finds the most situations that matter, from the same brief?

    study.py prepare OUT --brief access --repeats 5   # a folder for each participant
    study.py pack OUT                                 # mix the notes up for a judge
    study.py score OUT [OUT ...]                      # after the judge wrote matches.json

A participant is a model or a person who gets one folder and the text of its TASK.md.
"""

import argparse
import hashlib
import json
import random
import re
import shutil
import shlex
import statistics
from collections import defaultdict
from itertools import combinations
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CODE = """Work in Python. Write the agent's rules as functions, and its steps, with everything that a
step can end in, as a state machine. Don't write the parts that talk to outside systems. Use
the code to find situations, and run it when that helps."""
ARMS = {
    "checklist": "Go through `CHECKLIST.md` and think. Don't write code.",
    "python": CODE,
    "python_plus": CODE
    + """ Go through `CHECKLIST.md` too. Then
search for trouble: let a program try many random inputs, and every order of steps and
outcomes, against properties that should always hold. Use Hypothesis if it is installed.""",
    "yodel": """Work in YODEL, a language for the rules of agents. `LANGUAGE.md` explains it. `agent/` has a
small policy that compiles. Turn it into the rules for this agent in `agent/module.yodel`,
and put the records it needs in `agent/exports.json`. Use the rules and what the tools say to
find situations.

```sh
./yodel lock agent/             # after you change exports.json
./yodel check --strict agent/   # compile, and warn about likely mistakes
./yodel verify agent/           # follow every path of the workflow
```""",
}
# Set before the study. YODEL has to beat Python at its best, not Python alone.
MARGIN = 0.15
ENOUGH = 5
FIRST = 10


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(a):
    key = HERE / "keys" / f"{a.brief}.json"
    if not key.is_file():
        raise SystemExit("Write the key first, so that no answer can shape it. See key_task.md")
    a.out.mkdir(parents=True)
    rng = random.Random(a.seed)
    arms = [arm for arm in a.arms for _ in range(a.repeats)]
    rng.shuffle(arms)
    people = {}
    for arm in arms:
        name = f"p{rng.randrange(16**6):06x}"
        people[name] = arm
        folder = a.out / "participants" / name
        folder.mkdir(parents=True)
        text = (HERE / "task.md").read_text()
        for word, value in dict(MINUTES=a.minutes, MOST=a.most).items():
            text = text.replace(f"${word}", str(value))
        (folder / "TASK.md").write_text(text)
        (folder / "WORK.txt").write_text(ARMS[arm] + "\n")
        (folder / "limits.json").write_text(json.dumps(dict(minutes=a.minutes, most=a.most)))
        shutil.copy(HERE / "note.py", folder)
        shutil.copy(HERE / "briefs" / f"{a.brief}.md", folder / "BRIEF.md")
        if arm in ("checklist", "python_plus"):
            shutil.copy(HERE / "checklist.md", folder / "CHECKLIST.md")
        if arm == "yodel":
            shutil.copy(ROOT / "LANGUAGE.md", folder)
            shutil.copytree(HERE / "starter", folder / "agent")
            (folder / "yodel").write_text(f'#!/bin/sh\nexec {a.yodel} "$@"\n')
            (folder / "yodel").chmod(0o755)
    save(a.out / "manifest.json", dict(
        brief=a.brief, key=digest(key), minutes=a.minutes, most=a.most, people=people,
    ))
    print(len(people), "folders in", a.out / "participants")


def notes(out, name):
    """When a participant started, and each note with the round it was made in."""
    path = out / "participants" / name / "notes.jsonl"
    rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    work = next((r["at"] for r in rows if "work" in r), None)
    if work is None:
        raise SystemExit(f"{name} didn't do both rounds. Leave this participant out or run it again")
    made = [r | dict(second=r["at"] > work) for r in rows if "situation" in r]
    return rows[0]["at"], made


def pack(a):
    manifest = load(a.out / "manifest.json")
    rows = [
        dict(id=f"{name}-{i}", situation=n["situation"], result=n["result"])
        for name in manifest["people"]
        for i, n in enumerate(notes(a.out, name)[1], 1)
    ]
    for r in rows:
        if re.search(r"yodel|python|hypothesis|checklist|compiler", str(r), re.I):
            print("This note may give its author away:", r["id"])
    random.Random(a.seed).shuffle(rows)
    judge = a.out / "judge"
    judge.mkdir()
    # Neither the IDs nor the order may group the notes by author.
    save(a.out / "packed.json", {f"N{i:03}": r.pop("id") for i, r in enumerate(rows, 1)})
    save(judge / "notes.json", [dict(id=f"N{i:03}") | r for i, r in enumerate(rows, 1)])
    shutil.copy(HERE / "keys" / f"{manifest['brief']}.json", judge / "key.json")
    shutil.copy(HERE / "briefs" / f"{manifest['brief']}.md", judge / "BRIEF.md")
    shutil.copy(HERE / "judge_task.md", judge)
    print(len(rows), "notes in", judge)


def measure(out):
    """One row for each participant."""
    manifest = load(out / "manifest.json")
    path = HERE / "keys" / f"{manifest['brief']}.json"
    if digest(path) != manifest["key"] or digest(path) != digest(out / "judge/key.json"):
        raise SystemExit("The key changed after the study began")
    # What the brief states outright isn't a discovery.
    everything = {k["id"]: k for k in load(path)}
    key = {id: k for id, k in everything.items() if k["brief"] != "said"}
    packed, matches = load(out / "packed.json"), load(out / "judge/matches.json")
    if packed.keys() != matches.keys():
        raise SystemExit("The judge has to answer for every note once")
    for m in matches.values():
        if m["verdict"] not in ("key", "real", "false") or bool(m["keys"]) != (m["verdict"] == "key") or set(m["keys"]) - everything.keys():
            raise SystemExit(f"This can't be scored: {m}")
    given = {packed[id]: m for id, m in matches.items()}
    for name, arm in manifest["people"].items():
        start, made = notes(out, name)
        added = set()
        seen = set()
        found, when, count, source = set(), [], defaultdict(int), defaultdict(int)
        for i, n in enumerate(made, 1):
            m = given[f"{name}-{i}"]
            count["repeat" if m["keys"] and not set(m["keys"]) - seen else m["verdict"]] += 1
            seen |= set(m["keys"])
            new = set(m["keys"]) & key.keys() - found
            if n["second"]:
                source[n["source"]] += len(new)
                added |= new
            found |= new
            when += [(n["at"] - start) / 60] * len(new)
        severe = {k for k, c in key.items() if c["weight"] == "severe"}
        yield dict(
            name=name, arm=arm, brief=manifest["brief"], found=found, key=key,
            recall=len(found) / len(key), severe=len(found & severe) / len(severe),
            false=count["false"], real=count["real"], repeat=count["repeat"], added=len(added),
            severe_added=len(added & severe), notes=len(made),
            first=when[FIRST - 1] if len(when) >= FIRST else None,
            source=dict(source),
        )


def mean(xs):
    xs = list(xs)
    return statistics.fmean(xs) if xs else 0


def score(a):
    rows = [r for out in a.outs for r in measure(out)]
    by = defaultdict(list)
    for r in rows:
        by[r["arm"]].append(r)
    print(f"| Arm | Taking part | Key cases found | Severe ones | Added in round 2 | Severe ones | False alarms | Repeats | Real, not in key | Minutes to {FIRST} | Agreement |")
    print("| --- |" + " ---: |" * 10)
    for arm in ARMS:
        if not (rs := by[arm]):
            continue
        times = [r["first"] for r in rs if r["first"] is not None]
        slow = f"{statistics.median(times):.1f}" if len(times) == len(rs) else f"{len(times)} of {len(rs)} got there"
        # How alike two attempts at the same brief are. An unreliable method finds other things each time.
        same = [
            len(x["found"] & y["found"]) / len(x["found"] | y["found"])
            for x, y in combinations(rs, 2)
            if x["brief"] == y["brief"] and x["found"] | y["found"]
        ]
        print(
            f"| {arm} | {len(rs)} | {mean(r['recall'] for r in rs):.0%} | {mean(r['severe'] for r in rs):.0%} | "
            f"{mean(r['added'] for r in rs):.1f} | {mean(r['severe_added'] for r in rs):.1f} | "
            f"{mean(r['false'] for r in rs):.1f} | {mean(r['repeat'] for r in rs):.1f} | {mean(r['real'] for r in rs):.1f} | {slow} | {f'{mean(same):.0%}' if same else '-'} |"
        )
    kinds = sorted({c["kind"] for r in rows for c in r["key"].values()})
    print("\n| Found, by kind | " + " | ".join(kinds) + " |\n| --- |" + " ---: |" * len(kinds))
    for arm in ARMS:
        if rs := by[arm]:
            cells = []
            for kind in kinds:
                there = [(c in r["found"]) for r in rs for c, k in r["key"].items() if k["kind"] == kind]
                cells.append(f"{sum(there)} of {len(there)}")
            print(f"| {arm} | " + " | ".join(cells) + " |")
    print()
    for arm in ARMS:
        total = defaultdict(int)
        for r in by[arm]:
            for k, n in r["source"].items():
                total[k] += n
        if total:
            print(f"{arm}: added in round 2 from " + ", ".join(f"{k} {n}" for k, n in sorted(total.items())))
    print("\n" + verdict(by))


def verdict(by):
    ours, best = by["yodel"], by["python_plus"]
    briefs = {r["brief"] for r in ours} & {r["brief"] for r in best}
    cells = [[r for r in side if r["brief"] == b] for b in briefs for side in (ours, best)]
    if len(briefs) < 2 or any(len(c) < ENOUGH for c in cells):
        return f"No verdict. It takes two briefs and {ENOUGH} of `yodel` and `python_plus` for each."
    if (easy := mean(r["severe"] for r in best)) > 1 - MARGIN:
        return (
            f"No verdict. `python_plus` found {easy:.0%} of the severe cases, so nothing could beat it by "
            f"{MARGIN:.0%}. Use a harder brief or a weaker model."
        )
    rng = random.Random(1729)

    def gap(pick):
        return mean(
            mean(r["severe"] for r in pick([r for r in ours if r["brief"] == b]))
            - mean(r["severe"] for r in pick([r for r in best if r["brief"] == b]))
            for b in sorted(briefs)
        )

    got = gap(lambda rs: rs)
    spread = sorted(gap(lambda rs: rng.choices(rs, k=len(rs))) for _ in range(5000))
    low, high = spread[125], spread[4874]
    alarms = mean(r["false"] for r in ours) - mean(r["false"] for r in best)
    held = got >= MARGIN and low > 0 and alarms <= 0
    return (
        f"Severe cases, yodel minus python_plus: {got:+.0%} (95% interval {low:+.0%} to {high:+.0%}). "
        f"False alarms: {alarms:+.1f} each. The hypothesis {'held' if held else 'did not hold'}."
    )


def load(path):
    return json.loads(path.read_text())


def save(path, data):
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    q = sub.add_parser("prepare")
    q.add_argument("out", type=Path)
    q.add_argument("--brief", required=True)
    q.add_argument("--repeats", type=int, default=ENOUGH)
    q.add_argument("--arms", nargs="+", choices=ARMS, default=list(ARMS))
    q.add_argument("--minutes", type=int, default=15)
    q.add_argument("--most", type=int, default=60)
    q.add_argument("--seed", type=int, default=1729)
    q.add_argument("--yodel", default=shlex.quote(str(ROOT / "yodel")))
    q = sub.add_parser("pack")
    q.add_argument("out", type=Path)
    q.add_argument("--seed", type=int, default=1729)
    sub.add_parser("score").add_argument("outs", type=Path, nargs="+")
    a = p.parse_args()
    dict(prepare=prepare, pack=pack, score=score)[a.command](a)


if __name__ == "__main__":
    main()
