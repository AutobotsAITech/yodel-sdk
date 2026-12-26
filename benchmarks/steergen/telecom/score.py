"""Score a results folder. Standard library only, no model.

    python3.12 score.py DIR [--test-split split_tasks.json]
"""

import argparse
import json
from collections import Counter, defaultdict
from math import comb
from pathlib import Path
import random

PAIRS = [("yodel", "steergen"), ("yodel", "baseline"), ("steergen", "baseline"), ("yodel", "blind"), ("steergen", "blind")]


def load(folder):
    rows = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json")) if p.name not in ("study.json", "results.json")]
    broken = [r for r in rows if r["error"]]
    if broken:
        print(f"WARNING: {len(broken)} simulations never finished and are left out")
    return [r for r in rows if not r["error"]]


def solved(r):
    return r["reward"] == 1.0


def recovered(r):
    """For each refused call, whether the same tool was allowed later in the conversation."""
    calls = [(e["tool"], e["accepted"]) for e in r["log"] if e.get("tool") and e["tool"] != "End"]
    return [(tool, True) in calls[i + 1 :] for i, (tool, ok) in enumerate(calls) if not ok]


def repeats(r):
    seen, n = set(), 0
    for f in r["refused"]:
        key = (f["tool"], json.dumps(f["args"], sort_keys=True))
        n += key in seen
        seen.add(key)
    return n


def summary(rows):
    hit = [r for r in rows if r["refused"]]
    hit_calls = [recovered(r) for r in hit]
    calls = [x for v in hit_calls for x in v]
    feedback = [len(f["feedback"]) for r in rows for f in r["refused"]]
    return dict(
        simulations=len(rows),
        solved=sum(map(solved, rows)),
        solved_pct=round(100 * sum(map(solved, rows)) / len(rows), 1),
        broke_policy=sum(bool(r["judge"]["violations"]) for r in rows),
        violations=dict(Counter(v["rule"] for r in rows for v in r["judge"]["violations"])),
        judge_diverged=sum(r["judge"]["diverged"] for r in rows),
        with_refusal=len(hit),
        solved_with_refusal=sum(map(solved, hit)),
        refusals=len(calls),
        refused_tool_later_allowed=sum(calls),
        conversations_all_recovered=sum(map(all, hit_calls)),
        repeated_refusals=sum(map(repeats, rows)),
        mean_feedback_chars=round(sum(feedback) / len(feedback)) if feedback else 0,
        agent_calls=round(sum(r["usage"]["agent"]["calls"] for r in rows) / len(rows), 1),
        agent_tokens=round(sum(r["usage"]["agent"][k] for r in rows for k in ("input", "read", "write")) / len(rows)),
        cost_usd=round(sum(r["cost"] for r in rows), 2),
    )


def paired(rows, a, b, keep=lambda x, y: True):
    """Wins for each arm on the same task and trial, an exact sign test and a task bootstrap."""
    table = {(r["task"], r["trial"], r["arm"]): r for r in rows}
    gaps = defaultdict(list)
    for (task, trial, arm), r in table.items():
        other = table.get((task, trial, b))
        if arm == a and other and keep(r, other):
            gaps[task].append(solved(r) - solved(other))
    flat = [g for v in gaps.values() for g in v]
    if not flat:
        return None
    wins, losses = flat.count(1), flat.count(-1)
    means = [sum(v) / len(v) for v in gaps.values()]
    net = [sum(v) for v in gaps.values()]
    up, n = sum(x > 0 for x in net), sum(x != 0 for x in net)
    p = min(1, 2 * sum(comb(n, i) for i in range(min(up, n - up) + 1)) / 2**n) if n else 1.0
    rng = random.Random(0)
    draws = sorted(sum(rng.choices(means, k=len(means))) / len(means) for _ in range(5000))
    return dict(
        pairs=len(flat), wins=wins, losses=losses, points=round(100 * sum(means) / len(means), 1),
        ci95=[round(100 * draws[125], 1), round(100 * draws[4874], 1)], sign_test_p=round(p, 3),
    )


def recovery(rows, a, b):
    """Gap in the share of refused conversations where every refused tool was later allowed.

    The interval resamples tasks, keeping all of a task's trials and both arms together.
    """
    tasks = defaultdict(lambda: [0, 0, 0, 0])
    for r in rows:
        counts = tasks[r["task"]]
        if r["arm"] in (a, b) and r["refused"]:
            at = 0 if r["arm"] == a else 2
            counts[at] += all(recovered(r))
            counts[at + 1] += 1

    def gap(sample):
        x, n, y, m = map(sum, zip(*sample))
        return 100 * (x / n - y / m) if n and m else None

    counts = list(tasks.values())
    if not counts or (points := gap(counts)) is None:
        return None
    rng = random.Random(0)
    draws = sorted(g for _ in range(5000) if (g := gap(rng.choices(counts, k=len(counts)))) is not None)
    low, high = draws[int(0.025 * len(draws))], draws[int(0.975 * len(draws)) - 1]
    x, n, y, m = map(sum, zip(*counts))
    return {a: f"{x}/{n}", b: f"{y}/{m}", "points": round(points, 1), "ci95": [round(low, 1), round(high, 1)]}


def report(rows):
    arms = sorted({r["arm"] for r in rows}, key=["baseline", "blind", "steergen", "yodel"].index)

    def either(x, y):
        return bool(x["refused"] or y["refused"])

    return dict(
        arms={a: summary([r for r in rows if r["arm"] == a]) for a in arms},
        paired={f"{a} - {b}": paired(rows, a, b) for a, b in PAIRS if {a, b} <= set(arms)},
        paired_where_a_call_was_refused={
            f"{a} - {b}": paired(rows, a, b, either) for a, b in PAIRS if {a, b} <= set(arms) and "baseline" not in (a, b)
        },
        recovery={f"{a} - {b}": recovery(rows, a, b) for a, b in PAIRS if {a, b} <= set(arms) and "baseline" not in (a, b)},
        by_issue={
            k: {a: f"{sum(solved(r) for r in v if r['arm'] == a)}/{sum(r['arm'] == a for r in v)}" for a in arms}
            for k in ("service_issue", "mobile_data_issue", "mms_issue")
            if (v := [r for r in rows if r["task"].startswith(f"[{k}]")])
        },
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("--test-split", type=Path)
    args = ap.parse_args()
    rows = load(args.folder)
    result = dict(all=report(rows))
    if args.test_split:
        held = set(json.loads(args.test_split.read_text())["test"])
        result["test_split"] = report([r for r in rows if r["task"] in held])
    trials = sorted({r["trial"] for r in rows})
    if len(trials) > 1:
        # Recovery was chosen after seeing trial 0, so it is tested on the later trials only.
        result["later_trials"] = report([r for r in rows if r["trial"] > 0])
        result["by_trial"] = {t: {a: v["solved"] for a, v in report([r for r in rows if r["trial"] == t])["arms"].items()} for t in trials}
    print(json.dumps(result, indent=1))
