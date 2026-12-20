"""Catalog fan-out and accepted-response burst. Excludes human wait and broker latency."""

from concurrent.futures import ThreadPoolExecutor
from time import perf_counter_ns
from host import store
from host.catalog import Catalog
from host.policy import require
from host.sandbox import sandbox, credential
from host.runtime import Runtime
from catalog_cases import change
from load_gateway import distribution
from yodel.replay import write


def fanout(root):
    with sandbox(10) as labs:
        for lab in labs:
            with store.connect(lab.dep.url) as db:
                db.execute("""INSERT INTO interests(root,revision,entity,subject,dependencies,mode,baseline,
                    assessed,highest,captured,confirmed)
                    SELECT 'r'||n,1,CASE WHEN n<=100 THEN 'shared' ELSE 'other'||n END,
                    true,ARRAY['available'],'continuous',41,41,41,0,true FROM generate_series(1,1000) n""")
                db.execute("SET enable_seqscan=off")
                plan = db.execute(
                    "EXPLAIN SELECT root FROM interests WHERE tenant=current_user AND entity='shared' AND NOT retired"
                ).fetchall()
                require("reverse_interest" in str(plan), "REVERSE_INDEX")

        def run(lab):
            with store.connect(lab.dep.url) as db:
                cat = Catalog(lab.dep, db)
                cat.append(change(lab.dep, "shared", 42, fields=["color"]))
                samples = []
                seen = set()
                while rows := cat.drain(25):
                    samples.extend([perf_counter_ns() - start] * len(rows))
                    for r in rows:
                        require(r["result"] == "UNCHANGED", "WAKE")
                        seen.add(r["root"])
                require(seen == {f"r{i}" for i in range(1, 101)}, "FANOUT")
                return samples

        start = perf_counter_ns()
        with ThreadPoolExecutor(10) as pool:
            data = distribution(
                [n for group in pool.map(run, labs) for n in group],
                perf_counter_ns() - start,
            )
        write(root / "fanout.json", dict(data, plan=plan, claims=10000, tenants=10))
        require(
            data["count"] == 1000
            and data["p95Us"] <= 5000000
            and data["elapsedNs"] <= 30000000000,
            "FANOUT_TARGET",
        )


def burst(root):
    with sandbox(1) as labs:
        lab = labs[0]
        runtime = Runtime(lab)
        runtime.start("waiting", "BUY03", "approve")
        while runtime.inspect("waiting", credential(lab.dep))["wake"] != "answer":
            runtime.advance(runtime.pending("waiting"))
        # Identical waiting states, separate roots. No submission runs in this cohort.
        with store.connect(lab.dep.url) as db, store.transaction(db):
            db.execute("""INSERT INTO runs(id,principal,agent,manifest,state)
              SELECT 'r'||n,principal,agent,manifest,state FROM runs CROSS JOIN generate_series(1,999) n
              WHERE id='waiting'""")
            refs = [
                runtime.enqueue(db, "r" + str(i), 0, 1, "step") for i in range(1, 1000)
            ]

        def wake(ref):
            require(Runtime(lab).advance(ref) == "ACTIVE", "WAKE")
            return perf_counter_ns() - start

        start = perf_counter_ns()
        with ThreadPoolExecutor(10) as pool:
            data = distribution(
                list(pool.map(wake, refs[:100])), perf_counter_ns() - start
            )
        with store.connect(lab.dep.url) as db:
            require(
                store.one(
                    db,
                    "SELECT count(*) n FROM runs WHERE state->'controller'->>'stage'='send'",
                )["n"]
                == 100,
                "BURST",
            )
        write(root / "burst.json", dict(data, waiting=1000))
        require(
            data["p95Us"] <= 2000000 and data["elapsedNs"] <= 30000000000, "WAKE_TARGET"
        )
