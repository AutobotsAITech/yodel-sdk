"""A policy can use a standard workflow instead of exporting a graph of its own."""

import copy
import re
import unittest

import yodel as y
from yodel import builder, explorer, review
from yodel.sdk import pin

ROOT = y.ROOT / "examples/concierge/shopping"
SOURCE = (ROOT / "module.yodel").read_text()
USE = re.search(r"strategy Steps .*?\n}\n", SOURCE, re.S)[0]
CHOOSE = "        choose with Chooser\n"
LOOK = CHOOSE + "        look Carts, Wallet\n"
FULL = SOURCE.replace(CHOOSE, LOOK + "        act PlaceOrder\n")
KEPT = y.decode((y.ROOT / "tests/look_ask_act.json").read_bytes())
WRITES = dict(
    shopping="Checkout",
    dinner="ReserveTable",
    returns="OpenReturn",
    refund="IssueRefund",
)


def exports():
    return y.closure(ROOT)[0]


def request(source=SOURCE, ex=None):
    ex = ex or exports()
    return dict(
        module="shopping", source=source, file="module.yodel", exports=ex, lock=pin(ex)
    )


def compiled(source=SOURCE, ex=None):
    return y.call("compile", **request(source, ex))


def graph(bundle):
    (found,) = bundle["semantic"]["graphs"].values()
    return found


def unordered(g):
    """Lists of fields are sets, so the order they are written in means nothing."""
    g = copy.deepcopy(g)
    for n in g["nodes"].values():
        n["requires"] = sorted(n.get("requires", []))
        for r in n.get("results", {}).values():
            r["provides"] = sorted(r.get("provides", []))
    return g


def without_graph(ex):
    """Remove a graph and everything `Package.graph` exports with it."""
    ex = copy.deepcopy(ex)
    for g in ex["graphs"].values():
        for n in g["nodes"].values():
            record = ex["records"].pop(n["output"])
            del ex["records"][record["patch"]], ex["enums"][record["tag"]]
            del ex["harnesses"][n["harness"]]
    del ex["records"]["State"]
    ex["graphs"] = {}
    return ex


class Templates(unittest.TestCase):
    def test_a_published_version_never_changes(self):
        """A run in progress may be using it. Publish another version instead."""
        found = {
            p.name: y.digest(y.decode(p.read_bytes()))
            for p in (y.ROOT / "src/workflows").glob("*.json")
        }
        self.assertEqual(
            found,
            {
                "LookAskAct.1.json": "34c95750875f1cb1aa74c656aed3a663e32faf4db79596f74fe9cb92dd2fc883",
                "SearchReviewSubmit.1.json": "e7e3080074cde084cb174064e24b94a4da4c9cc4304ab3118ddd8d846efb2068",
            },
        )

    def test_it_is_the_graph_the_assistant_used_to_export(self):
        self.assertEqual(unordered(graph(compiled())), unordered(KEPT))

    def test_it_is_the_graph_the_purchase_packages_export(self):
        for name, action in WRITES.items():
            with self.subTest(name=name):
                found = y.inputs(name)
                own = next(iter(found["exports"]["graphs"].values()))
                ex = without_graph(found["exports"])
                source = re.sub(
                    r"\{\s*graph Workflow\s*\}",
                    f"{{ use SearchReviewSubmit version 1 {{ submit {action} }} }}",
                    found["source"],
                )
                self.assertNotEqual(source, found["source"])
                built = y.call(
                    "compile", **dict(found, source=source, exports=ex, lock=pin(ex))
                )
                self.assertEqual(unordered(graph(built)), unordered(own))

    def test_every_path_is_judged_as_before(self):
        report = y.call("verifyGraph", states=8192, **request())
        self.assertEqual(explorer.found(report), [])
        (size,) = report["graphs"]
        self.assertEqual((size["states"], size["complete"]), (180, True))


class Language(unittest.TestCase):
    def refused(self, code, old, new, rule="", source=SOURCE, ex=None):
        self.assertIn(old, source)
        with self.assertRaisesRegex(y.CompileError, code) as raised:
            compiled(source.replace(old, new), ex)
        if rule:
            (found,) = raised.exception.diagnostics
            self.assertEqual(found["rule"], "shopping.Steps." + rule)
        return raised.exception

    def test_only_what_the_package_exports_is_digested(self):
        bundle, ex = compiled(), exports()
        self.assertEqual(
            bundle["semantic"]["packages"], {"shopping.core": y.digest(ex)}
        )
        self.assertEqual(ex["graphs"], {})
        self.assertNotIn("State", ex["records"])

    def test_the_order_of_a_list_means_nothing(self):
        turned = FULL.replace("look Carts, Wallet", "look Wallet, Carts")
        self.assertNotEqual(turned, FULL)
        self.assertEqual(compiled(turned)["semantic"], compiled()["semantic"])

    def test_a_step_that_is_left_out_covers_everything(self):
        self.assertNotEqual(FULL, SOURCE)
        self.assertEqual(compiled(FULL)["semantic"], compiled()["semantic"])
        fewer = FULL.replace("look Carts, Wallet", "look Carts")
        self.assertNotEqual(compiled(fewer)["semantic"], compiled()["semantic"])

    def test_the_host_chooses_if_no_agent_is_named(self):
        bundle = compiled(FULL.replace(CHOOSE, ""))
        self.assertIsNone(graph(bundle)["nodes"]["choose"]["agent"])
        self.assertEqual(graph(compiled())["nodes"]["choose"]["agent"], "Chooser")

    def test_limits_come_from_the_module_the_policy_and_the_workflow(self):
        limited = SOURCE.replace(CHOOSE, CHOOSE + "        limit { replans: 2 }\n")
        bounds = graph(compiled(limited))["bounds"]
        self.assertEqual(bounds["replans"], "2")
        self.assertEqual(bounds["elapsedSeconds"], "172800")
        self.assertEqual(bounds["approvals"], "4")
        shorter = SOURCE.replace("elapsed: 48h", "elapsed: 10m")
        self.assertEqual(graph(compiled(shorter))["bounds"]["elapsedSeconds"], "600")

    def test_a_named_time_limit_counts_too(self):
        source = SOURCE.replace("const AskAbove", "const Longest = 10m\nconst AskAbove")
        source = source.replace("elapsed: 48h", "elapsed: Longest")
        self.assertEqual(graph(compiled(source))["bounds"]["elapsedSeconds"], "600")

    def test_malformed_exports_are_refused_and_stop_nothing(self):
        """Another program can call the core without the SDK's own checks."""
        for group in ("enums", "records", "harnesses", "graphs"):
            with self.subTest(group=group), y.load(ROOT) as policy:
                ex = dict(exports(), **{group: []})
                with self.assertRaisesRegex(ValueError, "."):
                    policy.core.send(
                        y.canonical(dict(op="compile", **request(ex=ex))) + b"\n"
                    )
                process = policy.core.process
                self.assertIn("table", policy.core.send(b'{"op":"truth"}\n'))
                self.assertIs(policy.core.process, process)

    def test_each_mistake_is_found_in_its_clause(self):
        for code, old, new, rule in [
            ("WORKFLOW_UNKNOWN", "version 1", "version 2", "use"),
            ("WORKFLOW_UNKNOWN", "LookAskAct", "LookAct", "use"),
            ("WORKFLOW_CLAUSE", "act PlaceOrder", "send PlaceOrder", "send"),
            ("WORKFLOW_ACTION", "act PlaceOrder", "act PayRent", "act"),
            ("WORKFLOW_FORM", "act PlaceOrder", "act with PlaceOrder", "act"),
            ("WORKFLOW_FORM", "choose with Chooser", "choose Chooser", "choose"),
            ("WORKFLOW_AGENT", "with Chooser", "with Somebody", "choose"),
            ("WORKFLOW_TWICE", "look Carts,", "look Wallet,", "look"),
            ("NAME_UNKNOWN", "look Carts,", "look Prices,", "look"),
            ("WORKFLOW_LIMIT", CHOOSE, CHOOSE + "limit { sleep: 1 }", "limit.sleep"),
            ("WORKFLOW_BUDGET", "elapsed: 48h", "", "use"),
        ]:
            with self.subTest(code=code, new=new):
                self.refused(code, old, new, rule, FULL)

    def test_a_fact_cannot_take_the_place_of_a_result(self):
        source = FULL.replace("Carts", "Choice")
        self.refused("WORKFLOW_FIELD", "Wallet", "Wallet", "look", source)

    def test_the_exports_cannot_replace_what_the_workflow_makes(self):
        ex = exports()
        ex["records"]["State"] = dict(review="Text")
        self.refused("WORKFLOW_NAME State", USE, USE, "use", ex=ex)

    def test_a_clause_is_written_once(self):
        self.refused("DUPLICATE", CHOOSE, CHOOSE * 2)
        self.refused("EMPTY", USE, re.sub(r"1 \{.*?\n    \}", "1 { }", USE, flags=re.S))

    def test_a_module_uses_one_standard_workflow(self):
        second = USE.replace("Steps", "Other")
        self.refused("WORKFLOW_MULTIPLE", USE, USE + second)

    def test_the_policy_still_has_to_afford_it(self):
        """The filled in graph is checked like any other, and blamed on the source."""
        error = self.refused("INFEASIBLE", "steps: 64", "steps: 5")
        self.assertEqual(error.diagnostics[0]["rule"], "shopping.Steps")
        self.assertIn("line", error.diagnostics[0])

    def test_the_words_of_a_workflow_are_free_elsewhere(self):
        head, tail = SOURCE.split("action PlaceOrder for c: Cart", 1)
        body, rest = tail.split("\n}\n", 1)
        body = re.sub(r"\bc\b", "use", body)
        compiled(f"{head}action PlaceOrder for use: Cart{body}\n}}\n{rest}")


class Changes(unittest.TestCase):
    def rows(self, new, old=FULL):
        self.assertNotEqual(old, new)
        sides = [review.Side(compiled(s), s, exports()) for s in (old, new)]
        return [
            (r["effect"], r["rule"].removeprefix("shopping."), r["old"], r["new"])
            for r in review.compare(*sides)
        ]

    def limited(self, n):
        return FULL.replace(CHOOSE, CHOOSE + f"        limit {{ replans: {n} }}\n")

    def test_a_limit_says_which_way_it_moved(self):
        self.assertEqual(
            self.rows(self.limited(8)),
            [("looser", "Steps.limit.replans", "", "replans: 8")],
        )
        self.assertEqual(
            self.rows(self.limited(2), self.limited(3)),
            [("tighter", "Steps.limit.replans", "replans: 3", "replans: 2")],
        )

    def test_writing_out_the_usual_limit_changes_nothing(self):
        self.assertEqual(self.rows(self.limited(4)), [])

    def test_a_step_that_changed_hands_is_shown(self):
        new = FULL.replace(CHOOSE, "")
        self.assertEqual(
            self.rows(new), [("unclear", "Steps.choose", "choose with Chooser", "")]
        )

    def test_a_policy_budget_is_reported_once(self):
        rows = self.rows(FULL.replace("steps: 64", "steps: 40"))
        self.assertEqual([r[1] for r in rows], ["BuyThings.budget.steps"])

    def test_an_action_a_run_may_take_is_looser(self):
        root = y.ROOT / "examples/concierge/aftercare"
        source, ex = (root / "module.yodel").read_text(), y.closure(root)[0]
        fewer = source.replace("version 1 {", "version 1 {\n        act CancelBooking")
        sides = [
            review.Side(
                y.call("compile", **dict(request(s, ex), module="aftercare")), s, ex
            )
            for s in (fewer, source)
        ]
        (row,) = review.compare(*sides)
        self.assertEqual(row["rule"], "aftercare.Steps.act")
        self.assertEqual(row["effect"], "looser")
        self.assertEqual(row["new"], "")  # Left out, it means every action.
        (row,) = review.compare(*reversed(sides))
        self.assertEqual(row["effect"], "tighter")


class Python(unittest.TestCase):
    def test_the_builder_writes_the_same_workflow(self):
        made = builder.Workflow(
            "Steps",
            "BuyThings",
            "LookAskAct",
            1,
            dict(look=("Carts", "Wallet"), choose="Chooser", act=("PlaceOrder",)),
        )
        source = SOURCE.replace(USE, made.render() + "\n")
        self.assertEqual(compiled(source)["semantic"], compiled()["semantic"])
        limited = builder.Workflow(
            "S", "G", "LookAskAct", 1, dict(act=("A", "B")), dict(steps=9)
        )
        self.assertEqual(
            limited.render(),
            "strategy S for G { use LookAskAct version 1 { act A, B limit { steps: 9 } } }",
        )

    def test_an_agent_has_to_match_its_records(self):
        spec = dict(
            id="Chooser",
            version="1",
            runner="R",
            model="m",
            prompt="choose.txt",
            parameters={},
            input="Shortlist",
            output="Pick",
            projection=("wish",),
            limits=y.Limits(1, 1, 1),
        )
        pkg = y.Package("shopping", root=ROOT.parent)
        with self.assertRaisesRegex(ValueError, "HANDOFF"):
            pkg.staff(y.AgentSpec(**spec))
        pkg.define("Shortlist", dict(wish="Text"))
        pkg.define("Pick", dict(id="Text"))
        with self.assertRaisesRegex(ValueError, "HANDOFF"):
            pkg.staff(y.AgentSpec(**spec, tools=("Look",)))
        self.assertEqual(pkg.staff(y.AgentSpec(**spec)), "Chooser")
        self.assertEqual(pkg.exports["harnesses"]["Chooser"]["input"], "Shortlist")


if __name__ == "__main__":
    unittest.main()
