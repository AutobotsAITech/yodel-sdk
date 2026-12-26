"""Workflow graphs are checked by role and contract, never by name."""

import copy
import json
import random
import unittest

import yodel as y
from yodel.simulation import Graph, simulate

SHIPPED = ["dinner", "shopping", "returns", "refund", "inquiry", "accounting.ap"]
TERMINALS = {"stop", "report", "reconcile", "wait"}


def template(ex):
    return next(iter(ex["graphs"].values()))


def compiled(name, change=lambda g, ex: None):
    data = copy.deepcopy(y.inputs(name))
    ex = data["exports"]
    change(template(ex), ex)
    data["lock"][ex["module"]]["semanticDigest"] = y.digest(ex)
    return y.call("compile", **data)


def verdict(name, change):
    try:
        compiled(name, change)
    except ValueError as e:
        return str(e).split()[0]
    return "OK"


def rename(g, names):
    """Rename nodes throughout a graph. Everything else stays."""
    g["entry"] = names.get(g["entry"], g["entry"])
    g["nodes"] = {names.get(k, k): n for k, n in g["nodes"].items()}
    for n in g["nodes"].values():
        n["edges"] = {t: names.get(to, to) for t, to in n["edges"].items()}


def edge(node, tag, to):
    return lambda g, ex: g["nodes"][node]["edges"].update({tag: to})


def accounting():
    return template(y.inputs("accounting.ap")["exports"])


def taken(g, node, tag, **more):
    """One step as a host commits it. A refresh says that nothing changed."""
    same = dict(changed=[]) if g["nodes"][node]["role"] == "refresh" else {}
    return dict(more, tag=tag) | same


def walk(g, tags):
    """Drive a graph one committed result at a time, as a host does."""
    node, path, generation = g["entry"], [], 0
    for tag in tags.split():
        result = g["nodes"][node].get("results", {}).get(tag, {})
        path.append(taken(g, node, tag, generation=generation, cursor=len(path) + 1))
        state = y.call(
            "validatePath", graph=g, path=path, patch=result.get("provides", [])
        )
        node, generation = state["node"], state["generation"]
    return state


class Roles(unittest.TestCase):
    def test_renaming_every_node_changes_no_verdict(self):
        rng = random.Random(1729)
        for name in SHIPPED:
            nodes = list(template(y.inputs(name)["exports"])["nodes"])
            fresh = [f"step_{i}" for i in range(len(nodes))]
            rng.shuffle(fresh)
            names = dict(zip(nodes, fresh))
            compiled(name, lambda g, ex: rename(g, names))
        # Mutate one edge at a time, with and without the original names.
        nodes = accounting()["nodes"]
        names = {k: f"step_{i}" for i, k in enumerate(nodes)}
        seen = set()
        for node, n in nodes.items():
            for tag in n["edges"]:
                to = rng.choice([*nodes, "stop", "report"])
                change = edge(node, tag, to)

                def renamed(g, ex):
                    change(g, ex)
                    rename(g, names)

                with self.subTest(node=node, tag=tag, to=to):
                    before = verdict("accounting.ap", change)
                    self.assertEqual(before, verdict("accounting.ap", renamed))
                    seen.add(before)
        self.assertGreater(len(seen), 4)

    def test_names_that_used_to_be_special_carry_no_meaning(self):
        # Give the write the old name of the approval step, and the reverse.
        swap = {"submit": "approval", "approval": "submit"}
        compiled("dinner", lambda g, ex: rename(g, swap))

    def test_renamed_write_keeps_its_guards_at_run_time(self):
        g = accounting()
        g["nodes"]["approve"]["edges"]["approved"] = "draft"
        rename(g, {"draft": "create_bill"})
        tags = "ok extracted vacantMatch high pending decision approved"
        with self.assertRaisesRegex(ValueError, "REFRESH_BYPASS create_bill"):
            walk(g, tags)
        g = accounting()
        rename(g, {"draft": "create_bill"})
        self.assertTrue(walk(g, "ok extracted vacantMatch ready draft")["admitted"])

    def test_changing_what_was_reviewed_needs_a_new_review(self):
        g = accounting()
        g["nodes"]["review"]["edges"]["ready"] = "match"
        g["nodes"]["match"]["edges"]["vacantMatch"] = "refresh"
        with self.assertRaisesRegex(ValueError, "REVIEW_BYPASS draft"):
            walk(g, "ok extracted mismatch supported ready vacantMatch draft")

    def test_role_has_to_match_what_a_node_does(self):
        def role(node, value):
            return lambda g, ex: g["nodes"][node].update(role=value)

        def agent(g, ex):
            ex["harnesses"][g["nodes"]["approval"]["harness"]]["agent"] = "Model"
            g["nodes"]["approval"]["agent"] = "Model"

        def drop(node, tag, key):
            return lambda g, ex: g["nodes"][node]["results"][tag].pop(key)

        for change, code in [
            (role("submit", "compute"), "MEANS"),
            (
                lambda g, ex: g["nodes"]["review"].update(role="effect", results={}),
                "ROLE",
            ),
            (role("search", "anything"), "ROLE"),
            (lambda g, ex: g["nodes"]["search"].pop("role"), "ROLE_MISSING"),
            (agent, "ROLE"),
            (drop("submit", "uncertain", "means"), "ROLE"),
            (drop("verify", "confirmed", "means"), "ROLE"),
            (lambda g, ex: g["nodes"]["search"].update(extra=1), "NODE_FIELDS"),
        ]:
            with self.subTest(code=code):
                self.assertEqual(verdict("dinner", change), code)

        # A write can't hide behind another role, even without its meanings.
        def hidden(g, ex):
            g["nodes"]["submit"].update(role="compute", results={})

        self.assertEqual(verdict("dinner", hidden), "ROLE")

    def test_unsafe_routes_that_used_to_compile_are_refused(self):
        for node, tag, to, code in [
            ("extract", "ambiguous", "match", "REQUIRES"),
            ("approve", "approved", "draft", "REFRESH_BYPASS"),
            ("draft", "uncertain", "stop", "VERIFY_BYPASS"),
            ("recover", "observed", "match", "SECOND_ADMISSION"),
            ("match", "existing", "refresh", "VERIFY_BYPASS"),
            ("wait", "answer", "approve", "WAIT_ORIGIN"),
        ]:
            with self.subTest(node=node, tag=tag, to=to):
                self.assertEqual(verdict("accounting.ap", edge(node, tag, to)), code)

    def test_compiled_graphs_name_the_feature_older_cores_refuse(self):
        program = compiled("dinner")["semantic"]
        self.assertIn("graphContracts", program["features"])


class Requests(unittest.TestCase):
    """A write needs a review, and a request needs an ending."""

    def test_a_write_cannot_be_the_entry(self):
        def first(g, ex):
            nodes = g["nodes"]
            node = copy.deepcopy(nodes["submit"])
            node.pop("requires")
            node["edges"].update(
                sent="reconcile", uncertain="reconcile", no_effect="search"
            )
            nodes["first"] = node
            nodes["review"]["edges"]["revise"] = "stop"
            nodes["review"]["results"].pop("revise")
            g["entry"] = "first"

        with self.assertRaisesRegex(ValueError, "REVIEW_BYPASS first is the entry"):
            compiled("dinner", first)
        ex = y.inputs("dinner")["exports"]
        first(template(ex), ex)
        with self.assertRaisesRegex(ValueError, "REVIEW_BYPASS first is the entry"):
            walk(template(ex), "sent")

    def test_an_undeclared_patch_cannot_change_what_was_reviewed(self):
        def widen(g, ex):
            """Let the approval step write the offer, without declaring it."""
            node = g["nodes"]["approval"]
            ex["harnesses"][node["harness"]]["writes"].append("selection")
            patch = ex["records"][ex["records"][node["output"]]["patch"]]
            patch["selection"] = ex["records"][node["input"]]["selection"]

        compiled("dinner", widen)
        ex = y.inputs("dinner")["exports"]
        widen(template(ex), ex)
        offer = simulate("DIN01")["selection"]
        g = Graph(template(ex), ex, offer["intent"]["tenant"])
        g.transition("selected", 0, selection=dict(offer, fee="25"))
        g.transition("verified", 1, review="r1")
        before = copy.deepcopy(vars(g))
        with self.assertRaisesRegex(
            ValueError, "REVIEW_BYPASS approval.approved sets reviewed selection"
        ):
            g.transition("approved", 2, approval="a1", selection=dict(offer, fee="100"))
        self.assertEqual(vars(g), before)
        g.transition("approved", 2, approval="a1")
        self.assertEqual(g.node, "submit")

        # Declaring the change voids the review, so the graph is refused.
        def declared(g, ex):
            widen(g, ex)
            g["nodes"]["approval"]["results"]["approved"]["provides"].append(
                "selection"
            )

        self.assertEqual(verdict("dinner", declared), "REVIEW_BYPASS")

    def test_discarding_what_was_reviewed_voids_the_review(self):
        # The refresh sets the packet again, but it isn't the reviewed one.
        for node, tag in [("approve", "approved"), ("review", "ready")]:
            with self.subTest(node=node):

                def discard(g, ex):
                    g["nodes"][node]["results"][tag]["invalidates"] = ["packet"]

                self.assertEqual(verdict("accounting.ap", discard), "REVIEW_BYPASS")

    def test_an_outstanding_request_cannot_end_the_run(self):
        for name in ["dinner", "shopping", "returns", "refund"]:
            for tag in ["pending", "unresolved", "blocked", "expired", "invalid"]:
                with self.subTest(name=name, tag=tag):
                    change = edge("verify", tag, "stop")
                    self.assertEqual(verdict(name, change), "VERIFY_BYPASS")
        for node in ["verify", "recover"]:
            for tag in ["blocked", "expired", "invalid"]:
                with self.subTest(node=node, tag=tag):
                    change = edge(node, tag, "stop")
                    self.assertEqual(verdict("accounting.ap", change), "VERIFY_BYPASS")
        g = template(y.inputs("dinner")["exports"])
        g["nodes"]["verify"]["edges"]["pending"] = "stop"
        with self.assertRaisesRegex(ValueError, "VERIFY_BYPASS verify.pending"):
            walk(g, "selected verified approved uncertain pending")

    def test_a_request_ends_with_proof_closure_or_a_handoff(self):
        sent = "ok extracted vacantMatch ready draft"
        for tags, node, outstanding in [
            ("uncertain", "recover", True),
            ("uncertain blocked", "reconcile", True),
            ("ack conflict", "reconcile", True),
            ("ack pending", "wait", True),
            ("uncertain finalNone", "stop", False),
            ("ack noEffect", "stop", False),
            ("noEffect", "stop", False),
            ("ack proven", "report", False),
        ]:
            with self.subTest(tags=tags):
                state = walk(accounting(), f"{sent} {tags}")
                self.assertEqual(state["node"], node)
                self.assertEqual(state["outstanding"], outstanding)
                self.assertTrue(state["admitted"])

    def test_a_wait_cannot_end_a_run_that_has_a_request_outstanding(self):
        self.assertEqual(
            walk(accounting(), "ambiguous pending expired")["node"], "stop"
        )
        for tag in ["blocked", "expired", "invalid"]:
            with self.assertRaisesRegex(ValueError, "VERIFY_BYPASS wait." + tag):
                walk(
                    accounting(),
                    "ok extracted vacantMatch ready draft ack pending " + tag,
                )

    def test_ways_to_end_a_run_are_not_node_names(self):
        for name in ["stop", "report", "reconcile"]:
            with self.assertRaisesRegex(ValueError, "NODE_RESERVED " + name):
                compiled("accounting.ap", lambda g, ex: rename(g, {"recover": name}))


class Wakes(unittest.TestCase):
    def graph(self):
        ex = y.inputs("accounting.ap")["exports"]
        # Placeholder state. These tests are about wakes, not field types.
        for record in ex["records"].values():
            for field, kind in record.items():
                if kind.startswith("Optional<"):
                    record[field] = "Optional<Text>"
        return Graph(template(ex), ex, "T1")

    def drive(self, g, tags):
        for tag in tags.split():
            result = g.template["nodes"][g.node].get("results", {}).get(tag, {})
            refresh = g.template["nodes"][g.node]["role"] == "refresh"
            g.transition(
                tag,
                g.sequence,
                changed=[] if refresh else None,
                **dict.fromkeys(result.get("provides", []), "x"),
            )

    def test_wake_resumes_the_run_and_later_steps_replay_it(self):
        g = self.graph()
        self.drive(g, "ambiguous pending")
        self.assertEqual((g.node, g.generation), ("wait", 1))
        for wake in [None, dict(generation=0), dict(generation=2)]:
            with self.assertRaisesRegex(ValueError, "HANDOFF STALE_WAKE"):
                g.transition("answer", 2, wake=wake)
        with self.assertRaisesRegex(ValueError, "HANDOFF"):
            g.transition("answer", 2, wake=dict(generation=1, tag="decision"))
        self.assertEqual((g.node, g.sequence), ("wait", 2))
        g.transition("answer", 2, wake=dict(generation=1))
        self.assertEqual((g.node, g.fields), ("clarify", {}))
        self.assertEqual(g.path[-1], dict(tag="answer", generation=1))
        self.drive(g, "resolved ok")
        self.assertEqual((g.node, g.sequence), ("extract", 5))

    def test_probe_needs_a_newer_cursor_each_time(self):
        g = self.graph()
        self.drive(g, "ok extracted vacantMatch ready draft ack pending")
        with self.assertRaisesRegex(ValueError, "HANDOFF STALE_CURSOR"):
            g.transition("index", g.sequence, wake=dict(generation=1))
        g.transition("index", g.sequence, wake=dict(generation=1, cursor=4))
        self.drive(g, "pending")
        for wake, code in [
            (dict(generation=1, cursor=5), "STALE_WAKE"),
            (dict(generation=2, cursor=4), "STALE_CURSOR"),
        ]:
            with self.assertRaisesRegex(ValueError, "HANDOFF " + code):
                g.transition("index", g.sequence, wake=wake)
        g.transition("index", g.sequence, wake=dict(generation=2, cursor=5))
        self.drive(g, "proven")
        self.assertEqual(g.node, "report")


class Contracts(unittest.TestCase):
    def test_error_names_the_field_the_node_and_the_route(self):
        with self.assertRaises(y.CompileError) as e:
            compiled("accounting.ap", edge("extract", "ambiguous", "match"))
        problem = e.exception.diagnostics[0]
        self.assertEqual(
            problem["message"], "REQUIRES match extraction after extract.ambiguous"
        )
        self.assertIn("without setting extraction", problem["hint"])

    def test_contracts_only_name_state_a_node_can_set(self):
        def provides(g, ex):
            g["nodes"]["search"]["results"]["selected"]["provides"] = ["approval"]

        def requires(field, node="review"):
            return lambda g, ex: g["nodes"][node].update(requires=[field])

        self.assertEqual(verdict("dinner", provides), "PROVIDES")
        self.assertEqual(verdict("dinner", requires("missing")), "REQUIRES")
        # A list is always present, so requiring one would promise nothing.
        self.assertEqual(verdict("dinner", requires("observations")), "REQUIRES")
        self.assertEqual(verdict("dinner", requires("selection", "search")), "REQUIRES")

    def test_invalidated_state_has_to_be_set_again(self):
        def forget(g, ex):
            g["nodes"]["approval"]["results"]["approved"]["invalidates"] = ["review"]

        self.assertEqual(verdict("dinner", forget), "REQUIRES")

    def test_empty_transition_cannot_advance_the_accounting_graph(self):
        ex = y.inputs("accounting.ap")["exports"]
        g = Graph(template(ex), ex, "T1")
        with self.assertRaisesRegex(ValueError, "HANDOFF PROVIDES load.ok"):
            g.transition("ok", 0)
        self.assertEqual((g.node, g.sequence, g.path, g.fields), ("load", 0, [], {}))

    def test_restart_discards_what_the_last_plan_established(self):
        ex = y.inputs("dinner")["exports"]
        offer = simulate("DIN01")["selection"]
        g = Graph(template(ex), ex, offer["intent"]["tenant"])
        g.transition("selected", 0, selection=offer)
        self.assertEqual(g.fields, dict(selection=offer))
        g.transition("revise", 1)
        self.assertEqual((g.node, g.fields), ("search", {}))
        g.transition("selected", 2, selection=offer)
        with self.assertRaisesRegex(ValueError, "HANDOFF REPLAN_LIMIT"):
            g.transition("revise", 3)

    def test_builder_writes_the_same_contract_as_the_exports(self):
        g = y.Graph("Flow", "look")
        g.node(
            "look", role="compute", harness="H", input="S", output="R", requires=("a",)
        )
        g.route("look", found="stop", none="stop")
        g.result("look", "found", provides=("b",))
        self.assertEqual(
            {k: g.data["nodes"]["look"][k] for k in ("role", "requires", "results")},
            dict(
                role="compute", requires=["a"], results=dict(found=dict(provides=["b"]))
            ),
        )
        for tag in ("found", "absent"):
            with self.assertRaisesRegex(ValueError, "RESULT"):
                g.result("look", tag, means="closed")

    def test_schema_describes_compiled_graphs(self):
        import jsonschema

        schema = json.loads((y.ROOT / "schemas/ir-2.1.json").read_text())
        for name in SHIPPED:
            jsonschema.validate(compiled(name), schema)


if __name__ == "__main__":
    unittest.main()
