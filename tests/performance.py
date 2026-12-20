"""Compare like-for-like packaged trials to an independently reviewed baseline."""

import os
from pathlib import Path
from host.policy import require
from yodel import digest
from yodel.replay import write
from delivery import read

METRICS = ("p95Us", "p99Us", "peakKiB", "queueDepth")
DOMAINS = ("inquiry", "accounting")


def compare(before, after, targets):
    require(
        len(before["trials"]) == len(after["trials"]) == targets["trials"], "TRIALS"
    )
    rows = []
    investigate = []
    for i, (prior, trial) in enumerate(
        zip(before["trials"], after["trials"], strict=True)
    ):
        require(
            set(prior) == set(trial) == set(METRICS)
            and all(
                type(sample[k]) is int and sample[k] >= (0 if k == "queueDepth" else 1)
                for k in METRICS
                for sample in (prior, trial)
            ),
            "MEASUREMENTS",
        )
        rows.append({k: trial[k] - prior[k] for k in METRICS})
        for k in ("p95Us", "peakKiB"):
            if trial[k] * 100 > prior[k] * (100 + targets["maxRegressionPercent"]):
                investigate.append([i, k])
    costs = {}
    for domain in DOMAINS:
        a, b = before["cost"][domain], after["cost"][domain]
        for data in (a, b):
            require(
                set(data) == {"totalCents", "verified"}
                and all(type(v) is int and v >= 0 for v in data.values())
                and data["verified"] > 0,
                "NO_COMPLETIONS",
            )
        # Keep integer ratios. Never divide by zero or exclude failed-run spend.
        num = b["totalCents"] * a["verified"] - a["totalCents"] * b["verified"]
        costs[domain] = dict(deltaCents=num, denominator=a["verified"] * b["verified"])
        if (
            num * 100
            > targets["quality"]["costIncreasePercent"]
            * a["totalCents"]
            * b["verified"]
        ):
            investigate.append([domain, "cost"])
    return dict(delta=rows, cost=costs, investigate=investigate)


def baseline(root, plan, checks):
    checks["matched-performance"] = "blocked"
    if not os.getenv("YODEL_EVIDENCE"):
        return
    path = Path(os.environ["YODEL_EVIDENCE"]) / "performance.json"
    if not path.exists() or any(
        checks.get(k) != "passed"
        for k in (
            "performance-baseline",
            "load",
            "inquiry-quality",
            "accounting-quality",
        )
    ):
        return
    try:
        source = read(path)
        binding = plan["candidate"]
        require(
            set(source) == {"candidate", "prior", "trials", "cost"}
            and source["prior"] == binding["prior"]
            and source["candidate"] == digest(binding)
            and set(source["cost"]) == set(DOMAINS)
            and digest(source) == os.environ.get("YODEL_PERFORMANCE_DIGEST"),
            "BASELINE",
        )
        after = dict(trials=[], cost={})
        for i in range(plan["targets"]["trials"]):
            sample = read(root / "load" / f"trial-{i}" / "summary.json")
            after["trials"].append(
                {
                    k: sample["local"][k] if k != "queueDepth" else sample[k]
                    for k in METRICS
                }
            )
        for domain in DOMAINS:
            agent = read(root / (domain + "-quality.json"))["results"]["all"]["agent"]
            after["cost"][domain] = {k: agent[k] for k in ("totalCents", "verified")}
        result = compare(source, after, plan["targets"])
        write(root / "comparison.json", dict(baseline=source, measured=after, **result))
        checks["matched-performance"] = (
            "passed" if not result["investigate"] else "review-required"
        )
    except (TypeError, KeyError, OSError, ValueError):
        checks["matched-performance"] = "failed"
