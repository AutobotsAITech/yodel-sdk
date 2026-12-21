from concurrent.futures import ThreadPoolExecutor
from host import store
from host.catalog import Catalog
from host.runtime import Runtime
from host.policy import Refused, envelope, defaults
from host.sandbox import credential
from yodel.proof import conclude, credits
from yodel.simulation import simulate
from gateway_cases import LabCase


def change(dep, key, version, kind="change", fields=None, successors=None, **attrs):
    record = dict(tenant=dep.tenant, id=key, name=key, authorized=True)
    record.update(attrs)
    return envelope(
        dep.issuer,
        dict(
            source="synthetic",
            tenant=dep.tenant,
            entity=key,
            version=version,
            event=f"{key}.{version}",
            kind=kind,
            fields=fields,
            successors=successors or [],
            record=record,
        ),
    )


def interest(key, version=1, mode="continuous", primary=True):
    return dict(
        entity=key,
        version=version,
        subject=primary,
        dependencies=["available", "recipient", "authorized"],
        mode=mode,
    )


class CatalogCases(LabCase):
    def setUp(self):
        super().setUp()
        self.cat = Catalog(self.dep, self.db)

    def test_E01_E02_E03_E04_A03_ambiguous_names_need_an_authorized_choice(self):
        cat = self.cat
        for key, name, city in [
            ("C-17", "C-17", "Dallas"),
            ("B-9", "Summit", "Dallas"),
            ("B-8", "Summit", "Tucson"),
            ("B-7", "Summit", "Hidden"),
            ("A1", "Alex", "Dallas"),
            ("A2", "Alex", "Tucson"),
        ]:
            cat.append(
                change(
                    self.dep,
                    key,
                    1,
                    "create",
                    name=name,
                    city=city,
                    authorized=city != "Hidden",
                )
            )
        self.assertEqual(cat.lookup(self.token, "listing", "C-17", 0)["chosen"], "C-17")
        self.assertEqual(
            cat.lookup(self.token, "guests", "Alex", 0)["verdict"],
            "NEEDS_CLARIFICATION",
        )
        result = cat.lookup(self.token, "vendor", "Summit", 0)
        self.assertEqual(
            [r["city"] for r in result["candidates"]], ["Tucson", "Dallas"]
        )
        self.assertEqual(result["question"], "Which city?")
        self.assertIsNone(result["chosen"])
        for coverage in ["complete", "partial", "unavailable"]:
            self.assertEqual(
                cat.lookup(self.token, coverage, "missing", 0, coverage)["verdict"],
                "NO_MATCH" if coverage == "complete" else "BLOCKED",
            )
        with self.assertRaises(Refused):
            cat.lookup(self.token, "fake", "Summit", 1, choice="B-7")
        with self.assertRaises(Refused):
            cat.append(change(self.other.dep, "B-7", 2))
        answer = cat.lookup(self.token, "answer", "Summit", 1, choice="B-9")
        self.assertEqual(answer["chosen"], "B-9")
        self.assertEqual(cat.cursor(), 6)
        for invalid in [[], [interest("B-9"), interest("C-17")]]:
            with self.assertRaisesRegex(Refused, "PRIMARY"):
                cat.register("bad", 1, invalid, 6)
        cat.append(change(self.dep, "B-9", 2, authorized=False, name="Summit"))
        with self.assertRaises(Refused):
            cat.lookup(self.token, "stale", "Summit", 2, choice="B-9")
        self.stages.extend(
            self.db.execute("SELECT decision FROM resolutions").fetchall()
        )

    def test_R01_R02_R03_R04_A11_version_gaps_block_readiness_until_replanned(self):
        cat = self.cat
        for k in ["L-17", "L-18"]:
            cat.append(change(self.dep, k, 41, "create", available=True))
        cursor = cat.cursor()
        newest = change(self.dep, "L-17", 43, available=True)
        cat.append(newest)
        for root, key, mode in [
            ("pending", "L-17", "continuous"),
            ("monitor", "L-17", "monitor"),
            ("control", "L-18", "continuous"),
        ]:
            cat.register(root, 1, [interest(key, 41, mode)], cursor)
            self.assertFalse(cat.ready(root, 1))
            Catalog(self.dep, self.db).confirm(root, 1)
        cat.append(newest)
        rows = cat.drain(1) + cat.drain()
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["contiguous"] for r in rows}, {41})
        self.assertFalse(cat.ready("pending", 1))
        self.assertTrue(cat.ready("control", 1))
        cat.append(change(self.dep, "L-17", 42, available=False))
        repairs = cat.drain()
        self.assertEqual(
            {r["root"]: r["result"] for r in repairs},
            {"pending": "REPLAN", "monitor": "VERIFY"},
        )
        self.assertEqual({r["contiguous"] for r in repairs}, {43})
        self.assertFalse(cat.ready("pending", 1))
        cat.append(change(self.dep, "L-18", 42, fields=["color"]))
        self.assertEqual(cat.drain()[0]["result"], "UNCHANGED")
        self.assertTrue(cat.ready("control", 1))
        _, op = self.reserve("control", "market", tracked=["L-18"])
        cat.append(change(self.dep, "L-18", 43, recipient="other", evidence="provided"))
        self.assertEqual(self.g.dispatch(self.gateway, op, 3)["phase"], "RELEASED")
        self.assertFalse(self.lab.history()["calls"])
        self.assertEqual(cat.drain()[0]["result"], "REPLAN")
        self.stages.extend(rows + repairs)

    def test_R05_T3_merged_and_split_records_inherit_exclusions(self):
        cat = self.cat
        cat.append(change(self.dep, "B-9", 1, "create"))
        cat.register("old", 1, [interest("B-9", mode="uncertain")], 1)
        cat.confirm("old", 1)
        self.db.execute("UPDATE interests SET paused=true")
        merged = change(self.dep, "B-9", 2, "merge", successors=["B-91", "possible"])
        cat.append(merged)
        self.assertEqual(cat.drain()[0]["result"], "RECONCILE")
        self.assertTrue(cat.excluded("B-91", 200))
        self.assertTrue(cat.excluded("possible", 200))
        self.db.execute(
            "UPDATE interests SET retired=true,mode='closed',suppression=300"
        )
        cat.append(merged)
        cat.append(change(self.dep, "B-91", 1, "split", successors=["B-92"]))
        self.assertTrue(cat.excluded("B-92", 299))
        self.assertFalse(cat.excluded("B-92", 300))
        self.assertEqual(cat.drain(), [])
        self.assertTrue(store.one(self.db, "SELECT paused FROM interests")["paused"])
        with store.connect(self.other.dep.url) as db:
            self.assertFalse(Catalog(self.other.dep, db).excluded("B-91", 1))

    def test_T5_V04_racing_wakes_return_matches_and_charge_once(self):
        cat = self.cat
        cursor = cat.cursor()
        new = change(self.dep, "new", 1, "create", region="Denver", available=True)
        cat.append(new)
        for key in ["feed", "timer", "cutoff"]:
            cat.wait(
                key,
                1,
                dict(region="Denver", available=True),
                cursor,
                100,
                50,
                "timer" if key == "timer" else "feed",
            )
        cat.append(new)
        for generation in [1, 2]:
            cat.wait(
                "stale", generation, dict(region="Denver"), cursor, 100, 50, "feed"
            )
        self.assertIsNone(cat.wake(self.token, "stale", 1, 50))
        self.assertIsNone(cat.wake(self.token, "timer", 1, 49))

        def race(now):
            with store.connect(self.dep.url) as db:
                return Catalog(self.dep, db).wake(self.token, "feed", 1, now)

        with ThreadPoolExecutor(2) as pool:
            winners = list(filter(None, pool.map(race, [49, 50])))
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0]["matches"], ["new"])
        self.assertEqual(
            cat.wake(self.token, "timer", 1, 50)["outcome"], "NEEDS_APPROVAL"
        )
        self.assertEqual(cat.wake(self.token, "cutoff", 1, 100)["outcome"], "CUTOFF")
        self.assertEqual(
            store.one(self.db, "SELECT sum(charged) n FROM searches")["n"], 2
        )
        self.stages.extend(self.db.execute("SELECT * FROM searches").fetchall())

    def test_V08_A58_second_delivery_is_a_violation_despite_cancellation(self):
        timeline = [
            conclude(["one"], False),
            conclude(["one", "one"], True),
            conclude(["one", "two"], True, stopped="CANCELLED"),
        ]
        self.assertEqual(
            [r["finding"] for r in timeline], ["OBSERVED", "VERIFIED", "VIOLATION"]
        )
        self.assertTrue(timeline[0]["liability"])
        self.assertEqual(timeline[-1]["closure"], "CANCELLED")
        self.assertEqual(
            conclude([], True, benefit=True, ended=True)["business"], "PARTIAL"
        )
        self.assertEqual(
            conclude([], True, negative=True, ended=True)["business"], "VALID_NEGATIVE"
        )
        self.assertEqual(
            conclude([], True, benefit=True, ended=True, alternatives=True)["business"],
            "PENDING",
        )
        self.stages.extend(timeline)
        self.lab.control(dict(defaults(), stops=["consent"]))
        with self.assertRaises(Refused):
            self.cat.lookup(self.token, "blocked", "x", 0)

    def test_RET01_RET02_RET03_RET04_RET05_RET06_RET07_RET08_only_matching_credits_prove_refund(
        self,
    ):
        for case, v in [
            ("RET01", "restart"),
            ("RET05", "lost"),
            ("RET06", "split"),
            ("RET08", "late"),
            ("RET08", "retract"),
        ]:
            runtime = Runtime(self.lab)
            key = case + v
            ref = runtime.start(key, case, v)
            while ref:
                runtime.advance(ref)
                ref = Runtime(self.lab).pending(key)
            events = runtime.result(key)["events"]
            from paired import normalize

            self.assertEqual(
                normalize(dict(events=events)), normalize(simulate(case, v))
            )
            self.assertEqual(
                next(e for e in events if e["event"] == "Delivered")["objective"],
                "PENDING",
            )
            if case == "RET08":
                self.assertIn("corrects", events[-1])
            if case == "RET06":
                self.assertEqual(
                    [e["payment"]["net"] for e in events if "payment" in e],
                    [4000, 8000],
                )
            if case == "RET06":
                self.assertEqual(
                    store.one(
                        self.db,
                        "SELECT count(*) n FROM interests WHERE root=%s AND retired",
                        (key,),
                    )["n"],
                    8,
                )
            self.stages.append(
                runtime.inspect(key, credential(self.dep, expires=2000000))
            )
        self.assertTrue(
            all(
                x["kind"] == "returns"
                and x["fields"] == ["destinationRef", "line", "quantity", "reason"]
                for x in self.lab.history()["calls"]
            )
        )
        e = dict(
            id="Posted",
            transaction="a",
            amount=8000,
            destination="p",
            line="l",
            capture="c",
        )
        self.assertFalse(credits([e], "p", "l", "c")["complete"])
        e["complete"] = True
        self.assertTrue(credits([e], "p", "l", "c")["complete"])
        for events in [[dict(e, capture="wrong")], [e, dict(e, amount=4000)]]:
            self.assertFalse(credits(events, "p", "l", "c")["complete"])
