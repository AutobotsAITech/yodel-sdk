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


def walk(g, tags):
    """Drive a graph one committed result at a time, as a host does."""
    node, path, generation = g["entry"], [], 0
    for tag in tags.split():
        result = g["nodes"][node].get("results", {}).get(tag, {})
        path.append(dict(tag=tag, generation=generation, cursor=len(path) + 1))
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
            (role("search", "effect"), "ROLE"),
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
            ("reconcile", "observed", "match", "SECOND_ADMISSION"),
            ("match", "existing", "refresh", "VERIFY_BYPASS"),
            ("wait", "answer", "approve", "WAIT_ORIGIN"),
        ]:
            with self.subTest(node=node, tag=tag, to=to):
                self.assertEqual(verdict("accounting.ap", edge(node, tag, to)), code)

    def test_compiled_graphs_name_the_feature_older_cores_refuse(self):
        program = compiled("dinner")["semantic"]
        self.assertIn("graphContracts", program["features"])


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
            g["nodes"]["approval"]["results"]["approved"]["invalidates"] = ["selection"]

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

        schema = json.loads((y.ROOT / "schemas/ir-2.0.json").read_text())
        for name in SHIPPED:
            jsonschema.validate(compiled(name), schema)


if __name__ == "__main__":
    unittest.main()
