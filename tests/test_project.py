"""Starting a project, loading its policy, reading its errors and its changes."""

from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import tempfile
import unittest

import yodel as y
from yodel import project, review

TEMPLATE = y.ROOT / "examples/purchase"
SOURCE = (TEMPLATE / "module.yodel").read_text()


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        with contextlib.chdir(self.root):
            project.start("orders", "purchase")
        self.path = self.root / "orders"

    def edit(self, *edits, file="module.yodel"):
        text = (self.path / file).read_text()
        for old, new in edits:
            assert old in text, old
            text = text.replace(old, new, 1)
        (self.path / file).write_text(text)

    def cli(self, *args, ok=True, cwd=None):
        done = subprocess.run(
            [y.ROOT / "yodel", *args],
            cwd=cwd or self.path,
            capture_output=True,
            text=True,
        )
        self.assertEqual(done.returncode == 0, ok, done.stderr + done.stdout)
        return done.stdout if ok else done.stderr + done.stdout


class Start(Case):
    def test_a_new_project_checks_and_passes_its_cases(self):
        made = json.loads(self.cli("init", "bikes", "--template", "purchase"))
        path = self.path / "bikes"
        self.assertEqual({p.name for p in path.iterdir()}, set(made["files"]))
        self.cli("check", "--strict", cwd=path)
        cases = json.loads((path / "cases.json").read_text())["cases"]
        passed = json.loads(self.cli("test", cwd=path))["passed"]
        self.assertEqual(passed, len(cases))
        self.cli("init", "bikes", "--template", "purchase")  # nothing to do
        (path / "module.yodel").write_text("mine")
        self.cli("init", "bikes", "--template", "purchase", ok=False)
        self.assertEqual((path / "module.yodel").read_text(), "mine")

    def test_hosted_template_renames_the_action_and_passes_strict_checks(self):
        self.cli("init", "shop", "--template", "runner")
        path = self.path / "shop"
        self.cli("check", "--strict", cwd=path)
        self.assertEqual(json.loads(self.cli("test", cwd=path))["passed"], 8)
        with y.load(path, strict_arithmetic=True) as policy:
            contract = policy.exports["connectors"]["Shop"]
            self.assertEqual(contract["mode"], "HOSTED_HTTPS")
            self.assertEqual(
                contract["implementations"]["HostedShop"], "shop.PlaceOrder"
            )

    def test_a_broken_rule_fails_its_case(self):
        self.edit(("require p.total <= $300", "require p.total <= $900"))
        said = self.cli("test", ok=False)
        self.assertIn("1 of 8 cases failed", said)
        self.assertIn("expected DENY from BuyItem.allow.1.require.4", said)

    def test_a_case_cannot_change_something_that_does_not_exist(self):
        self.edit(("candidates.0.item", "candidates.0.itm"), file="cases.json")
        self.assertIn("CASE_PATH", self.cli("test", ok=False))

    def test_the_guide_beside_the_template_works(self):
        guide = (TEMPLATE / "README.md").read_text()
        code = re.search(r"```python\n(.*?)```", guide, re.S)[1]
        said = io.StringIO()
        with contextlib.chdir(self.root), contextlib.redirect_stdout(said):
            exec(code, {})
        self.assertEqual(said.getvalue().split(), re.findall(r"\)  # ([A-Z_]+)", code))

    def test_lock_accepts_changed_exports_and_reports_them(self):
        self.assertEqual(json.loads(self.cli("lock"))["changed"], [])
        self.edit(('"roles": [', '"roles": [\n    "Manager",'), file="exports.json")
        self.assertIn("run yodel lock", self.cli("check", ok=False))
        changed = json.loads(self.cli("lock"))["changed"]
        self.assertEqual([c["package"] for c in changed], ["orders.core"])
        self.assertNotEqual(changed[0]["old"], changed[0]["new"])
        self.cli("check")

    def test_shipped_locks_are_current(self):
        for name in ("dinner", "shopping", "returns", "refund", "inquiry"):
            path = y.directory(name)
            self.assertEqual(
                project.pins(lambda f, path=path: y.read(path, f)),
                json.loads((path / "yodel.lock").read_text()),
            )


class Load(Case):
    def setUp(self):
        super().setUp()
        self.policy = y.load(y.directory("shopping"))
        self.addCleanup(self.policy.close)
        self.snapshot = y.Fixture("BUY03").run()["snapshots"][0]

    def test_a_loaded_policy_decides_like_the_one_shot_functions(self):
        for case in ("BUY01", "BUY03"):
            for snap in y.Fixture(case).run()["snapshots"]:
                self.assertEqual(
                    self.policy.evaluate(snap), y.evaluate("shopping", snap)
                )
                self.assertEqual(
                    self.policy.authorize(snap), y.authorize("shopping", snap)
                )
                self.assertEqual(self.policy.verify(snap), y.verify("shopping", snap))
        self.assertEqual(self.policy.digest, y.compile("shopping")["semanticDigest"])
        self.assertEqual(self.policy.warnings, [])

    def test_threads_share_one_process(self):
        self.policy.authorize(self.snapshot)
        process = self.policy.core.process
        with ThreadPoolExecutor(8) as pool:
            found = pool.map(
                lambda _: self.policy.authorize(self.snapshot)["verdict"], range(200)
            )
            self.assertEqual(set(found), {"NEEDS_APPROVAL"})
        self.assertIs(self.policy.core.process, process)

    def test_a_stopped_process_is_replaced(self):
        self.policy.authorize(self.snapshot)
        os.kill(self.policy.core.process.pid, signal.SIGKILL)
        self.assertEqual(
            self.policy.authorize(self.snapshot)["verdict"], "NEEDS_APPROVAL"
        )

    def test_a_slow_request_times_out_without_answering_the_next_one(self):
        self.policy.authorize(self.snapshot)
        os.kill(self.policy.core.process.pid, signal.SIGSTOP)
        self.policy.core.timeout = 0.2
        with self.assertRaises(TimeoutError):
            self.policy.authorize(self.snapshot)
        self.policy.core.timeout = 15
        state = dict(self.snapshot, prohibited=True)
        self.assertEqual(self.policy.authorize(state)["verdict"], "DENY")

    def test_a_refused_snapshot_leaves_the_process_usable(self):
        with self.assertRaisesRegex(ValueError, "SNAPSHOT_FIELD"):
            self.policy.authorize(dict(self.snapshot, aprovals=[]))
        with self.assertRaises(ValueError):
            self.policy.ask("nonsense")
        self.assertEqual(
            self.policy.authorize(self.snapshot)["verdict"], "NEEDS_APPROVAL"
        )

    def test_a_forked_child_starts_its_own_process(self):
        self.policy.authorize(self.snapshot)
        parent = self.policy.core.process.pid
        out, into = os.pipe()
        child = os.fork()
        if not child:
            verdict = self.policy.authorize(self.snapshot)["verdict"]
            own = self.policy.core.process.pid != parent
            self.policy.close()
            os.write(into, f"{verdict} {own}".encode())
            os._exit(0)
        os.waitpid(child, 0)
        self.assertEqual(os.read(out, 100), b"NEEDS_APPROVAL True")
        os.close(out)
        os.close(into)
        self.policy.authorize(self.snapshot)
        self.assertEqual(self.policy.core.process.pid, parent)

    def test_a_folder_or_one_file_can_be_loaded(self):
        with y.load(self.path) as policy:
            digest = policy.digest
        shutil.copy(self.path / "module.yodel", self.path / "next.yodel")
        with y.load(self.path / "next.yodel") as policy:
            self.assertEqual(policy.digest, digest)
        with self.assertRaises(FileNotFoundError):
            y.load(self.root)

    def test_usage_facts_and_approvals_reject_unknown_names(self):
        now = "2027-01-04T18:00:00.000Z"
        for wrong in (
            lambda: self.policy.usage(wirtes=0),
            lambda: self.policy.fact("Curent", [], at=now),
            lambda: self.policy.approval({}, "Buyer", at=now),
        ):
            with self.assertRaises(ValueError):
                wrong()


class Examples(unittest.TestCase):
    def test_the_checkout_helper_behaves_as_the_integration_guide_says(self):
        helper = runpy.run_path(str(y.ROOT / "examples/checkout_replay.py"))
        policy = self.enterContext(y.load(y.ROOT / "packages/shopping"))
        for case, first, total, last in [
            ("BUY01", "ALLOW", "250", "ACHIEVED"),
            ("BUY03", "NEEDS_APPROVAL", "250.01", "ACHIEVED"),
            ("BUY05", "NEEDS_APPROVAL", "270", "NEEDS_APPROVAL"),
        ]:
            with self.subTest(case=case):
                host = helper["Checkout"](policy, case)
                verdict, review = host.check("QuoteA")
                self.assertEqual((verdict, review["terms"]["total"]), (first, total))
                self.assertEqual(host.check("Other"), ("DENY", None))
                if verdict == "NEEDS_APPROVAL":
                    host.respond(review, True)
                self.assertEqual(host.finish("QuoteA"), last)


class Errors(Case):
    def problems(self, *edits):
        self.edit(*edits)
        with self.assertRaises(y.CompileError) as caught:
            y.load(self.path)
        return caught.exception

    def test_every_independent_mistake_is_reported_with_its_place(self):
        error = self.problems(
            ("p.item == t.item", "p.itm == t.item"),
            ("require p.total <= $300", "require p.total <= 300"),
        )
        places = [(d["code"], d["line"], d["column"]) for d in error.diagnostics]
        lines = SOURCE.replace("p.item == t.item", "p.itm == t.item").splitlines()
        first = next(i for i, x in enumerate(lines, 1) if "p.itm" in x)
        second = next(i for i, x in enumerate(lines, 1) if "p.total <= $300" in x)
        self.assertEqual(
            places,
            [
                ("FIELD", first, lines[first - 1].index("itm") + 1),
                ("TYPE", second, lines[second - 1].index("$300") + 1),
            ],
        )
        self.assertIn("Did you mean item?", str(error))
        self.assertIn("as in $300", str(error))

    def test_common_slips_come_with_a_fix(self):
        for old, new, code, hint in [
            ("p.quantity == 1", "p.quantity = 1", "SYNTAX", "=="),
            ("acquire Once", "aquire Once", "SYNTAX", "acquire"),
            ("require p.item", "requires p.item", "REMOVED", "manifest"),
            ("require p.item", "requir p.item", "SYNTAX", "require"),
            ("e.accepted and", "e.accepted &&", "TOKEN", "and"),
            ("== Current(p.intent)", "== Curent(p.intent)", "NAME", "Current"),
            ("confirm Placed", "confirm Place", "NAME", "Placed"),
            ("require history", "invariant history", "REMOVED", "require"),
            ("fact Current", "fact Shop", "SHADOW", "Shop"),
        ]:
            with self.subTest(new=new):
                error = self.problems((old, new))
                self.assertIn(code, error.diagnostics[0]["code"])
                self.assertIn(hint, error.diagnostics[0]["hint"])
                self.assertIsNotNone(error.diagnostics[0].get("line"))
                (self.path / "module.yodel").write_text(
                    SOURCE.replace("purchase.core", "orders.core")
                )

    def test_the_command_line_shows_the_line(self):
        self.edit(("p.quantity == 1", "p.quantity = 1"))
        said = self.cli("check", ok=False)
        self.assertRegex(said, r"^module\.yodel:\d+:\d+: SYNTAX")
        self.assertIn("require p.quantity = 1", said)


class Changes(Case):
    def rows(self, *edits):
        old = y.call("compile", **project_sources(self.path))
        changed = project_sources(self.path)
        before, exports = changed["source"], changed["exports"]
        for a, b in edits:
            assert a in changed["source"], a
            changed["source"] = changed["source"].replace(a, b, 1)
        new = y.call("compile", **changed)
        return review.compare(
            review.Side(old, before, exports),
            review.Side(new, changed["source"], exports),
        )

    def test_each_change_says_which_way_it_moved(self):
        for old, new, effect in [
            ("p.total <= $300", "p.total <= $301", "looser"),
            ("p.total <= $300", "p.total < $300", "tighter"),
            ("p.total <= $300", "p.total <= $300 or p.quantity == 1", "looser"),
            ("        require p.quantity == 1\n", "", "looser"),
            ("require p.quantity == 1", 'require p.quantity == 1 require p.id != ""', "tighter"),
            ("p.quantity == 1", "p.quantity == 2", "unclear"),
            ("spend: $300", "spend: $299", "tighter"),
            ("writes: 1 ", "", "looser"),
            ("writes: 1 ", "writes: 1 reads: 4 ", "tighter"),
            ("15m", "16m", "looser"),
            ("15m", "14m", "tighter"),
            ("p.total > $100", "p.total > $99", "tighter"),
            ("p.total > $100", "p.total > $101", "looser"),
            ("expires 30m", "expires 31m", "looser"),
            ("suppress 24h", "suppress 1h", "looser"),
            ("prefer p.delivery <= 3d", "prefer p.delivery <= 4d", "unclear"),
            (" and e.charged == p.total", "", "looser"),
            ("require history.clear", "require history.clear or history.verified", "looser"),
        ]:  # fmt: skip
            with self.subTest(new=new):
                rows = self.rows((old, new))
                self.assertEqual([r["effect"] for r in rows], [effect], rows)
                self.assertNotEqual(rows[0]["old"], rows[0]["new"])

    def test_a_yes_to_fewer_terms_is_looser(self):
        with open(self.path / "module.yodel", "a") as out:
            out.write("\ncontract Terms version 1 for p: Offer {\n")
            out.write("    p.intent p.item p.quantity p.total\n}\n")
        rows = self.rows(("expires 30m", "bind Terms expires 30m"))
        self.assertEqual([r["effect"] for r in rows], ["looser"], rows)

    def test_a_changed_definition_is_shown_under_the_rules_that_use_it(self):
        self.edit(("p.total <= $300", "p.total <= Cap and small(p)"))
        with open(self.path / "module.yodel", "a") as out:
            out.write("\nconst Cap = $300\n")
            out.write("function small(o: Offer) { few(o) }\n")
            out.write("function few(o: Offer) { o.quantity <= 2 }\n")
        for old, new in [("$300\n", "$400\n"), ("<= 2", "<= 3")]:
            rows = self.rows(
                (old, new) if "$" not in old else ("Cap = $300", "Cap = $400")
            )
            self.assertEqual([r["effect"] for r in rows], ["looser"])
            [[before, after]] = rows[0]["because"]
            self.assertIn(old.strip(), before)
            self.assertIn(new.strip(), after)
            self.assertIn(f"    + {after}", review.render(rows))

    def test_a_longer_expiry_cannot_hide_behind_a_lower_threshold(self):
        rows = self.rows(("$100", "$50"), ("expires 30m", "expires 60m"))
        self.assertEqual([r["effect"] for r in rows], ["unclear"])

    def test_adding_a_rule_does_not_make_the_rest_look_changed(self):
        rows = self.rows(
            (
                "        require p.intent",
                '        require p.id != ""\n        require p.intent',
            )
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["new"], 'require p.id != ""')

    def test_wording_that_changes_nothing_is_not_a_change(self):
        for edit in [
            ("// What the shop", "/* What */ // the shop"),
            ("goal BuyItem for t: Request {", "goal BuyItem for t:Request{\n"),
        ]:
            self.assertEqual(self.rows(edit), [])

    def other(self, key, value):
        rule = ["Bool", "path", "x"]
        if key in ("require", "confirm", "invariant"):
            return [["other", rule]]
        if key == "suppress":
            return ["Duration", "lit", "9"]
        if key == "budget":
            return dict(x=["Int64", "lit", "1"])
        return type(value)() if isinstance(value, (list, dict)) and value else ["other"]

    def test_nothing_the_program_contains_escapes_review(self):
        """Whatever differs in the compiled rules gives at least one row."""
        source = y.inputs("shopping")
        old = y.call("compile", **source)
        base = review.Side(old, source["source"], source["exports"])
        decls = old["semantic"]["decls"]
        for id, d in decls.items():
            for key in d.keys() - {"kind"}:
                with self.subTest(id=id, key=key):
                    new = json.loads(json.dumps(old))
                    new["semantic"]["decls"][id][key] = self.other(key, d[key])
                    rows = review.compare(
                        base, review.Side(new, source["source"], source["exports"])
                    )
                    self.assertTrue(rows)

    def test_the_command_line_can_stop_a_looser_policy(self):
        shutil.copy(self.path / "module.yodel", self.path / "new.yodel")
        self.assertIn("No rule changed", self.cli("diff", ".", "new.yodel"))
        self.cli("diff", ".", "new.yodel", "--fail-on", "unclear")
        self.edit(("<= $300", "<= $400"), file="new.yodel")
        said = self.cli("diff", ".", "new.yodel")
        self.assertIn("Looser (1)", said)
        self.assertIn("- require p.total <= $300", said)
        self.assertIn("+ require p.total <= $400", said)
        said = self.cli("diff", ".", "new.yodel", "--fail-on", "looser", ok=False)
        self.assertIn("Looser (1)", said)
        found = json.loads(self.cli("diff", ".", "new.yodel", "--json"))
        self.assertTrue(found["reviewRequired"])
        self.assertFalse(found["approvalTransfers"])

    def test_changed_exports_are_part_of_the_review(self):
        other = self.root / "other"
        shutil.copytree(self.path, other)
        exports = json.loads((other / "exports.json").read_text())
        exports["connectors"]["Shop"]["costs"]["writes"] = "2"
        (other / "exports.json").write_text(json.dumps(exports))
        self.cli("lock", cwd=other)
        said = self.cli("diff", ".", str(other))
        self.assertIn("exports.connectors.Shop", said)


def project_sources(path):
    from yodel.policy import sources

    return sources(path)


if __name__ == "__main__":
    unittest.main()
