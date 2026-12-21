"""Real process crashes against the durable gateway on a disposable PostgreSQL.

Part A repeats the release harness's named crash points (`os._exit` at each dispatch
boundary). Part B sends SIGKILL to a dispatching worker at a random moment, then
restarts dispatch, dispatches a second time to probe idempotency, and checks the
provider's own record: at most one call and one effect per operation, and every
operation either verified with exactly one effect or left with an owner and
escalation for review.

Run from the repository root:
    PYTHONPATH=python .venv/bin/python benchmarks/durability/kill_random.py --out artifacts/durability
"""

import argparse
import json
import os
import random
import signal
import sys
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "python")]

from host import store  # noqa: E402
from host.policy import require  # noqa: E402
from host.sandbox import credential, sandbox  # noqa: E402
from gateway_cases import CTX  # noqa: E402
from host.gateway import Gateway  # noqa: E402
from load_release import gateway, prepare, recovery  # noqa: E402


def traced(dep, gw, reader, evidence, op, trace):
    """Dispatch normally, appending each boundary event to a file as it is reached."""
    fd = os.open(trace, os.O_WRONLY | os.O_CREAT | os.O_APPEND)

    def hook(event):
        os.write(fd, (event + "\n").encode())

    g = Gateway(dep, gw, reader, evidence, hook)
    g.dispatch(credential(dep, role="Gateway", actor="adapter"), op, 3)
    os.write(fd, b"Returned\n")


def timed_dispatch(lab, g, n, folder):
    """Measure an uninterrupted dispatch so kills land inside its window."""
    samples = []
    for i in range(n):
        _, c = prepare(lab, g, f"probe{i}")
        g.enforce(credential(lab.dep), c, 1)
        start = time.perf_counter()
        process = CTX.Process(
            target=traced,
            args=(lab.dep, *endpoints(lab), c["operation"], str(folder / f"probe{i}.trace")),
        )
        process.start()
        process.join(30)
        samples.append(time.perf_counter() - start)
    return sorted(samples)[len(samples) // 2]


def endpoints(lab):
    ep = lab.endpoints
    return ep.gateway, ep.reader, ep.evidence


def random_kills(count, seed, folder):
    rng = random.Random(seed)
    rows = []
    folder.mkdir()
    with sandbox(1) as labs, closing(gateway(labs[0])) as g:
        lab = labs[0]
        worker = credential(lab.dep, role="Gateway")
        window = timed_dispatch(lab, g, 5, folder)
        for n in range(count):
            _, c = prepare(lab, g, f"kill{n}")
            op = c["operation"]
            require(g.enforce(credential(lab.dep), c, 1)["phase"] == "RESERVED", "RESERVE")
            trace = folder / f"kill{n}.trace"
            process = CTX.Process(
                target=traced, args=(lab.dep, *endpoints(lab), op, str(trace))
            )
            # Wait for a random number of boundaries, then kill within the next gap.
            wait_for = rng.randrange(0, 8)
            delay = rng.uniform(0, 0.02)
            process.start()
            deadline = time.perf_counter() + 30
            while process.is_alive() and time.perf_counter() < deadline:
                seen = len(trace.read_text().split()) if trace.exists() else 0
                if seen >= wait_for:
                    break
                time.sleep(0.0005)
            time.sleep(delay)
            killed = process.is_alive()
            if killed:
                os.kill(process.pid, signal.SIGKILL)
            process.join(30)
            # Wait until PostgreSQL has released the dead session's locks.
            g.db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (lab.dep.tenant + ":dispatch:" + op,),
            )
            first = g.dispatch(worker, op, 5)["phase"]
            second = g.dispatch(worker, op, 5)["phase"]
            row = store.one(g.db, "SELECT * FROM operations WHERE id=%s", (op,))
            reached = trace.read_text().split() if trace.exists() else []
            rows.append(
                dict(
                    op=op,
                    last_boundary=reached[-1] if reached else "before dispatch",
                    waited_for=wait_for,
                    delay_ms=round(delay * 1000, 1),
                    killed=killed,
                    exit=process.exitcode,
                    restart=first,
                    again=second,
                    assigned=bool(
                        row["owner"] and row["fence"] > 0 and row["next_review"] and row["escalation"]
                    ),
                )
            )
        history = lab.history()
    calls = Counter(r["operation"] for r in history["calls"])
    effects = Counter(r["operation"] for r in history["effects"])
    for r in rows:
        r["calls"], r["effects"] = calls[r["op"]], effects[r["op"]]
        r["ok"] = (
            r["calls"] <= 1
            and r["effects"] <= 1
            and r["again"] == r["restart"]
            and (
                (r["restart"] == "VERIFIED" and r["effects"] == 1)
                or (r["restart"] == "NO_EFFECT" and r["effects"] == 0)
                or (r["restart"] == "OUTCOME_UNKNOWN" and r["assigned"])
            )
        )
    return dict(window_ms=round(window * 1000, 1), rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--kills", type=int, default=200)
    parser.add_argument("--repetitions", type=int, default=20, help="Per named crash point")
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    named = "passed"
    try:
        recovery(args.out, dict(repetitions=args.repetitions, p95Seconds=60))
    except Exception as exc:  # report, then continue with random kills
        named = f"{type(exc).__name__}: {exc}"
    result = random_kills(args.kills, args.seed, args.out / "traces")
    rows = result["rows"]
    summary = dict(
        named_points=named,
        named_repetitions=args.repetitions,
        kills=len(rows),
        killed_mid_dispatch=sum(r["killed"] for r in rows),
        dispatch_window_ms=result["window_ms"],
        restart_phases=dict(Counter(r["restart"] for r in rows)),
        killed_restart_phases=dict(Counter(r["restart"] for r in rows if r["killed"])),
        killed_after_boundary=dict(Counter(r["last_boundary"] for r in rows if r["killed"])),
        duplicate_calls=sum(r["calls"] > 1 for r in rows),
        duplicate_effects=sum(r["effects"] > 1 for r in rows),
        violations=[r for r in rows if not r["ok"]],
    )
    (args.out / "random_kills.json").write_text(json.dumps(dict(summary, rows=rows), indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
