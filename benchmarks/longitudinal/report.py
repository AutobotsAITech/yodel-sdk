"""Summarize a runner directory: what each session cost and what it broke.

    python -m benchmarks.longitudinal.report DIRECTORY

Writes sessions.csv, with one row per session, and report.json. The totals in the
report come from calls.jsonl, which also has the calls of abandoned sessions.
"""

import argparse
import csv
import json
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from .meter import KINDS, read, total


def load(root):
    results = [json.loads(p.read_text()) for p in root.glob("sessions/**/result.json")]
    return sorted(results, key=lambda r: (r["kind"], r["session"]))


def sessions(results):
    """One row per session, with corrections as sessions of their own."""
    for r in results:
        records = [(r["kind"], r["correct"], r["session_record"])]
        if fix := r.get("correction"):
            records.append(("correction", fix["correct"], fix["session"]))
        for kind, correct, record in records:
            cost, own = record["cost"], kind != "correction"
            yield dict(
                session=r["session"],
                kind=kind,
                model=r["model"],
                arm=r["arm"],
                revision=r["revision"],
                correct=correct,
                built=r["build_error"] is None if own else "",
                regressed=len(r["regressed"]) if own else "",
                missed=len(r["missed"]) if own else "",
                remaining=len(r["remaining"]) if own else "",
                end=record["end"],
                turns=record["turns"],
                calls=cost["calls"],
                failed_calls=cost["failed"],
                **{f"{k}_tokens": cost["tokens"][k] for k in KINDS},
                dollars=cost["dollars"],
                at_most=cost["at_most"],
                api_seconds=cost["api_seconds"],
                tool_seconds=record["tool_seconds"],
                seconds=record["seconds"],
                grading_seconds=r["grading_seconds"] if own else "",
            )


def dollars(rows):
    return sum((Decimal(r["dollars"]) for r in rows), Decimal())


def mean(values):
    return sum(values) / len(values) if values else None


def summarize(root):
    results, calls = load(root), read(root / "calls.jsonl")
    rows = list(sessions(results))
    # A session that was cut short started over, so its calls are not in any result.
    kept = {(r["session"], r["attempt"]) for r in results}
    lost = [c for c in calls if (c["session"], c["run"]) not in kept]
    if dollars(rows) + dollars(lost) != dollars(calls):
        raise ValueError("session costs do not add up to the call log")
    groups = {}
    for model, arm in sorted({(r["model"], r["arm"]) for r in results}):
        mine = [r for r in rows if (r["model"], r["arm"]) == (model, arm)]
        kinds = defaultdict(list)
        for r in mine:
            kinds[r["kind"]].append(r)
        chains = defaultdict(list)
        for r in kinds["chain"]:
            chains[r["session"].rsplit("/", 1)[0]].append(r)
        curves = {}
        for name, steps in sorted(chains.items()):
            steps.sort(key=lambda r: r["revision"])
            regressions, spent, curve = 0, Decimal(), []
            for r in steps:
                regressions += r["regressed"]
                spent += Decimal(r["dollars"])
                curve.append(
                    dict(
                        revision=r["revision"],
                        regressions=regressions,
                        dollars=str(spent),
                    )
                )
            curves[name] = curve
        build = mean([Decimal(r["dollars"]) for r in kinds["build"]])
        right = sum(r["correct"] for r in kinds["chain"])
        # Every chain would have needed its own V0, so charge one build to each.
        spent = dollars(kinds["chain"]) + (build or 0) * len(chains)
        groups[f"{model} {arm}"] = dict(
            chains=curves,
            regressions_per_chain=mean([c[-1]["regressions"] for c in curves.values()]),
            revisions=len(kinds["chain"]),
            correct_revisions=right,
            build_dollars=None if build is None else str(build),
            dollars_per_correct_revision=str(spent / right) if right else None,
            by_kind={
                kind: dict(
                    sessions=len(found),
                    dollars=str(dollars(found)),
                    seconds=round(sum(r["seconds"] for r in found), 1),
                )
                for kind, found in sorted(kinds.items())
                if found
            },
        )
    config = json.loads((root / "config.json").read_text())
    return rows, dict(
        simulated=config["simulated"],
        prices_from=config["priced"],
        total=total(calls),
        abandoned=total(lost),
        groups=groups,
    )


def show(report):
    if report["simulated"]:
        print("SIMULATED RUN: no model was called, and every cost below is made up.\n")
    whole, lost = report["total"], report["abandoned"]
    print(
        f"Total ${Decimal(whole['dollars']):.4f} in {whole['calls']} calls, at "
        f"{report['prices_from']} prices. At most ${Decimal(whole['at_most']):.4f} "
        f"if {whole['failed']} failed calls were billed in full."
    )
    print(f"Abandoned sessions: ${Decimal(lost['dollars']):.4f}\n")
    for name, group in report["groups"].items():
        print(name)
        for kind, k in group["by_kind"].items():
            each = Decimal(k["dollars"]) / k["sessions"]
            print(
                f"  {kind:<11}{k['sessions']:>4} sessions  ${Decimal(k['dollars']):.4f}"
                f"  ${each:.4f} each  {k['seconds'] / k['sessions']:.0f}s each"
            )
        for chain, curve in group["chains"].items():
            print(f"  chain {chain.rsplit('/', 1)[1]}, cumulative")
            print("    revision   " + "".join(f"{c['revision']:>9}" for c in curve))
            print("    regressions" + "".join(f"{c['regressions']:>9}" for c in curve))
            costs = "".join(f"{Decimal(c['dollars']):>9.4f}" for c in curve)
            print("    dollars    " + costs)
        if group["revisions"]:
            cost = group["dollars_per_correct_revision"]
            cost = f"${Decimal(cost):.4f}" if cost else "none correct"
            basis = "with" if group["build_dollars"] else "without"
            print(
                f"  correct revisions {group['correct_revisions']} of "
                f"{group['revisions']}, cost of each {cost}, {basis} the V0 build"
            )
        print()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    root = parser.parse_args().directory
    rows, report = summarize(root)
    if not rows:
        sys.exit("No finished sessions")
    with (root / "sessions.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, rows[0])
        writer.writeheader()
        writer.writerows(rows)
    (root / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    show(report)


if __name__ == "__main__":
    main()
