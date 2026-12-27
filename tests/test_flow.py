"""The same host loop drives every package's graph and redoes only what it must."""

import copy
import json
import sys
import unittest

import yodel as y
from yodel.facts import current
from yodel.flow import Flow
from yodel.journal import explain
from yodel.snapshot import trusted_parameters
from test_derived import Trip, trip
from test_graph import accounting, compiled, template

sys.path.insert(0, str(y.ROOT / "packages/accounting.ap"))

FARES = [dict(id="A", price="100"), dict(id="B", price="140")]


class Booking:
    """Books a trip. Only `work` knows anything about travel."""

    def __init__(self, state=None):
        self.trip = Trip()
        self.flow = Flow(trip(), "program", state)
        self.world = dict(fares=FARES, profile=dict(nation="NL"))
        self.ran = []

    def terms(self):
        return y.digest(self.flow.journal.fields["itinerary"]["value"]["fare"])

    def go(self, until="again"):
        self.ran = []
        while self.flow.node != until:
            node = self.flow.node
            asks = self.terms() if self.flow.role == "approval" else None
            if self.flow.reuse(fingerprint=asks):
                continue
            self.ran.append(node)
            self.trip.world, self.trip.journal = self.world, self.flow.journal
            (tag,) = self.flow.graph["nodes"][node]["results"]
            self.flow.commit(tag, self.trip.work(node), fingerprint=asks)
        return self.ran

    def refresh(self):
        seen = dict(fares=self.world["fares"])
        if self.flow.journal.changed(seen):
            return self.flow.commit("changed", seen=seen)
        return self.flow.commit("same", seen=seen)


class Flows(unittest.TestCase):
    def test_a_run_replans_only_what_changed_and_then_writes(self):
        run = Booking()
        self.assertEqual(run.go(), "look visa rank build check ask".split())
        run.world = dict(run.world, fares=[*FARES, dict(id="C", price="900")])
        self.assertEqual(run.refresh(), "look")
        # The best fare is the same, so nobody is asked again.
        self.assertEqual(run.go(), "look rank check".split())
        self.assertEqual(run.refresh(), "book")
        self.assertEqual(run.flow.plan(dict(fares=[]))["action"], "RECONCILE")

    def test_a_saved_run_resumes_with_what_it_had_worked_out(self):
        run = Booking()
        run.go()
        saved = json.loads(json.dumps(run.flow.state))
        run.world = dict(run.world, fares=[FARES[1]])
        again = Booking(saved)
        again.world = run.world
        self.assertEqual(again.refresh(), "look")
        self.assertEqual(again.go(), "look rank build check ask".split())

    def test_a_host_cannot_forget_that_a_fact_changed(self):
        run = Booking()
        run.go()
        before = copy.deepcopy(run.flow.state)
        with self.assertRaisesRegex(ValueError, "REVIEW_BYPASS"):
            run.flow.commit("same", seen=dict(fares=[]))
        with self.assertRaisesRegex(ValueError, "SEEN"):
            run.flow.commit("same")
        self.assertEqual(run.flow.state, before)

    def test_an_approval_stands_only_for_the_terms_it_was_given_for(self):
        run = Booking()
        run.go()
        signed = copy.deepcopy(run.flow.journal.fields["consent"])
        run.world = dict(run.world, fares=[*FARES, dict(id="C", price="900")])
        run.refresh()
        run.go(until="ask")
        before = copy.deepcopy(run.flow.state)
        for other in ("other", None):
            with self.subTest(fingerprint=other):
                self.assertFalse(run.flow.reuse(fingerprint=other))
                self.assertEqual(run.flow.state, before)
        self.assertTrue(run.flow.reuse(fingerprint=run.terms()))
        kept = run.flow.journal.fields["consent"]
        for part in ("value", "fingerprint"):
            self.assertEqual(kept[part], signed[part])

    def test_a_run_of_another_program_or_graph_is_refused(self):
        run = Booking()
        run.go()
        run.refresh()
        self.assertEqual(run.flow.role, "effect")
        other = trip()
        other["bounds"]["replans"] = "2"
        lost = {k: v for k, v in run.flow.state.items() if k != "journal"}
        for graph, program, state in [
            (trip(), "other", run.flow.state),
            (other, "program", run.flow.state),
            (trip(), "program", lost),
        ]:
            with self.subTest(program=program):
                before = copy.deepcopy(state)
                with self.assertRaisesRegex(ValueError, "MIGRATION_REQUIRED"):
                    Flow(graph, program, state)
                self.assertEqual(state, before)
        self.assertEqual(Flow(trip(), "program", dict(mine=1)).node, "look")

    def test_every_purchase_package_keeps_an_approval_for_the_same_terms(self):
        for name, case in [
            ("shopping", "BUY01"),
            ("dinner", "DIN01"),
            ("returns", "RET01"),
        ]:
            with self.subTest(name=name):
                self.purchase(name, case)

    def purchase(self, name, case):
        built = compiled(name, lambda g, ex: g.update(facts=dict(selection="Current")))
        exports = copy.deepcopy(y.inputs(name)["exports"])
        template(exports)["facts"] = dict(selection="Current")
        graph = next(iter(built["semantic"]["graphs"].values()))
        snap = y.Fixture(case).run()["snapshots"][0]
        tags = {
            role: next(
                (tag, n["results"][tag])
                for n in graph["nodes"].values()
                if n["role"] == role
                for tag in n.get("results", {})
                if "restart" != n["results"][tag].get("means")
            )[0]
            for role in ("compute", "review", "approval")
        }
        flow = Flow(graph, built["semanticDigest"])

        def buy(offer):
            """Search, review and ask. Says whether a person had to answer."""
            # The fixture is post-purchase. This is a new pre-dispatch review.
            now = dict(
                snap, candidates=[offer], usage=dict.fromkeys(snap["usage"], "0")
            )
            now["facts"] = dict(Current=dict(snap["facts"]["Current"], rows=[offer]))
            result = y.call("evaluate", **trusted_parameters(built, exports, now))
            self.assertTrue(current(result))
            flow.commit(tags["compute"], dict(selection=result["selected"]))
            flow.commit(tags["review"], dict(review=result["fingerprint"]))
            if flow.reuse(fingerprint=result["fingerprint"]):
                return False
            flow.commit(
                tags["approval"],
                dict(approval="yes"),
                fingerprint=result["fingerprint"],
            )
            return True

        def restart():
            # These graphs have no refresh, so a new run takes the results along.
            flow.state.update(node=graph["entry"], path=[], generation=0)

        offer = snap["candidates"][0]
        self.assertTrue(buy(offer))
        restart()
        self.assertFalse(buy(offer))
        restart()
        self.assertTrue(buy(dict(offer, version="2")))


PACKET, INDEX = dict(number="7"), dict(complete=True, records=[])
FOUND = dict(packet=PACKET, index=INDEX)


class Accounting(unittest.TestCase):
    def flow(self, change=lambda g: None):
        """A run that has been extracted, matched and reviewed, before its answer."""

        def both(g, ex):
            g["bounds"]["replans"] = 2
            change(g)

        built = compiled("accounting.ap", both)
        (graph,) = built["semantic"]["graphs"].values()
        flow = Flow(graph, built["semanticDigest"])
        flow.commit("ok", FOUND)
        flow.commit("extracted", dict(extraction=dict(total="10")))
        flow.commit("vacantMatch", dict(disposition=dict(amount="10")))
        return flow

    def test_a_write_needs_a_refresh_that_looked(self):
        def silent(g):
            g["nodes"]["refresh"]["results"]["draft"] = {}

        with self.assertRaisesRegex(ValueError, "UNTRACKED refresh.draft"):
            self.flow(silent)
        # A graph nobody compiled gets the same answer from the host loop.
        g = accounting()
        silent(g)
        for graph in (g, accounting()):
            for tag, node in [("draft", "draft"), ("blocked", "stop")]:
                with self.subTest(tag=tag):
                    flow = Flow(graph, "program")
                    flow.commit("ok", FOUND)
                    flow.commit("extracted", dict(extraction="x"))
                    flow.commit("vacantMatch", dict(disposition="d"))
                    flow.commit("ready", dict(review="r"))
                    if node == "draft":
                        before = copy.deepcopy(flow.state)
                        for seen in (None, {}):
                            with self.assertRaisesRegex(ValueError, "SEEN"):
                                flow.commit(tag, seen=seen)
                        self.assertEqual(flow.state, before)
                        flow.commit(tag, seen=FOUND)
                    else:
                        flow.commit(tag)
                    self.assertEqual(flow.node, node)

    def test_a_result_the_graph_only_routes_replaces_the_earlier_one(self):
        flow = self.flow()
        flow.commit("changed")
        flow.commit("ok", FOUND)
        self.assertNotIn("ambiguous", flow.graph["nodes"]["extract"].get("results", {}))
        flow.commit("ambiguous")
        self.assertEqual(set(flow.journal.fields), {"packet", "index"})
        flow.commit("resolved")
        flow.commit("ok", FOUND)
        self.assertFalse(flow.reuse())
        self.assertEqual(flow.node, "extract")

    def test_what_an_edge_invalidates_is_worked_out_again(self):
        def drop(g):
            result = g["nodes"]["review"]["results"]["changed"]
            result["invalidates"] = ["extraction"]

        for change, kept in [(drop, False), (lambda g: None, True)]:
            with self.subTest(kept=kept):
                flow = self.flow(change)
                flow.commit("changed")
                self.assertEqual("disposition" in flow.journal.fields, kept)
                flow.commit("ok", FOUND)
                self.assertEqual(flow.reuse(), kept)
                self.assertEqual(flow.node, "match" if kept else "extract")

    def test_a_new_ledger_view_does_not_pay_for_extraction_again(self):
        flow = Flow(accounting(), "program")
        packet, index = dict(number="7"), dict(complete=True, records=[])
        flow.commit("ok", dict(packet=packet, index=index))
        flow.commit("extracted", dict(extraction=dict(total="10")))
        flow.commit("vacantMatch", dict(disposition=dict(amount="10")))
        flow.commit("high", dict(review="r1"))
        flow.state.update(node="load", path=[])
        flow.commit("ok", dict(packet=packet, index=dict(index, version="2")))
        self.assertTrue(flow.reuse())
        self.assertEqual(flow.node, "match")
        self.assertFalse(flow.reuse())
        plan = flow.plan(dict(packet=dict(number="8")))
        self.assertIn("Redo extraction: packet → extraction", explain(plan))

    def test_the_policy_alone_says_how_old_a_fact_may_be(self):
        import domain

        source = (domain.ROOT / "application.py").read_text()
        for limit in ("< 300", "< 60"):
            self.assertNotIn(limit, source)


if __name__ == "__main__":
    unittest.main()
