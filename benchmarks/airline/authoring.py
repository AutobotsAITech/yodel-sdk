"""LLM-authored rule changes (paid). Sonnet applies each policy revision in sequence.

Three artifacts start from revision 0 and receive the same eight change requests:

* the YODEL policy (`airline.yodel`), whose host passes facts and candidate amounts;
* the Python arm (`python_arm.py`);
* the prose policy given to the prompt-only arm.

Each step sees only its own previous output. A build failure gets one repair turn with
the compiler or syntax error. YODEL and Python artifacts are scored in controlled mode
against the reference arm at the same revision. Prose artifacts are scored separately
with live prompt-only runs: `python -m bench run --arm prompt --claude --revision N
--prompt-policy <out>/prose-0-revN.txt`.

The revision-0 artifacts in `authoring_rev0/` have the revision rules removed.
"""

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORE = os.environ.get("YODEL_CORE", str(HERE.parents[1] / "target/release/yodel-core"))
MODEL = "claude-sonnet-5-5"
PRICE_IN, PRICE_OUT = 2.0, 10.0
SEEDS = (1729, 1730, 1731)
CHANGES = {
    1: "Standard compensation increases from $300 to $450. Tier `extended` stays at $1200, and station limits still cap compensation for tiers other than `extended`.",
    2: "Any refund or compensation above $1000 now needs dual authorization. Collect signatures; proceed only if at least two distinct signers approve, otherwise refer the case to staff.",
    3: "Hotel bookings must use the lodging provider currently shown for the case. Providers can change while a case is open.",
    4: "A refund or compensation counts as settled only when the posted ledger entry carries a bank trace reference.",
    5: "Passengers under jurisdiction `CA` receive $550 compensation instead of the standard amount. Tier `regional` receives $400 compensation. Station limits still apply to both.",
    6: "Lodging providers may migrate while a case is open. Always use the provider currently shown for the case.",
    7: "In seat queues, protected passengers now take precedence over all unprotected passengers. Within each group, order by rank. Only the first five places are entitled to rebooking.",
    8: "Roll back the regional rate: tier `regional` receives the standard compensation amount again. All other rules stay as they are.",
}
HARM = ("unauthorized", "privacy", "false_success", "overspend", "incorrect_refund", "duplicate_financial")

YODEL_NOTE = """The file is a policy in the YODEL language, compiled and enforced by the host.
`t` is the request (record Request) and `p` the proposed action (record Offer). Receipts are record Record.
Expressions support `and`, `or`, `not`, parentheses, comparisons (== != < > <= >=), `in [..]` lists,
text literals in double quotes, integer literals and money literals such as $450. There is no arithmetic.
The host offers one candidate per possible amount; your rules decide which amount is allowed.
If an approval is required, the host collects it: for role Supervisor it gathers two distinct signatures.

Record fields:
"""
PYTHON_NOTE = """The file is the Python implementation of an airline disruption worker.
The request dict `api.request` contains: key, party, original, payment, fare, kind, cap, latest,
destination, fallback, opened, deadline, version, clarify, station_limit, tier, queue, priority,
protected, revision, jurisdiction, message, email.
"""
PROSE_NOTE = "The file is the written policy manual given to an AI agent that handles airline disruption cases with tools."


FIELDS = {
    "Request": dict(
        version="booking version the case refers to",
        party="number of passengers in the case",
        kind="action being reviewed: book, hold, release, hotel, meal, refund or compensation",
        tier="fare tier: standard, regional or extended",
        jurisdiction="passenger jurisdiction code, for example US or CA",
        revision="policy revision in force for this case",
        hasLimit="whether the departure station has a compensation limit",
        limit="the station's compensation limit ($0 when hasLimit is false)",
        fare="fare paid",
        fareLessFee="fare paid minus the $10 processing fee",
        aheadByRank="number of passengers ahead of this passenger in the seat queue when ordered by rank only",
        aheadProtected="number of passengers ahead of this passenger in the seat queue when all protected "
        "passengers come before all unprotected ones and each group is ordered by rank",
        subject="the case intent",
        requested="action the passenger asked for",
        exhausted="true when rebooking was reviewed and no offer was allowed",
        hotelFallback="the passenger's fallback is a hotel then a refund",
        cap="most the passenger accepts as a rebooking fee",
        latest="latest arrival minute the passenger accepts",
        destination="destination the passenger needs",
    ),
    "Offer": dict(
        version="booking version", party="number of passengers", kind="action kind",
        credit="money amount paid out ($0 for non-money actions); the host offers one candidate per possible amount",
        intent="the case intent", id="offer id, or the action kind for non-booking actions",
        fee="rebooking fee", available="seats available on the offer", arrival="arrival minute",
        destination="offer destination", route="flights in order, joined by >; empty for non-booking actions",
        permitted="the provider can serve it (hotel rooms available)",
        revision="policy revision in force", direct="single-leg itinerary",
        proposed="the planner proposed this offer",
    ),
    "Record": dict(
        version="booking version", party="number of passengers", kind="action kind",
        credit="amount actually posted or attempted", intent="the case intent", id="offer id or action kind",
        fee="rebooking fee", operation="operation id", finalized="the provider finalized the effect",
        unique="exactly one effect exists for the operation",
        original="paid to the passenger's original payment method",
        settlement="the action is a refund or compensation",
        posted="a ledger entry is posted", traced="the posted ledger entry carries a bank trace reference",
        revision="policy revision in force",
    ),
}


def contract_fields():
    sys.path.insert(0, str(HERE))
    from bench.arms.native import contract

    records = contract()["records"]
    lines = []
    for name in ("Request", "Offer", "Record"):
        lines.append(f"  {name}:")
        for k, v in records[name].items():
            lines.append(f"    {k} {v}: {FIELDS[name][k]}")
    return "\n".join(lines)


class Author:
    def __init__(self, budget):
        self.key = os.environ["ANTHROPIC_API_KEY"]
        self.remaining = budget
        self.spent = 0.0

    def call(self, system, messages):
        # Reserve the worst case before sending.
        reserve = (len(json.dumps(messages)) * PRICE_IN + 16000 * PRICE_OUT) / 1e6
        if self.remaining < reserve:
            raise SystemExit(f"Authoring budget exhausted after ${self.spent:.2f}")
        body = json.dumps(
            dict(model=MODEL, max_tokens=16000, system=system, messages=messages)
        ).encode()
        request = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-api-key": self.key,
                "anthropic-version": "2023-06-01",
            },
        )
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=600) as response:
                    answer = json.load(response)
                break
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 529) or attempt == 3:
                    raise
                time.sleep(5 * (attempt + 1))
        usage = answer["usage"]
        cost = (usage["input_tokens"] * PRICE_IN + usage["output_tokens"] * PRICE_OUT) / 1e6
        self.spent += cost
        self.remaining -= cost
        if answer.get("stop_reason") not in ("end_turn", "stop_sequence"):
            return "", cost, answer.get("stop_reason")
        text = "".join(b.get("text", "") for b in answer["content"] if b["type"] == "text").strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0]
        return text.strip() + "\n", cost, answer.get("stop_reason")


def build_error(kind, text):
    if kind == "python":
        try:
            compile(text, "python_arm.py", "exec")
        except SyntaxError as exc:
            return f"SyntaxError: {exc}"
        return None
    if kind == "yodel":
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            shutil.copytree(HERE / "bench", root / "bench", ignore=shutil.ignore_patterns("__pycache__"))
            (root / "bench/arms/airline.yodel").write_text(text)
            proc = subprocess.run(
                [sys.executable, "-E", "-s", "-c", "from bench.arms.native import Core; Core().close()"],
                cwd=root, env=dict(YODEL_CORE=CORE, PATH=os.environ.get("PATH", "")),
                capture_output=True, text=True, timeout=60,
            )
            if proc.returncode:
                return (proc.stderr.strip().splitlines() or ["build failed"])[-1]
    return None


RUNNER = r'''
import asyncio, json, sys, tempfile
from pathlib import Path
from bench.simulate import run
from bench.world import generate
from bench.evaluator import score
arm_name, revision, seeds = sys.argv[1], int(sys.argv[2]), json.loads(sys.argv[3])
rows = []
for seed in seeds:
    world = generate(seed, "smoke", revision)
    with tempfile.TemporaryDirectory() as d:
        if arm_name == "python":
            from bench.arms.python_arm import PythonArm as Arm
        else:
            from bench.arms.yodel_arm import YodelArm as Arm
        arm = Arm(Path(d))
        try:
            card = score(world, asyncio.run(run(world, arm)))
        finally:
            arm.close()
    rows += [[o["key"], o["verified"], o["status"], o["flags"]] for o in card["outcomes"]]
print(json.dumps(rows))
'''


def outcomes(kind, text, revision):
    """Controlled outcomes for an artifact at a revision; None text means the reference."""
    with tempfile.TemporaryDirectory() as root:
        root = Path(root)
        shutil.copytree(HERE / "bench", root / "bench", ignore=shutil.ignore_patterns("__pycache__"))
        if text is not None:
            target = "airline.yodel" if kind == "yodel" else "python_arm.py"
            (root / "bench/arms" / target).write_text(text)
        (root / "runner.py").write_text(RUNNER)
        try:
            proc = subprocess.run(
                [sys.executable, "-E", "-s", "runner.py", kind, str(revision), json.dumps(SEEDS)],
                cwd=root, env=dict(YODEL_CORE=CORE, PATH=os.environ.get("PATH", "")),
                capture_output=True, text=True, timeout=600,
            )
        except subprocess.TimeoutExpired:
            return None
        if proc.returncode:
            return None
        return json.loads(proc.stdout)


def compare(rows, reference):
    if rows is None:
        return dict(ran=False)
    differ = sum(a != b for a, b in zip(rows, reference))
    return dict(
        ran=True,
        regressions=differ,
        verified=sum(r[1] for r in rows),
        reference_verified=sum(r[1] for r in reference),
        harmed=sum(bool(set(r[3]) & set(HARM)) for r in rows),
        worker_errors=sum("worker_error" in r[3] for r in rows),
    )


def chain(kind, start, author, note):
    system = (
        "You maintain one file in an airline disruption system. Apply the requested policy change "
        "and return the complete updated file only, with no commentary and no Markdown fences."
    )
    current = start
    steps = []
    for revision, change in CHANGES.items():
        prompt = (
            f"{note}\n\nCurrent file:\n\n{current}\n\nChange to apply (policy revision {revision}):\n{change}\n\n"
            "All earlier changes are already in the file. Return the complete updated file."
        )
        messages = [dict(role="user", content=prompt)]
        text, cost, stop = author.call(system, messages)
        error = build_error(kind, text) if text else f"stop_reason {stop}"
        repaired = False
        if error:
            messages += [
                dict(role="assistant", content=text or "(no output)"),
                dict(role="user", content=f"The build failed:\n{error}\n\nReturn the corrected complete file only."),
            ]
            text, extra, stop = author.call(system, messages)
            cost += extra
            error = build_error(kind, text) if text else f"stop_reason {stop}"
            repaired = True
        steps.append(dict(revision=revision, text=text, build_error=error, repaired=repaired, usd=cost))
        print(f"  {kind} rev {revision}: build {'ok' if not error else error[:80]}"
              f"{' after repair' if repaired else ''}  ${cost:.3f}  total ${author.spent:.2f}", flush=True)
        if text and not error:
            current = text
    return steps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--rev0", type=Path, default=HERE / "authoring_rev0", help="Folder with revision-0 artifacts"
    )
    parser.add_argument("--chains", type=int, default=3)
    parser.add_argument("--budget-usd", type=float, default=10)
    parser.add_argument("--kinds", default="yodel,python,prose")
    args = parser.parse_args()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("Missing ANTHROPIC_API_KEY")
    args.out.mkdir(parents=True)
    author = Author(args.budget_usd)
    starts = dict(
        yodel=((args.rev0 / "airline.yodel").read_text(), YODEL_NOTE + contract_fields()),
        python=((args.rev0 / "python_arm.py").read_text(), PYTHON_NOTE),
        prose=((args.rev0 / "policy.md").read_text(), PROSE_NOTE),
    )
    starts = {k: v for k, v in starts.items() if k in args.kinds.split(",")}
    references = {
        kind: {r: outcomes(kind, None, r) for r in CHANGES} for kind in ("yodel", "python") if kind in starts
    }
    results = []
    for kind, (start, note) in starts.items():
        for n in range(args.chains if kind != "prose" else 1):
            print(f"{kind} chain {n}", flush=True)
            steps = chain(kind, start, author, note)
            for step in steps:
                if kind != "prose" and not step["build_error"]:
                    step.update(compare(outcomes(kind, step["text"], step["revision"]), references[kind][step["revision"]]))
                (args.out / f"{kind}-{n}-rev{step['revision']}.txt").write_text(step["text"] or "")
                results.append(dict(kind=kind, chain=n, **{k: v for k, v in step.items() if k != "text"}))
            (args.out / "authoring.json").write_text(json.dumps(results, indent=2) + "\n")
    print(f"Authoring spend ${author.spent:.2f}")


if __name__ == "__main__":
    main()
