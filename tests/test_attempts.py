"""The durable side of an agent turn. Needs PostgreSQL, like the other host tests."""

import yodel as y
from host import store
from host.inference import invoke, run
from host.policy import Refused
from host.sandbox import credential
from yodel.models import NotRun
from yodel.sdk import Limits
from gateway_cases import LabCase
from test_turn import MODEL, PAGE, PROMPT, TEXT, Script, agent, bind, exports, finish


def registered(binding, tenant):
    """A sandbox deployment that pins this binding for the agent's profile."""
    descriptor = dict(
        scope=tenant,
        version="1",
        identity="script",
        digest=binding.digest,
        environment="sandbox",
    )
    registry = y.Registry(tenant, {"model.extraction": y.digest(descriptor)})
    registry.model("extraction", descriptor, binding)
    return registry


class Attempts(LabCase):
    def turn(self, key, script, **more):
        spec = agent().spec(("pages",))
        return run(
            self.dep,
            credential(self.dep, agent=spec.id),
            key,
            "extract",
            0,
            **dict(
                spec=spec,
                registry=registered(bind(script, "small", "large"), self.dep.tenant),
                revision="1",
                current=lambda: "1",
                budget=(20_000, 100),
                instructions=TEXT,
                prompt=PROMPT,
                view=dict(pages=["page1"]),
                evidence=dict(page1=PAGE),
                exports=exports(),
                bundle=MODEL,
            )
            | more,
        )

    def rows(self, key):
        return self.db.execute(
            """SELECT invocation,i.tokens reserved,i.micros held,disposition,r.tokens,r.micros,r.cents
            FROM invocations i LEFT JOIN replies r USING(tenant,objective,invocation)
            WHERE objective=%s ORDER BY invocation""",
            (key,),
        ).fetchall()

    def test_a_repair_is_its_own_attempt_and_coming_back_asks_nothing(self):
        script = Script(None, finish())
        first = self.turn("A", script)
        self.assertEqual(first.status, "finished")
        self.assertEqual(self.turn("A", script), first)
        self.assertEqual(len(script.asked), 2)
        self.assertEqual(
            [(r["invocation"], r["disposition"], r["micros"]) for r in self.rows("A")],
            [("extract", "INVALID", 350), ("extract.2", "Finish", 350)],
        )
        with self.assertRaisesRegex(Refused, "ID_REUSE"):
            self.turn("A", script, context="another brief")

    def test_an_unknown_outcome_keeps_its_reservation_for_the_whole_objective(self):
        script = Script(TimeoutError(), finish())
        self.assertEqual(self.turn("B", script).status, "escalate")
        self.assertEqual(self.turn("B", script).attempts[0].reason, "UNRESOLVED")
        self.assertEqual(len(script.asked), 1)
        (row,) = self.rows("B")
        self.assertEqual((row["held"], row["disposition"]), (39_600, None))
        # 8,000 tokens are still held, so 15,999 aren't enough for one more turn.
        spec = agent().spec(("pages",))
        more = dict(token=credential(self.dep, agent=spec.id), node="again")
        self.assertEqual(self.other_node("B", more, (15_999, 100)).status, "escalate")
        self.assertEqual(self.other_node("B", more, (16_000, 7)).status, "escalate")
        self.assertEqual(self.other_node("B", more, (16_000, 8)).status, "finished")

    def other_node(self, key, more, budget):
        return run(
            self.dep,
            more["token"],
            key,
            more["node"],
            0,
            spec=agent().spec(("pages",)),
            registry=registered(bind(Script(finish()), "small"), self.dep.tenant),
            revision="1",
            current=lambda: "1",
            budget=budget,
            instructions=TEXT,
            prompt=PROMPT,
            view=dict(pages=["page1"]),
            evidence=dict(page1=PAGE),
            exports=exports(),
            bundle=MODEL,
        )

    def test_a_refused_request_releases_its_reservation_and_falls_back(self):
        script = Script(NotRun("429"), finish())
        self.assertEqual(self.turn("C", script).status, "finished")
        self.assertEqual([m for m, _ in script.asked], ["small", "large"])
        first, second = self.rows("C")
        self.assertEqual((first["disposition"], first["micros"]), ("NOT_RUN", 0))
        self.assertEqual((second["disposition"], second["cents"]), ("Finish", 1))

    def test_a_change_during_the_request_is_charged_and_its_reply_dropped(self):
        answers = iter(["1", "2", "2"])
        result = self.turn("D", Script(finish()), current=lambda: next(answers))
        self.assertEqual((result.status, result.reply), ("stale", {}))
        (row,) = self.rows("D")
        self.assertEqual((row["disposition"], row["micros"]), ("STALE", 350))

    def test_only_the_agent_itself_may_run_its_turn(self):
        with self.assertRaisesRegex(Refused, "PROJECTION"):
            run(
                self.dep,
                credential(self.dep, agent="Other"),
                "E",
                "extract",
                0,
                spec=agent().spec(("pages",)),
                registry=registered(bind(Script(finish())), self.dep.tenant),
                revision="1",
                current=lambda: "1",
                budget=(8000, 100),
            )
        self.assertEqual(self.rows("E"), [])

    def test_only_the_models_this_tenant_pinned_are_asked(self):
        script = Script(finish())
        binding = bind(script, "small")
        empty = y.Registry(self.dep.tenant, {}, live_models=True)
        with self.assertRaisesRegex(ValueError, "UNREGISTERED model.extraction"):
            self.turn("H", script, registry=empty)
        with self.assertRaisesRegex(Refused, "DEPLOYMENT"):
            self.turn("H", script, registry=registered(binding, "another"))
        with self.assertRaises(TypeError):
            self.turn("H", script, binding=binding)
        # A pinned sandbox deployment can't be pointed at a live transport.
        script.live = True
        with self.assertRaisesRegex(ValueError, "DEPLOYMENT"):
            self.turn("H", script)
        self.assertEqual((script.asked, self.rows("H")), ([], []))

    def test_recorded_turns_keep_their_results_and_count_older_rows(self):
        spec = y.AgentSpec(
            *("Reader", "1", "Internal", "v1", "p", {}, "View", "Reply", ("document",)),
            Limits(1, 1000, 30),
        )

        def recorded(key, node, script, budget=(8000, 200)):
            return invoke(
                self.dep,
                credential(self.dep, agent="Reader"),
                key,
                node,
                0,
                spec=spec,
                prompt=y.digest("p"),
                projection=dict(document="x"),
                handles={"local"},
                script=script,
                check=lambda r: True,
                revision="1",
                current=lambda: "1",
                budget=budget,
            )

        good = dict(tokens=501, reply=dict(tag="Finish", output={}, evidence=[]))
        found = recorded("F", "read", good)
        self.assertEqual(
            found,
            dict(disposition="Finish", artifact=good["reply"], tokens=501, cents=1),
        )
        self.assertEqual(recorded("F", "read", {}), found)
        # Each short call is charged a whole cent, and the budget counts it as one.
        short = dict(good, tokens=100)
        for node in ("one", "two"):
            self.assertEqual(recorded("I", node, short, (8000, 2))["cents"], 1)
        with self.assertRaisesRegex(Refused, "MODEL_BUDGET"):
            recorded("I", "three", short, (8000, 2))
        self.assertEqual([r["micros"] for r in self.rows("I")], [10_000, 10_000])
        over = recorded("F", "over", dict(good, tokens=1001))
        self.assertEqual((over["disposition"], over["cents"]), ("OVERRUN", 2))
        odd = recorded("F", "odd", dict(good, tokens="many"))
        self.assertEqual(odd, dict(disposition="UNRESOLVED"))
        # A row from before exact costs counts at its whole cents.
        with store.connect(self.dep.url) as db:
            db.execute(
                """INSERT INTO invocations(objective,invocation,principal,agent,fingerprint,revision,model,prompt,tokens,cents)
                VALUES('G','old','p','a','f','1','m','p',10,3)"""
            )
        with self.assertRaisesRegex(Refused, "MODEL_BUDGET"):
            recorded("G", "read", good, (8000, 3))
        self.assertEqual(recorded("G", "read", good, (8000, 4))["cents"], 1)
