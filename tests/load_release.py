"""Real-time qualification on disposable PostgreSQL and isolated providers only."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
from contextlib import closing
from time import perf_counter_ns, sleep
import resource
import sys

from host import store
from host.runtime import Runtime
from host.gateway import Gateway
from host.policy import require
from host.sandbox import sandbox, credential
from gateway_cases import command, crash, CTX
from load_gateway import distribution
from yodel.replay import write

SECOND = 10**9


def gateway(lab):
    ep = lab.endpoints
    return Gateway(lab.dep, ep.gateway, ep.reader, ep.evidence)


def prepare(lab, g, key, *, business=None):
    item = lab.publish(key, business=business)
    p = g.submit(credential(lab.dep), command(key), 0)
    require(p["phase"] == "REVIEWED" and not p["roles"], "CONTROL")
    return item["claims"][0], dict(
        id=key + ".reserve", operation=p["operation"], expected=1
    )


def mixed(root, config, seconds):
    interval = SECOND // config["rate"]
    tenants = config["tenants"]
    with sandbox(tenants) as labs:

        def driver(i):
            lab = labs[i]
            rt = Runtime(lab)
            actor = credential(lab.dep)
            worker = credential(lab.dep, role="Gateway")
            durations = []
            end_to_end = []
            lag = []
            kinds = Counter()
            growth = []
            with (
                closing(gateway(lab)) as g,
                closing(gateway(lab)) as rival,
                ThreadPoolExecutor(2) as pool,
            ):
                # Warm connections and prepare one known operation for scoped reads.
                _, probe = prepare(lab, g, "probe")
                g.inspect(actor, probe["operation"], 1)
                for n in range(seconds * config["rate"] // tenants):
                    key = f"work{n}"
                    due = start + (n * tenants + i) * interval
                    sleep(max(0, due - perf_counter_ns()) / SECOND)
                    before = perf_counter_ns()
                    lag.append(max(0, before - due))
                    kind = (n + i) % 10
                    if kind < 6:
                        require(
                            g.inspect(actor, probe["operation"], 1)["phase"]
                            == "REVIEWED",
                            "READ",
                        )
                        kinds["reads"] += 1
                    elif kind < 8:
                        ref = rt.start(key, "BUY03", "approve")
                        require(rt.advance(ref) == "ACTIVE", "WAKE")
                        rt.control(key, actor, "pause", 1)
                        require(rt.signal(key, actor, "wake", "progress", 0), "SIGNAL")
                        rt.control(key, actor, "resume", 3)
                        rt.control(key, actor, "terminate", 4)
                        kinds["wakes"] += 1
                    elif kind == 8:
                        a, b = [
                            prepare(lab, g, key + suffix, business=key)[1]
                            for suffix in ("a", "b")
                        ]
                        results = [
                            f.result()
                            for f in [
                                pool.submit(h.enforce, actor, c, 1)
                                for h, c in [(g, a), (rival, b)]
                            ]
                        ]
                        require(
                            sorted(r.get("phase", r.get("refused")) for r in results)
                            == ["CLAIM_CONFLICT", "RESERVED"],
                            "CLAIM",
                        )
                        winner = next(
                            r for r in results if r.get("phase") == "RESERVED"
                        )
                        require(
                            g.invalidate(actor, winner["operation"], 2)["phase"]
                            == "RELEASED",
                            "RELEASE",
                        )
                        kinds["claims"] += 1
                    else:
                        _, c = prepare(lab, g, key)
                        require(
                            g.enforce(actor, c, 1)["phase"] == "RESERVED", "RESERVE"
                        )
                        require(
                            g.dispatch(worker, c["operation"], 2)["phase"]
                            == "VERIFIED",
                            "MUTATION",
                        )
                        kinds["mutations"] += 1
                    end = perf_counter_ns()
                    durations.append(end - before)
                    end_to_end.append(end - due)
                    if n % 150 == 0:
                        growth.append(
                            dict(
                                offset=n,
                                lagNs=lag[-1],
                                peakKiB=resource.getrusage(
                                    resource.RUSAGE_SELF
                                ).ru_maxrss
                                // (1024 if sys.platform == "darwin" else 1),
                            )
                        )
                persisted = store.one(
                    g.db, "SELECT count(*) n FROM checkpoints WHERE seq=1"
                )["n"]
                require(persisted == kinds["wakes"], "LOST_WAKE")
                verified = store.one(
                    g.db, "SELECT count(*) n FROM operations WHERE phase='VERIFIED'"
                )["n"]
                require(verified == kinds["mutations"], "LOST_EFFECT")
            return dict(
                local=durations,
                overall=end_to_end,
                lag=lag,
                growth=growth,
                kinds=kinds,
                end=end,
            )

        start = perf_counter_ns() + SECOND
        with ThreadPoolExecutor(tenants) as pool:
            reports = list(pool.map(driver, range(tenants)))
        elapsed = max(r["end"] for r in reports) - start
        kinds = sum((r["kinds"] for r in reports), Counter())
        stats = {
            k: distribution([d for r in reports for d in r[k]], elapsed)
            for k in ("local", "overall", "lag")
        }
        queue = max(max(r["lag"]) for r in reports) // interval
        for n, r in enumerate(reports):
            write(root / f"tenant-{n}.json", r)
        summary = {
            k: {a: b for a, b in v.items() if a != "samplesNs"}
            for k, v in stats.items()
        }
        write(
            root / "summary.json",
            dict(
                summary, kinds=kinds, expectedRefusals=kinds["claims"], queueDepth=queue
            ),
        )
        require(
            sum(kinds.values()) == config["rate"] * seconds
            and all(
                kinds[name] * 10 == factor * sum(kinds.values())
                for name, factor in zip(
                    ("reads", "wakes", "claims", "mutations"), (6, 2, 1, 1)
                )
            ),
            "MIX",
        )
        require(
            stats["local"]["p95Us"] <= 1000 * config["p95Ms"]
            and stats["local"]["p99Us"] <= 1000 * config["p99Ms"]
            and elapsed <= seconds * SECOND + SECOND,
            "MIX_TARGET",
        )
        return summary


def measure_reads(lab, probe, count, interval):
    # Give the unaffected tenant an independent interpreter and login.
    with closing(gateway(lab)) as control:
        samples = []
        actor = credential(lab.dep)
        for i in range(count):
            before = perf_counter_ns()
            require(
                control.inspect(actor, probe, 1)["phase"] == "REVIEWED", "ISOLATION"
            )
            samples.append(perf_counter_ns() - before)
            sleep(interval)
        return samples


def outage(root, cfg):
    with sandbox(10) as labs:
        blocked, *others, healthy = labs
        with closing(gateway(blocked)) as g, closing(gateway(healthy)) as control:
            claim, c = prepare(blocked, g, "outage")
            require(
                g.enforce(credential(blocked.dep), c, 1)["phase"] == "RESERVED",
                "RESERVE",
            )
            # Drop the acknowledgement and keep lookups unavailable until restoration.
            blocked.endpoints.fixture.request("fault", name="drop", claim=claim)
            worker = credential(blocked.dep, role="Gateway")
            require(
                g.dispatch(worker, c["operation"], 2)["phase"] == "OUTCOME_UNKNOWN",
                "OUTAGE",
            )
            blocked.endpoints.fixture.request("fault", name="miss", claim=claim)
            require(
                g.recover(worker, c["operation"], 62)["phase"] == "OUTCOME_UNKNOWN",
                "HOLD",
            )
            _, probe = prepare(healthy, control, "steady")

            def accept(i):
                lab = blocked if i < cfg["burst"] else others[i % len(others)]
                r = Runtime(lab)
                return lab, r.start(f"wake{i}", "BUY03", "approve")

            def cancel(i):
                r = Runtime(blocked)
                key = f"cancel{i}"
                r.start(key, "DIN01", "base")
                t = perf_counter_ns()
                r.control(key, credential(blocked.dep), "terminate", 0)
                return perf_counter_ns() - t

            # Reserve capacity for cancellation and healthy-tenant traffic.
            with (
                ThreadPoolExecutor(3) as pool,
                ThreadPoolExecutor(1) as reserved,
                ProcessPoolExecutor(1, mp_context=CTX) as isolated,
            ):
                interval = 0.01 if cfg["seconds"] < 10 else 0.1
                normal = isolated.submit(
                    measure_reads, healthy, probe["operation"], 100, interval
                ).result()
                start = perf_counter_ns()
                steady = isolated.submit(
                    measure_reads,
                    healthy,
                    probe["operation"],
                    int(cfg["seconds"] / interval),
                    interval,
                )
                tasks = [pool.submit(accept, i) for i in range(cfg["wakes"])]
                cancels = [reserved.submit(cancel, i) for i in range(cfg["cancel"])]
                samples = steady.result()
                pending = [t.result() for t in tasks]
                elapsed = perf_counter_ns() - start
                restored = perf_counter_ns()
                blocked.endpoints.fixture.request("fault", name="clear", claim=claim)
                require(
                    g.recover(worker, c["operation"], 362)["phase"] == "VERIFIED",
                    "RECOVERY",
                )

                def drain(pair):
                    lab, ref = pair
                    # Replace the polling worker, preserving the pinned build.
                    require(Runtime(lab).advance(ref) == "ACTIVE", "DRAIN")

                with ThreadPoolExecutor(8) as drainers:
                    list(drainers.map(drain, pending))
                duration = perf_counter_ns() - restored
            normal_stats = distribution(normal, sum(normal))
            active = distribution(samples, elapsed)
            cancellation = distribution([t.result() for t in cancels], elapsed)
            require(len(blocked.history()["calls"]) == 1, "DUPLICATE")
            write(
                root / "outage.json",
                dict(
                    normal=normal_stats,
                    active=active,
                    cancel=cancellation,
                    drainNs=duration,
                    wakes=len(pending),
                    history=blocked.history(),
                ),
            )
            require(
                cancellation["p99Us"] <= cfg["cancelP99Ms"] * 1000
                and active["p95Us"] <= cfg["unaffectedRatio"] * normal_stats["p95Us"]
                and duration <= cfg["drainSeconds"] * SECOND,
                "OUTAGE_TARGET",
            )


def recovery(root, cfg):
    for point, expected, calls in [
        ("BeforeAdmissionConversion", "VERIFIED", 1),
        ("AfterAdmissionCommit", "NO_EFFECT", 0),
        ("BeforeHandoffCommit", "NO_EFFECT", 0),
        ("AfterHandoffCommit", "OUTCOME_UNKNOWN", 0),
        ("AfterProviderAcceptance", "VERIFIED", 1),
        ("BeforeLossObservationCommit", "VERIFIED", 1),
        ("BeforeSettlement", "VERIFIED", 1),
        ("AfterSettlementConversion", "VERIFIED", 1),
    ]:
        with sandbox(1) as labs, closing(gateway(labs[0])) as g:
            lab = labs[0]
            ep = lab.endpoints
            worker = credential(lab.dep, role="Gateway")
            samples = []
            operations = set()
            for n in range(cfg["repetitions"]):
                claim, c = prepare(lab, g, f"recover{n}")
                op = c["operation"]
                operations.add(op)
                require(
                    g.enforce(credential(lab.dep), c, 1)["phase"] == "RESERVED",
                    "RESERVE",
                )
                if "Loss" in point:
                    ep.fixture.request("fault", name="drop", claim=claim)
                process = CTX.Process(
                    target=crash,
                    args=(
                        lab.dep,
                        ep.gateway,
                        ep.reader,
                        ep.evidence,
                        point,
                        "dispatch",
                        op,
                    ),
                )
                process.start()
                process.join(20)
                if process.is_alive():
                    process.kill()
                    process.join()
                require(process.exitcode == 91, "CRASH")
                g.db.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                    (lab.dep.tenant + ":dispatch:" + op,),
                )
                ep.fixture.request("fault", name="clear", claim=claim)
                start = perf_counter_ns()
                require(g.dispatch(worker, op, 5)["phase"] == expected, "RESTART")
                if expected == "OUTCOME_UNKNOWN":
                    row = store.one(g.db, "SELECT * FROM operations WHERE id=%s", (op,))
                    require(
                        row["owner"]
                        and row["fence"] > 0
                        and row["next_review"]
                        and row["escalation"],
                        "UNASSIGNED",
                    )
                samples.append(perf_counter_ns() - start)
            history = lab.history()
            require(
                len(history["calls"]) == len(history["effects"]) == calls * len(samples)
                and all(
                    {r["operation"] for r in history[key]}
                    == (operations if calls else set())
                    for key in ("calls", "effects")
                ),
                "DRIFT",
            )
            stats = distribution(samples, sum(samples))
            write(
                root / (point + ".json"), dict(stats, phase=expected, history=history)
            )
            require(stats["p95Us"] <= cfg["p95Seconds"] * 10**6, "RECOVERY_TARGET")


TASKS = ("load-smoke", "load-test", "soak-test")


def run(root, targets, task="release"):
    require(task in (*TASKS, "release"), "LOAD_TASK")
    quick = task == "load-smoke"
    outcomes = {}

    def measure(name, fn, *args):
        print("Measuring", name, flush=True)
        try:
            fn(*args)
            outcomes[name] = "passed"
        except Exception as exc:
            import traceback

            traceback.print_exc()
            outcomes[name] = type(exc).__name__
        write(
            root / "measurements.json",
            dict(task=task, diagnostic=task != "release", outcomes=outcomes),
        )

    if task != "soak-test":
        measure(
            "outage",
            outage,
            root,
            dict(targets["outage"], seconds=1, wakes=30, burst=10, cancel=5)
            if quick
            else targets["outage"],
        )
        measure(
            "recovery",
            recovery,
            root,
            dict(targets["recovery"], repetitions=1) if quick else targets["recovery"],
        )
        for i in range(1 if quick else targets["trials"]):
            name = f"trial-{i}"
            measure(
                name,
                mixed,
                root / name,
                targets["mixed"],
                4 if quick else targets["mixed"]["seconds"],
            )
    if task in {"soak-test", "release"}:
        measure("soak", mixed, root / "soak", targets["mixed"], targets["soakSeconds"])
    require(all(v == "passed" for v in outcomes.values()), "LOAD")


if __name__ == "__main__":
    import argparse
    import yodel as y

    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=TASKS)
    task = parser.parse_args().task
    run(
        y.ROOT / "artifacts/diagnostic" / task,
        y.decode(y.read(y.ROOT / "ops", "targets.json")),
        task,
    )
