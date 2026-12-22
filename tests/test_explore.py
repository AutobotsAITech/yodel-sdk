"""The graph explorer, its counterexamples and the tests made from them."""

import copy
import json
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest

import yodel as y
from yodel import explorer, policy, project
from test_graph import SHIPPED, edge, rename, template


def judged(name, change=lambda g, ex: None, source=lambda text: text, **options):
    data = copy.deepcopy(y.inputs(name))
    ex = data["exports"]
    change(template(ex), ex)
    data["source"] = source(data["source"])
    data["lock"][ex["module"]]["semanticDigest"] = y.digest(ex)
    return y.call("verifyGraph", **data, **options)


def rows(report, property, verdict=None):
    return [
        p
        for p in report["properties"]
        if p["property"] == property and verdict in (None, p["verdict"])
    ]


def undated(text):
    """Dinner's policy without a limit on how old an offer may be."""
    old = "    require fresh(Current(p.intent), 4h)\n"
    if old not in text:
        raise ValueError("The policy changed")
    return text.replace(old, "")


class Verdicts(unittest.TestCase):
    def test_every_property_gets_a_verdict_and_shipped_graphs_have_no_counterexample(
        self,
    ):
        expected = set(
            "authorization approval evidence dataFlow freshness budget progress "
            "exclusivity recovery privacy cancellation composition".split()
        )
        for name in SHIPPED:
            report = judged(name)
            self.assertEqual({p["property"] for p in report["properties"]}, expected)
            self.assertFalse(explorer.found(report), name)
            self.assertTrue(report["complete"])
            # Nothing is claimed about what the model doesn't cover.
            for property in ("privacy", "composition"):
                self.assertEqual(rows(report, property)[0]["verdict"], "NOT_CHECKED")

    def test_skipped_approval_names_an_amount_and_the_guard_that_stops_it(self):
        report = judged("accounting.ap")
        (row,) = rows(report, "approval", "RUNTIME_CHECK")
        self.assertEqual(row["example"]["assign"], {"p.amount": "10000.01"})
        self.assertEqual(row["example"]["path"][-2:], ["review.ready", "refresh.draft"])
        self.assertTrue(row["replayed"])
        self.assertEqual(row["rule"], "accounting.ap.CreateDraftBill.approval.1")
        # Every dinner path asks, so the graph proves this without the evaluator.
        self.assertFalse(rows(judged("dinner"), "approval", "RUNTIME_CHECK"))

    def test_approval_of_an_earlier_plan_does_not_count(self):
        def twice(g, ex):
            # Every write needs an approval, then a second review that may clear it.
            nodes = g["nodes"]
            nodes["recheck"] = copy.deepcopy(nodes["review"])
            nodes["recheck"]["edges"]["high"] = "stop"
            nodes["review"]["edges"]["ready"] = "stop"
            nodes["approve"]["edges"]["approved"] = "recheck"

        (row,) = rows(judged("accounting.ap", twice), "approval", "RUNTIME_CHECK")
        self.assertIn("approve.approved", row["example"]["path"])
        self.assertEqual(
            row["example"]["path"][-2:], ["recheck.ready", "refresh.draft"]
        )

    def test_witness_respects_the_other_requirements(self):
        def cheap(text):
            old = "    require exactCandidate(p)\n    require vacant(p)\n    require verifiedMatch(p)"
            self.assertIn(old, text)
            return text.replace(old, old + "\n    require p.amount <= $500")

        report = judged("accounting.ap", source=cheap)
        proven = [r for r in rows(report, "approval", "PROVEN") if "rule" in r]
        self.assertIn("refuse every such proposal", proven[0]["detail"])

    def test_state_limit_turns_proofs_into_bounds(self):
        report = judged("accounting.ap", states=20)
        self.assertFalse(report["complete"])
        self.assertFalse([p for p in report["properties"] if p["verdict"] == "PROVEN"])
        bounded = [p for p in report["properties"] if p["verdict"] == "BOUNDED"]
        self.assertEqual({p["bound"] for p in bounded}, {"20 states"})

    def test_unlimited_age_after_a_pause_is_a_counterexample(self):
        (ce,) = explorer.found(judged("dinner", source=undated))
        self.assertEqual(ce["property"], "freshness")
        self.assertEqual(
            ce["path"], ["search.selected", "review.verified", "approval.approved"]
        )

    def test_state_with_no_way_out_is_found(self):
        def loop(g, ex):
            clarify = g["nodes"]["clarify"]
            clarify["edges"] = dict.fromkeys(clarify["edges"], "clarify")
            clarify["results"] = {}
            g["nodes"]["wait"]["edges"]["answer"] = "stop"
            g["nodes"]["wait"]["results"].pop("answer")

        (row,) = rows(judged("accounting.ap", loop), "progress")
        self.assertEqual(row["verdict"], "COUNTEREXAMPLE")
        self.assertEqual(row["example"]["code"], "NO_EXIT clarify")
        self.assertEqual(row["example"]["path"], ["load.ambiguous"])

    def test_renaming_changes_paths_but_no_verdict(self):
        nodes = template(y.inputs("accounting.ap")["exports"])["nodes"]
        names = {k: f"step_{i}" for i, k in enumerate(nodes)}

        def shape(report):
            return sorted((p["property"], p["verdict"]) for p in report["properties"])

        self.assertEqual(
            shape(judged("accounting.ap")),
            shape(judged("accounting.ap", lambda g, ex: rename(g, names))),
        )


class Exploration(unittest.TestCase):
    def shortest(self, core, g, depth):
        """Try every path up to a depth, with the host's own transition check."""
        found = {}
        level = [([], g["entry"], 0)]
        for size in range(1, depth + 1):
            following = []
            for path, node, generation in level:
                for tag in g["nodes"][node]["edges"]:
                    result = g["nodes"][node].get("results", {}).get(tag, {})
                    step = dict(tag=tag, generation=generation, cursor=size)
                    try:
                        request = dict(
                            op="validatePath",
                            graph=g,
                            path=[*path, step],
                            patch=result.get("provides", []),
                        )
                        st = core.send(y.canonical(request) + b"\n")
                    except ValueError as e:
                        found.setdefault(str(e).split()[0], size)
                        continue
                    if st["node"] in g["nodes"]:
                        following.append(([*path, step], st["node"], st["generation"]))
            level = following
        # A host refuses these too, but no graph can cause them.
        for code in ("WAIT_ORIGIN", "REPLAN_LIMIT", "PROMPT_LIMIT", "STALE_CURSOR"):
            found.pop(code, None)
        return found

    def test_explorer_agrees_with_trying_every_path(self):
        rng = random.Random(1729)
        core = policy.Core()
        self.addCleanup(core.stop)
        hits = 0
        for name, count, depth in [("dinner", 20, 7), ("accounting.ap", 30, 6)]:
            base = template(y.inputs(name)["exports"])
            edges = [(n, t) for n, v in base["nodes"].items() for t in v["edges"]]
            for node, tag in rng.sample(edges, count):
                to = rng.choice([*base["nodes"], "stop", "report"])
                g = copy.deepcopy(base)
                g["nodes"][node]["edges"][tag] = to
                try:
                    report = judged(name, edge(node, tag, to))
                except ValueError:
                    continue  # Refused before any path is followed.
                explored = {}
                for ce in explorer.found(report):
                    code = ce["code"].split()[0]
                    size = len(ce["path"])
                    if code not in ("GRAPH_EXPANSION", "NO_EXIT") and size <= depth:
                        explored[code] = min(size, explored.get(code, size))
                with self.subTest(name=name, node=node, tag=tag, to=to):
                    self.assertEqual(explored, self.shortest(core, g, depth))
                hits += bool(explored)
        self.assertGreater(hits, 8)

    def test_host_keeps_enough_steps_to_settle_a_write(self):
        g = template(y.inputs("accounting.ap")["exports"])
        (row,) = [
            r
            for r in rows(judged("accounting.ap"), "budget")
            if "CreateDraftBill" in r["claim"]
        ]
        self.assertEqual(row["verdict"], "RUNTIME_CHECK")
        path, generation = [], 0
        for step in row["example"]["path"]:
            node, tag = step.split(".")
            generation += g["nodes"][node]["edges"][tag] == "wait"
            path.append(dict(tag=tag, generation=generation, cursor=len(path) + 1))

        def commit(steps):
            return y.call(
                "validatePath", graph=g, path=steps, patch=["packet", "index"]
            )

        # The same write with steps to spare goes through.
        with self.assertRaisesRegex(ValueError, "RECOVERY_RESERVE draft needs 3"):
            commit(path)
        g["bounds"]["steps"] = str(len(path) + 3)
        self.assertTrue(commit(path)["admitted"])


class Counterexamples(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "accounting.ap"
        shutil.copytree(y.ROOT / "packages/accounting.ap", self.root)
        self.good = (self.root / "exports.json").read_bytes()

    def change(self, *changes):
        ex = json.loads(self.good)
        # The package pins its own assets, which this copy doesn't change.
        for outcome in ex["outcomes"].values():
            outcome.pop("assets", None)
        for c in changes:
            c(template(ex), ex)
        (self.root / "exports.json").write_bytes(y.canonical(ex))
        project.relock(self.root)

    def run_cli(self, *args):
        # A separate process, because the CLI blocks I/O in the one it runs in.
        done = subprocess.run([y.ROOT / "yodel", *args], capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    def test_compile_error_shows_the_path_and_a_route_that_works(self):
        self.change(edge("approve", "approved", "draft"))
        with self.assertRaises(y.CompileError) as e:
            y.call("compile", **policy.sources(self.root))
        ce = e.exception.diagnostics[0]["counterexample"]
        self.assertEqual(
            ce["path"],
            [
                "load.ok",
                "extract.extracted",
                "match.vacantMatch",
                "review.high",
                "approve.approved",
            ],
        )
        self.assertEqual(ce["try"], [dict(edge="approve.approved", to="refresh")])
        self.assertIn("Sending approve.approved to refresh", str(e.exception))
        # The suggestion is a real fix.
        self.change()
        y.call("compile", **policy.sources(self.root))

    def test_saved_counterexample_fails_until_fixed_then_guards_the_fix(self):
        bad = edge("extract", "ambiguous", "match")
        self.change(bad)
        folder = str(self.root)
        code, text = self.run_cli("verify", folder, "--save")
        self.assertEqual(code, 1)
        self.assertIn("load.ok → extract.ambiguous", text)
        (id,) = explorer.saved(self.root)
        # Saving again changes nothing.
        self.assertEqual(explorer.keep(self.root, explorer.verify(self.root)), [id])

        code, text = self.run_cli("test", folder, "--counterexample", id)
        self.assertEqual(code, 1)
        self.assertIn(f"{id} is open: REQUIRES match extraction", text)

        self.change()
        code, text = self.run_cli("test", folder, "--counterexample")
        self.assertEqual((code, json.loads(text)), (0, dict(passed=1)))
        self.assertEqual(self.run_cli("verify", folder)[0], 0)

        self.change(bad)
        with self.assertRaisesRegex(ValueError, "1 of 1 counterexamples failed"):
            explorer.test(self.root)

    def test_renamed_step_makes_a_counterexample_obsolete_not_passed(self):
        self.change(edge("extract", "ambiguous", "match"))
        explorer.keep(self.root, explorer.verify(self.root))
        self.change(lambda g, ex: rename(g, {"extract": "read_invoice"}))
        with self.assertRaisesRegex(ValueError, "obsolete.*no longer has extract"):
            explorer.test(self.root)

    def test_edited_counterexample_is_refused(self):
        self.change(edge("extract", "ambiguous", "match"))
        (id,) = explorer.keep(self.root, explorer.verify(self.root))
        path = self.root / f"counterexamples/{id}.json"
        ce = json.loads(path.read_text())
        path.write_text(json.dumps(dict(ce, path=["load.ok"])))
        with self.assertRaisesRegex(ValueError, "COUNTEREXAMPLE_CHANGED"):
            explorer.test(self.root)
        with self.assertRaisesRegex(ValueError, "COUNTEREXAMPLE_ID"):
            explorer.test(self.root, ["../exports"])

    def test_every_kind_of_counterexample_replays_as_open(self):
        for name, change, source in [
            ("accounting.ap", edge("draft", "uncertain", "stop"), str),
            ("accounting.ap", edge("reconcile", "observed", "match"), str),
            ("accounting.ap", edge("review", "ready", "draft"), str),
            ("inquiry", edge("review", "verified", "review"), str),
            ("dinner", lambda g, ex: None, undated),
        ]:
            found = explorer.found(judged(name, change, source))
            self.assertTrue(found)
            for ce in found:
                with self.subTest(code=ce["code"]):
                    again = judged(name, change, source, counterexample=ce)
                    self.assertEqual(again["status"], "open", again)
                    fixed = judged(name, counterexample=ce)
                    self.assertEqual(fixed["status"], "fixed", fixed)

    def test_policy_without_a_graph_says_so(self):
        with self.assertRaisesRegex(ValueError, "GRAPH_ABSENT"):
            explorer.verify(y.ROOT / "examples/purchase")


if __name__ == "__main__":
    unittest.main()
