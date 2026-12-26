"""Replay all choices against the frozen transitions without a model or policy runtime."""

import argparse
import json
import statistics
from pathlib import Path

from recovery import ORDERS, episode, inputs, trials


def verify(corpus, log, guidance=None):
    cases, conditions, plans, hashes = inputs(corpus, guidance)
    records = list(map(json.loads, log.read_text().splitlines()))
    meta = records.pop(0)
    if any(meta.get(k) != v for k, v in hashes.items()):
        raise ValueError("different recovery cases or guidance")
    for row, trial in zip(records, trials(cases, conditions), strict=True):
        calls = iter(row["calls"])

        def replay(prompt, menu):
            step = next(calls)
            if not isinstance(step["input"], int) or step["input"] < 1:
                raise ValueError("invalid token count")
            return step["action"], step["input"]

        if episode(*trial, replay, plans[trial[1]]) != row:
            raise ValueError(f"replay mismatch for {trial[1:]}")
    return conditions, meta, records


def success(row):
    return row["outcome"] == "success"


def stats(rows):
    wins = [r for r in rows if success(r)]
    calls = [c for r in rows for c in r["calls"]]
    return dict(
        recovered=len(wins),
        trials=len(rows),
        first_allowed=sum(r["calls"][0].get("refused") is False for r in rows),
        repeated_refusals=sum(c.get("repeat", False) for c in calls),
        total_refusals=sum(c.get("refused", False) for c in calls),
        abandoned=sum(r["outcome"] == "abandoned" for r in rows),
        exhausted=sum(r["outcome"] == "limit" for r in rows),
        calls=len(calls),
        calls_per_recovery=round(statistics.mean(len(r["calls"]) for r in wins), 2)
        if wins
        else None,
        input_tokens=sum(c["input"] for c in calls),
        output_tokens=len(calls),
        repeated_refuels=sum(
            sum(c["action"] == "refuel_data(2 GB)" for c in r["calls"]) > 1
            for r in rows
        ),
    )


def report(corpus, log, guidance=None):
    conditions, meta, records = verify(corpus, log, guidance)
    data = json.loads(corpus.read_bytes())
    by_arm = {arm: [r for r in records if r["arm"] == arm] for arm in conditions}
    domains = sorted({r["domain"] for r in records})
    paired = {}
    for arm in conditions:
        baselines = ["boolean", "steergen"]
        if arm in ("ranked_refusal", "ongoing", "ranked"):
            baselines.append("alternatives")
        if arm == "ranked":
            baselines.extend(["ranked_refusal", "ongoing"])
        for baseline in baselines:
            if baseline == arm:
                continue
            diff = [
                int(success(a)) - int(success(b))
                for a, b in zip(by_arm[arm], by_arm[baseline], strict=True)
            ]
            n = len(data["cases"])
            # Pool the menu permutations within each case before counting case wins.
            case_diff = [sum(diff[i::n]) for i in range(n)]
            paired[f"{arm} vs {baseline}"] = dict(
                wins=diff.count(1),
                losses=diff.count(-1),
                ties=diff.count(0),
                delta_pp=round(100 * statistics.mean(diff), 2),
                case_wins=sum(x > 0 for x in case_diff),
                case_losses=sum(x < 0 for x in case_diff),
            )
    return dict(
        **meta,
        steergen=data["steergen"],
        cases=len(data["cases"]),
        menu_seeds=ORDERS,
        arms={arm: stats(rows) for arm, rows in by_arm.items()},
        domains={
            domain: {
                arm: stats([r for r in rows if r["domain"] == domain])["recovered"]
                for arm, rows in by_arm.items()
            }
            for domain in domains
        },
        paired=paired,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("corpus", type=Path)
    parser.add_argument("log", type=Path)
    parser.add_argument("--guidance", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(args.corpus, args.log, args.guidance), indent=2))
