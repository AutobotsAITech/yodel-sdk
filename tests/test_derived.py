"""A changed fact redoes what was worked out from it, and nothing else."""

import copy
import unittest

import yodel as y
from yodel import explorer
from yodel.journal import Journal, explain
from test_graph import accounting, compiled, template

FACTS = dict(packet="Packet", index="LedgerState")


def tracked(change=lambda g, ex: None):
    def both(g, ex):
        g["facts"] = dict(FACTS)
        change(g, ex)

    return both


def graph():
    return accounting() | dict(facts=dict(FACTS))


def step(role, requires=(), tools=(), **results):
    provides = {t: dict(provides=list(p)) for t, p in results.items()}
    return dict(
        role=role,
        requires=list(requires),
        tools=list(tools),
        edges={},
        results=provides,
    )


# A trip: the itinerary needs both facts, but the visa note only needs the profile.
def trip():
    nodes = dict(
        look=step("compute", tools=["Fares", "Profiles"], ok=["fares", "profile"]),
        visa=step("compute", ["profile"], ok=["note"]),
        rank=step("compute", ["fares"], ok=["best"]),
        build=step("compute", ["best", "note"], ok=["itinerary"]),
        check=step("review", ["itinerary"], due=["review"]),
        ask=step("approval", ["itinerary", "review"], yes=["consent"]),
        again=step("refresh", ["review"], ["Fares"], same=["fares"]),
        book=step("effect", ["consent"], ["Book"], sent=[]),
        prove=step("verification", ["itinerary"], ok=["receipt"]),
    )
    order = [*nodes, "report"]
    for name, after in zip(order, order[1:]):
        (tag,) = nodes[name]["results"]
        nodes[name]["edges"][tag] = after
    nodes["check"]["results"]["due"]["means"] = "due"
    nodes["ask"]["results"]["yes"]["means"] = "granted"
    nodes["book"]["results"]["sent"]["means"] = "sent"
    nodes["prove"]["results"]["ok"]["means"] = "proven"
    nodes["again"]["edges"]["changed"] = "look"
    nodes["again"]["results"]["changed"] = dict(means="restart")
    return dict(
        entry="look",
        nodes=nodes,
        bounds=dict(replans="1"),
        facts=dict(fares="Fares", profile="Profile"),
    )


FARES = [dict(id="A", price="100"), dict(id="B", price="140")]
RUN = "ok ok ok ok due yes".split()


class Trip:
    """A host that counts how often it runs each step."""

    def __init__(self):
        self.graph = trip()
        self.journal = Journal(self.graph, "program")
        self.world = dict(fares=FARES, profile=dict(nation="NL"))
        self.versions = dict(fares=1, profile=1)
        self.ran = []

    def work(self, node):
        given = self.journal.inputs(node)
        if node == "look":
            return dict(self.world)
        if node == "visa":
            return dict(note="none for " + given["profile"]["nation"])
        if node == "rank":
            return dict(best=min(given["fares"], key=lambda f: int(f["price"])))
        if node == "build":
            return dict(itinerary=dict(fare=given["best"], note=given["note"]))
        if node == "check":
            return dict(review=y.digest(given["itinerary"]))
        return dict(consent="signed")

    def terms(self):
        return y.digest(self.journal.fields["itinerary"]["value"]["fare"])

    def run(self):
        self.ran = []
        for node in "look visa rank build check ask".split():
            kept = self.journal.reuse(
                node, fingerprint=self.terms() if node == "ask" else None
            )
            if kept:
                tag, patch = kept
            else:
                self.ran.append(node)
                (tag,) = self.graph["nodes"][node]["results"]
                patch = self.work(node)
            self.journal.record(
                node,
                tag,
                patch,
                versions=self.versions,
                fingerprint=self.terms() if node == "ask" else None,
            )
        return self.ran


class Derived(unittest.TestCase):
    def setUp(self):
        self.trip = Trip()
        self.assertEqual(self.trip.run(), "look visa rank build check ask".split())

    def test_seeing_the_same_thing_again_redoes_nothing(self):
        plan = self.trip.journal.plan(self.trip.world)
        self.assertEqual((plan["action"], plan["rerun"]), ("NONE", []))
        self.assertEqual(plan["consent"], dict(consent="KEEP"))
        self.assertEqual(self.trip.run(), ["look", "check"])

    def test_only_what_was_worked_out_from_the_change_is_redone(self):
        seen = dict(profile=dict(nation="US"))
        plan = self.trip.journal.plan(seen, versions=dict(profile=2))
        self.assertEqual(plan["action"], "REPLAN")
        self.assertEqual(plan["rerun"], "visa build check ask".split())
        status = {f: r["status"] for f, r in plan["results"].items()}
        self.assertEqual(status["best"], "VALID")
        self.assertEqual((status["note"], status["itinerary"]), ("STALE", "WAITING"))
        self.assertEqual(
            plan["results"]["review"]["because"],
            "profile note itinerary review".split(),
        )
        self.assertEqual(plan["consent"], dict(consent="PENDING"))
        text = explain(plan)
        self.assertIn("Profile changed from version 1 to 2.", text)
        self.assertIn("Check itinerary: profile → note → itinerary", text)
        self.assertTrue(text.endswith("Keep best, fares"), text)

    def test_consent_is_kept_for_the_same_terms_and_renewed_for_others(self):
        # The note changes and the fare doesn't, so the terms are the same.
        self.trip.world = dict(self.trip.world, profile=dict(nation="US"))
        self.assertEqual(self.trip.run(), "look visa build check".split())
        self.trip.world = dict(self.trip.world, fares=[FARES[1]])
        self.assertEqual(self.trip.run(), "look rank build check ask".split())

    def test_other_terms_need_new_consent_even_if_nothing_else_changed(self):
        # The principal, epoch or deadline can change the terms by themselves.
        journal, same = self.trip.journal, self.trip.terms()
        plan = journal.plan(fingerprint="other")
        self.assertEqual((plan["action"], plan["rerun"]), ("REPLAN", ["ask"]))
        self.assertEqual(plan["consent"], dict(consent="RENEW"))
        self.assertIn("Ask again", explain(plan))
        self.assertIsNone(journal.reuse("ask", fingerprint="other"))
        self.assertIsNone(journal.reuse("ask"))
        self.assertEqual(journal.plan(fingerprint=same)["action"], "NONE")
        self.assertEqual(
            journal.reuse("ask", fingerprint=same), ("yes", dict(consent="signed"))
        )

    def test_nobody_can_change_a_kept_value(self):
        journal = self.trip.journal
        given = dict(fares=copy.deepcopy(FARES), profile=dict(nation="NL", trips=[1]))
        journal.record("look", "ok", given)
        journal.record("rank", "ok", dict(best=dict(id="A", legs=[dict(to="AMS")])))
        before = copy.deepcopy(journal.fields)
        given["fares"][0]["price"] = "999"
        given["profile"]["trips"].append(2)
        journal.inputs("build")["best"]["legs"][0]["to"] = "JFK"
        journal.inputs("rank")["fares"].clear()
        _, patch = journal.reuse("rank")
        patch["best"]["legs"].append(dict(to="JFK"))
        self.assertEqual(journal.fields, before)
        for entry in journal.fields.values():
            self.assertEqual(entry["digest"], y.digest(entry["value"]))

    def test_an_effect_that_already_existed_is_never_redone(self):
        g = graph()
        journal = Journal(g, "program")
        journal.record("load", "ok", dict(packet=dict(v=1), index=dict(v=1)))
        journal.record("extract", "extracted", dict(extraction=dict(v=1)))
        for tags, action in [
            ("ok extracted", "REPLAN"),
            ("ok extracted existing", "RECONCILE"),
            ("ok extracted existing uncertain", "RECONCILE"),
            ("ok extracted existing uncertain observed", "RECONCILE"),
            ("ok extracted existing proven", "SETTLED"),
            ("ok extracted existing noEffect", "SETTLED"),
            ("ok extracted existing uncertain finalNone", "SETTLED"),
        ]:
            with self.subTest(tags=tags):
                path = [dict(tag=t) for t in tags.split()]
                plan = journal.plan(dict(packet=dict(v=2)), path=path)
                rerun = ["extract"] if action == "REPLAN" else []
                self.assertEqual((plan["action"], plan["rerun"]), (action, rerun))

    def test_a_change_stops_where_the_result_comes_out_the_same(self):
        self.trip.world = dict(
            self.trip.world, fares=[*FARES, dict(id="C", price="900")]
        )
        self.assertEqual(self.trip.run(), "look rank check".split())

    def test_nothing_is_redone_once_a_request_may_have_gone_out(self):
        path = [dict(tag=t) for t in RUN] + [dict(tag="same", changed=[])]
        for steps, action in [
            (path, "RECONCILE"),
            ([*path, dict(tag="sent")], "RECONCILE"),
            ([*path, dict(tag="sent"), dict(tag="ok")], "SETTLED"),
        ]:
            with self.subTest(action=action, steps=len(steps)):
                plan = self.trip.journal.plan(dict(fares=[]), path=steps)
                self.assertEqual((plan["action"], plan["rerun"]), (action, []))

    def test_a_node_sees_only_what_it_requires(self):
        self.assertEqual(set(self.trip.journal.inputs("rank")), {"fares"})
        fields = copy.deepcopy(self.trip.journal.fields)
        for hide in [
            lambda f: f["best"]["inputs"].clear(),
            lambda f: f["best"]["inputs"].update(note="0"),
            lambda f: f.pop("note"),
        ]:
            self.trip.journal.data["fields"] = copy.deepcopy(fields)
            hide(self.trip.journal.fields)
            with self.assertRaisesRegex(ValueError, "INPUTS"):
                self.trip.journal.plan()

    def test_a_result_that_went_another_way_takes_its_descendants_along(self):
        self.trip.graph["nodes"]["rank"]["results"]["none"] = {}
        self.trip.journal.record("rank", "none", {})
        self.assertEqual(set(self.trip.journal.fields), {"fares", "profile", "note"})

    def test_results_of_another_program_are_dropped(self):
        data = self.trip.journal.data
        same = Journal(self.trip.graph, "program", copy.deepcopy(data))
        self.assertEqual(same.fields, data["fields"])
        self.assertEqual(Journal(self.trip.graph, "other", data).fields, {})

    def test_facts_in_a_loop_never_count_as_current(self):
        g = trip()
        g["nodes"]["visa"]["requires"] = ["itinerary"]

        def made(node, *inputs):
            return dict(node=node, digest="0", inputs=dict.fromkeys(inputs, "0"))

        plan = y.call(
            "replan",
            graph=g,
            observed={},
            artifacts=dict(
                fares=made("look"),
                best=made("rank", "fares"),
                note=made("visa", "itinerary"),
                itinerary=made("build", "best", "note"),
            ),
        )
        status = {f: r["status"] for f, r in plan["results"].items()}
        self.assertNotIn("VALID", (status["note"], status["itinerary"]))


class Transitions(unittest.TestCase):
    def commit(self, changed, tag="same", graph=None):
        last = dict(tag=tag) if changed is None else dict(tag=tag, changed=changed)
        path = [dict(tag=t) for t in RUN] + [last]
        return y.call("validatePath", graph=graph or trip(), path=path, patch=["fares"])

    def test_no_write_follows_a_refresh_that_found_something_new(self):
        self.assertEqual(self.commit([])["node"], "book")
        with self.assertRaisesRegex(ValueError, "REVIEW_BYPASS book"):
            self.commit(["fares"])
        self.assertEqual(self.commit(["fares"], "changed")["node"], "look")

    def looks_twice(self, **result):
        """A trip that looks the fares up again after the approval."""
        g = trip()
        g["nodes"]["ask"]["edges"]["yes"] = "relook"
        g["nodes"]["relook"] = step("compute", tools=["Fares"], ok=[], anew=["fares"])
        g["nodes"]["relook"]["edges"] = dict(ok="again", anew="rank")
        g["nodes"]["relook"]["results"]["ok"] = result
        return g

    def walk(self, g, tags, patch=()):
        path = [dict(tag=t) for t in tags]
        if tags[-1] == "same":
            path[-1]["changed"] = []
        return y.call("validatePath", graph=g, path=path, patch=list(patch))

    def test_a_second_lookup_needs_a_new_review(self):
        # The refresh compares with the second lookup, so it finds nothing new.
        for result in [dict(provides=["fares"]), dict(invalidates=["fares"])]:
            with self.subTest(result=result):
                g = self.looks_twice(**result)
                patch = result.get("provides", [])
                state = self.walk(g, [*RUN, "ok"], patch)
                self.assertFalse(state["reviewed"])
                with self.assertRaisesRegex(ValueError, "REVIEW_BYPASS book"):
                    self.walk(g, [*RUN, "ok", "same"], ["fares"])
                del g["facts"]
                self.assertTrue(
                    self.walk(g, [*RUN, "ok", "same"], ["fares"])["admitted"]
                )
        with self.assertRaisesRegex(ValueError, "REVIEW_BYPASS relook.ok sets"):
            self.walk(self.looks_twice(), [*RUN, "ok"], ["fares"])
        # Going back through the review with the new fares opens the way again.
        g = self.looks_twice()
        again = [*RUN, "anew", "ok", "ok", "due", "yes", "ok", "same"]
        self.assertTrue(self.walk(g, again, ["fares"])["admitted"])

    def test_a_host_has_to_say_whether_the_facts_differ(self):
        for changed in (None, ["itinerary"]):
            with self.assertRaisesRegex(ValueError, "CHANGED"):
                self.commit(changed)
        untracked = trip()
        del untracked["facts"]
        self.assertEqual(self.commit(None, graph=untracked)["node"], "book")
        with self.assertRaisesRegex(ValueError, "CHANGED look.ok"):
            y.call(
                "validatePath",
                graph=trip(),
                path=[dict(tag="ok", changed=["fares"])],
                patch=["fares", "profile"],
            )


class Compiled(unittest.TestCase):
    def refuses(self, code, change):
        with self.assertRaisesRegex(ValueError, code):
            compiled("accounting.ap", tracked(change))

    def test_a_graph_has_to_account_for_everything_it_looks_up(self):
        compiled("accounting.ap", tracked())
        self.refuses(
            "NAME_UNKNOWN fact", lambda g, ex: g["facts"].update(packet="Nope")
        )
        self.refuses("UNTRACKED", lambda g, ex: g["facts"].pop("index"))
        self.refuses("UNTRACKED", lambda g, ex: g["facts"].update(disposition="Packet"))
        self.refuses("GRAPH_FIELDS", lambda g, ex: g.update(facts={}))

    def test_nothing_is_worked_out_from_itself(self):
        def loop(g, ex):
            g["nodes"]["match"]["requires"].append("review")

        self.refuses("DERIVATION_CYCLE", loop)

    def test_the_report_says_who_stops_a_write_on_changed_facts(self):
        def judged(change):
            data = copy.deepcopy(y.inputs("accounting.ap"))
            change(template(data["exports"]), data["exports"])
            pin = data["lock"][data["exports"]["module"]]
            pin["semanticDigest"] = y.digest(data["exports"])
            rows = y.call("verifyGraph", **data)
            explorer.render(rows)
            return {
                p["verdict"]
                for p in rows["properties"]
                if p["property"] == "derivedState"
            }

        self.assertEqual(judged(tracked()), {"RUNTIME_CHECK"})
        self.assertEqual(judged(lambda g, ex: g.pop("facts", None)), {"NOT_CHECKED"})


if __name__ == "__main__":
    unittest.main()
