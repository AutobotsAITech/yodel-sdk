"""Run the same sealed schedules on Temporal, replay histories with no activities."""

import asyncio
from time import perf_counter_ns
from temporalio.worker import Replayer
from host import store
from host.coordinator import Objective
from host.temporal import Relay, server
from host.runtime import Runtime
from host.sandbox import sandbox, credential
from host.policy import require
from yodel import ROOT, decode, digest
from yodel.registry import fixture
from yodel.simulation import Controller, record
from yodel.oracle import assert_run
from yodel.replay import write
from yodel.simulation import simulate, registry


def normalize(record):
    return [
        dict(
            event=e["event"],
            at=e["at"],
            node=e["node"],
            objective=e["objective"],
            state=e["state"],
            verdict=e["decision"]["verdict"],
            selected=e["selected"],
            commitment=e["commitment"] if e["objective"] == "ACHIEVED" else None,
            counters=e["counters"],
            message=e["message"],
            payment=e.get("payment"),
            nextStep=e["nextStep"],
            corrects=e.get("corrects"),
        )
        for e in record["events"]
    ]


def compare(offline, durable, calls, effects):
    case = offline["case"] + "." + offline["variant"]
    require(
        durable["lock"] == offline["lock"] and durable["program"] == offline["program"],
        case + " lock",
    )
    require(
        durable["variant"] == offline["variant"] and durable["seed"] == offline["seed"],
        case + " variant",
    )
    a, b = normalize(offline), normalize(durable)
    require(len(a) == len(b), case + " checkpoints")
    for i, (left, right) in enumerate(zip(a, b)):
        require(left == right, f"{case} divergence {i}: {left} {right}")
    for kind, rows in [("call", calls), ("accepted", effects)]:
        require(
            sum(x["kind"] == kind for x in offline["adapter"]) == len(rows),
            case + " " + kind,
        )
    require(durable["refs"] == offline["refs"], case + " references")


async def paired(root, seed, only=None, shared=False):
    schedules = [
        (k, v)
        for k, entry in registry().items()
        for v in entry["variants"]
        if not only or k == only
    ]
    plans = {k + "." + v: (k, v, "") for k, v in schedules}
    if shared:
        plans = {}
        rows = decode(fixture(ROOT / "playground", "shared.json"))
        require(set(rows) == {f"SIM0{i}" for i in range(2, 9)}, "SHARED_CASES")
        for case, variants in rows.items():
            if only and only != case:
                continue
            for scenario in variants:
                for k in ["DIN01", "BUY01", "RET01"]:
                    plans[f"{case}.{k}.{scenario}"] = (k, "base", scenario)
    if not plans:
        return {}
    with sandbox(1) as labs:
        lab = labs[0]
        runtime = Runtime(lab)
        token = credential(lab.dep, expires=2000000)
        async with server() as client:
            relay = Relay(lab, client)
            replayer = Replayer(workflows=[Objective])
            active = {}

            async def launch(key, plan):
                k, v, scenario = plan
                await asyncio.to_thread(
                    runtime.start, key, k, v, seed, scenario=scenario
                )
                active[key] = await relay.start(key)

            # A bounded batch keeps PostgreSQL clients below max_connections.
            async def batch(fn, items):
                for i in range(0, len(items), 10):
                    await asyncio.gather(*(fn(*args) for args in items[i : i + 10]))

            await batch(launch, list(plans.items()))

            async def until(key, handle, stop=True):
                while True:
                    view = runtime.inspect(key, token)
                    if stop and key.startswith("SIM02") and view["seq"] == 1:
                        runtime.control(key, token, "pause", 1)
                        kind = "heartbeat" if key.endswith("first") else "progress"
                        runtime.signal(key, token, kind, kind, 0)
                        break
                    if stop and key.startswith("SIM03") and view["wake"] == "send":
                        break
                    if stop and view["wake"] in {
                        "recover",
                        "answer",
                        "update",
                        "proof",
                    }:
                        break
                    if view["status"] == "DONE":
                        await handle.result()
                        break
                    status = await relay.deliver(
                        key,
                        handle,
                        duplicate=view["wake"] == "answer"
                        or (key.startswith("SIM04") and view["wake"] == "send"),
                    )
                    require(status in {"ACTIVE", "DONE"}, key + " " + status)

            async with relay.worker():
                await batch(until, list(active.items()))
            migrations = {}
            for key in active:
                view = runtime.inspect(key, token)
                if view["status"] == "PAUSED":
                    kind = "progress" if key.endswith("first") else "heartbeat"
                    runtime.signal(key, token, kind, kind, 0)
                    require(
                        not runtime.signal(key, token, kind, kind, 0),
                        "DUPLICATE_SIGNAL",
                    )
                    runtime.control(key, token, "resume", 4)
                elif view["status"] == "ACTIVE":
                    start = perf_counter_ns()
                    runtime.migrate(key, "upgrade", "v2", 1)
                    runtime.migrate(key, "upgrade", "v2", 1)
                    if key.startswith("RET"):
                        runtime.migrate(key, "rollback", "v1", 2)
                    migrations[key] = perf_counter_ns() - start
            async with relay.worker():
                await batch(until, [(key, h, False) for key, h in active.items()])
            history = lab.history()
            write(root / "provider.json", history)
            evidence = {}
            with store.connect(lab.dep.url) as db:
                for key, h in active.items():
                    k, v, scenario = plans[key]
                    if shared:
                        entry = registry()[k]
                        c = Controller(entry["name"], entry["variants"][v], seed)
                        c.inject(scenario)
                        if key.startswith("SIM02"):
                            order = ["heartbeat", "progress"]
                            for kind in (
                                order if scenario == "first" else reversed(order)
                            ):
                                c.signal(kind, kind, 0)
                                require(not c.signal(kind, kind, 0), "DUPLICATE")
                        c.run()
                        offline = record(c, k, v, seed, entry)
                    else:
                        offline = simulate(k, v, seed)
                        assert_run(offline)
                    durable = runtime.result(key)
                    claim = digest([lab.dep.tenant, registry()[k]["name"], key])
                    calls = [r for r in history["calls"] if r["claim"] == claim]
                    ops = {r["operation"] for r in calls}
                    effects = [r for r in history["effects"] if r["operation"] in ops]
                    compare(offline, durable, calls, effects)
                    counters = durable["events"][-1]["counters"]
                    accounting = store.one(
                        db,
                        """SELECT count(a.operation) AS admissions,
                        count(*) FILTER(WHERE o.accounting='SETTLED') AS settlements,
                        count(*) FILTER(WHERE o.accounting IN ('HELD','PARTIAL')) AS holds
                        FROM plans p JOIN operations o ON (o.tenant,o.id)=(p.tenant,p.operation)
                        LEFT JOIN attempts a ON (a.tenant,a.operation)=(o.tenant,o.id)
                        WHERE p.tenant=current_user AND p.objective=%s""",
                        (key,),
                    )
                    require(
                        accounting
                        == dict(
                            admissions=counters["admissions"],
                            settlements=counters["settlements"],
                            holds=counters["activeHolds"],
                        ),
                        key + " ledger",
                    )
                    if scenario == "controls":
                        from copy import deepcopy
                        from host.policy import Refused

                        for reason in [
                            "checkpoints",
                            "divergence",
                            "variant",
                            "lock",
                            "accepted",
                        ]:
                            bad = deepcopy(durable)
                            extra = []
                            if reason == "checkpoints":
                                bad["events"].pop()
                            elif reason == "divergence":
                                bad["events"][0]["counters"]["settlements"] += 1
                            elif reason == "accepted":
                                extra = effects
                            else:
                                bad[reason] = "omitted"
                            try:
                                compare(offline, bad, calls, effects + extra)
                            except Refused as err:
                                require(reason in str(err), key + " wrong witness")
                            else:
                                raise AssertionError(key + " missed " + reason)
                    if shared:
                        last = durable["events"][-1]
                        require(
                            len(calls) == int(scenario not in {"revoke", "admitted"}),
                            key + " calls",
                        )
                        require(last["counters"]["activeHolds"] == 0, key + " hold")
                        require(
                            last["objective"]
                            == {
                                "revoke": "PENDING",
                                "admitted": "PENDING",
                                "cancel": "CANCELLED",
                            }.get(scenario, "ACHIEVED"),
                            key + " outcome",
                        )
                        require(
                            last["counters"]["admissions"] == int(scenario != "revoke"),
                            key + " admission",
                        )
                    temporal = await h.fetch_history()
                    await replayer.replay_workflow(temporal)
                    checkpoints = db.execute(
                        "SELECT seq,fence,event,body FROM checkpoints WHERE id=%s ORDER BY seq",
                        (key,),
                    ).fetchall()
                    if key.startswith("SIM02"):
                        require(
                            [
                                x["event"]
                                for x in checkpoints
                                if x["event"] in {"progress", "heartbeat"}
                            ]
                            == list(c.signals),
                            "ORDER",
                        )
                    notices = db.execute(
                        "SELECT body FROM notices WHERE id=%s ORDER BY seq", (key,)
                    ).fetchall()
                    require(
                        [n["body"] for n in notices]
                        == [
                            c["body"]["events"][-1]
                            for c in checkpoints
                            if c["body"].get("events")
                        ],
                        key + " notifications",
                    )
                    mappings = db.execute(
                        "SELECT migration,prior,target,fence,state_digest FROM mappings WHERE id=%s ORDER BY fence",
                        (key,),
                    ).fetchall()
                    write(root / key / "temporal.json", temporal.to_json_dict())
                    write(
                        root / key / "pair.json",
                        dict(
                            scenario=scenario,
                            seed=seed,
                            offline=normalize(offline),
                            durable=normalize(durable),
                            history=checkpoints,
                            operator=runtime.inspect(key, token),
                            mappings=mappings,
                            accounting=accounting,
                            calls=calls,
                            effects=effects,
                        ),
                    )
                    evidence[key] = dict(
                        events=len(temporal.events),
                        migrationNs=migrations.get(key),
                        observations=len(notices),
                    )
            require(lab.history() == history, "REPLAY_DISPATCH")
            write(root / "pairs.json", evidence)
            return evidence
