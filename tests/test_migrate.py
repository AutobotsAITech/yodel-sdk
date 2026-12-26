"""`yodel migrate` brings a language 2.0 policy up to date, or says what its author must decide."""

import contextlib
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import yodel as y
from yodel import layout, migrate, project
from yodel.policy import sources

PURCHASE = y.ROOT / "examples/purchase"
OLD = """language 2.0
import purchase.core

// Limits on everything this policy allows.
policy Limits {
    invariant history.clear // nothing from an earlier attempt is unresolved
    budget { writes: 1 spend: $300 elapsedSeconds: 7200 lookups: 3 }
}

goal BuyItem for t: Request {
    subject t.subject
    apply Limits
    allow PlaceOrder as p {
        track p.id
        require p.intent == t.subject
        require p.item == t.item
        require p.quantity == 1
        require p.total <= $300
        prefer p.delivery <= 3d
    }
    prohibit Refund
    confirm history.verified
}

action PlaceOrder for p: Offer observes e: Order {
    authority Buy
    execution { profile SingleAttempt maxAttempts 1 retries 0 onUnknown reconcile }
    require fresh(Current(p.intent), 15m)
    approval Buyer when p.total > $100 {
        bind all
        expires 30m uses 1
    }
    acquire Once(p.intent)
    confirm Placed(p, e)
}

fact Current for intent: EntityRef<Purchase> returns Offer from Catalog
claim Once(intent: Purchase) { suppress 24h }

// What the shop's receipt has to show.
evidence Placed for p: Offer observes e: Order {
    issuer Shop
    require e matches p on intent, item
    confirm e.accepted and e.charged == p.total
}
"""
NEW = """language 2.1
import purchase.core

goal BuyItem for t: Request {
    subject t.subject
    // Limits on everything this policy allows.
    require history.clear // nothing from an earlier attempt is unresolved
    budget { writes: 1 spend: $300 elapsed: 2h }
    allow PlaceOrder as p {
        require p.intent == t.subject
        require p.item == t.item
        require p.quantity == 1
        require p.total <= $300
        prefer p.delivery <= 3d
    }
}

action PlaceOrder for p: Offer {
    require fresh(Current(p.intent), 15m)
    approval Buyer when p.total > $100 {
        expires 30m
    }
    acquire Once(p.intent)
    confirm Placed
}

fact Current for intent: Purchase returns Offer from Catalog
claim Once(intent: Purchase) { suppress 24h }

// What the shop's receipt has to show.
evidence Placed for p: Offer observes e: Order {
    issuer Shop
    require e matches p on intent, item
    require e.accepted and e.charged == p.total
}
"""
FRESH = "require fresh(Current(p.intent), 15m)"


def rewritten(*edits, exports=None):
    source = OLD
    for old, new in edits:
        assert old in source, old
        source = source.replace(old, new, 1)
    given = exports or sources(PURCHASE)["exports"]
    return migrate.rewrite(source, given)


class Rewrites(unittest.TestCase):
    def compiled(self, source):
        return y.call("compile", **dict(sources(PURCHASE), source=source))

    def test_an_old_policy_keeps_its_rules_and_comments(self):
        new, notes = rewritten()
        self.assertEqual(new, NEW)
        self.assertEqual(len(notes), 2)
        self.assertIn("prohibit Refund", notes[0])
        self.assertIn("lookups", notes[1])
        self.compiled(new)

    def test_a_current_policy_stays_as_it_is(self):
        self.assertEqual(rewritten()[0], migrate.rewrite(NEW)[0])
        given = sources(PURCHASE)
        for path in (*y.ROOT.glob("examples/*/module.yodel"), *y.ROOT.glob("packages/*/module.yodel")):  # fmt: skip
            with self.subTest(path=path):
                text = path.read_text()
                self.assertEqual(migrate.rewrite(text, given["exports"]), (text, []))

    def test_each_word_becomes_what_it_stood_for(self):
        terms = "bind material { p.id p.intent p.item p.quantity p.total }"
        for old, new, expected in [
            ("bind all", terms, ["contract PlaceOrderTerms version 1", "bind PlaceOrderTerms"]),
            (FRESH, FRESH + "\n    require present(p.id)", ["require (p.id is known)"]),
            (FRESH, FRESH + "\n    require known(p.id)", ["require (p.id is known)"]),
            ("fact Current", "param Most: USD = $300\n\nfact Current", ["param Most = $300"]),
        ]:  # fmt: skip
            with self.subTest(new=new):
                made, _ = rewritten((old, new))
                for text in expected:
                    self.assertIn(text, made)

    def test_a_requirement_becomes_a_function(self):
        block = """requirement Quote for p: Offer {
    either { need Current(p.intent) fresh 15m } or { need Backup(p.intent) fresh 5m }
}

fact Current"""
        made, _ = rewritten((FRESH, "satisfy Quote(p)"), ("fact Current", block))
        self.assertIn("require Quote(p)", made)
        self.assertIn("function Quote(p: Offer) {", made)
        both = "fresh(Current(p.intent), 15m) or fresh(Backup(p.intent), 5m)"
        self.assertIn(both, made)
        with_backup = (
            made + "\nfact Backup for intent: Purchase returns Offer from Catalog\n"
        )
        self.compiled(with_backup)

    def test_a_choice_beside_another_requirement_keeps_both(self):
        def need(fact):
            return f"need {fact}(p.intent) fresh 1m"

        def fresh(fact):
            return f"fresh({fact}(p.intent), 1m)"

        a, b, c, d = "ABCD"
        choice = f"either {{ {need(a)} {need(b)} }} or {{ {need(c)} }}"
        either = f"(({fresh(a)} and {fresh(b)}) or {fresh(c)})"
        swapped = f"either {{ {need(c)} }} or {{ {need(a)} {need(b)} }}"
        for body, expected in [
            (f"{choice} {need(d)}", f"{either} and {fresh(d)}"),
            (f"{need(d)} {choice}", f"{fresh(d)} and {either}"),
            (
                f"{swapped} {need(d)}",
                f"({fresh(c)} or ({fresh(a)} and {fresh(b)})) and {fresh(d)}",
            ),
            (f"either {{ {choice} {need(d)} }} or {{ {need(c)} }}",
             f"({either} and {fresh(d)}) or {fresh(c)}"),
        ]:  # fmt: skip
            with self.subTest(body):
                made, _ = rewritten(
                    (FRESH, "satisfy Quote(p)"),
                    (
                        "fact Current",
                        f"requirement Quote for p: Offer {{ {body} }}\n\nfact Current",
                    ),
                )
                self.assertIn(f"{{\n    {expected}\n}}", made)
                facts = "".join(
                    f"\nfact {f} for intent: Purchase returns Offer from Catalog\n"
                    for f in "ABCD"
                )
                self.compiled(made + facts)

    def test_a_prohibition_never_disappears_from_an_allowed_action(self):
        budget = "budget { writes: 1 spend"
        for old, new, owner in [
            ("prohibit Refund", "prohibit PlaceOrder", "goal BuyItem"),
            ("prohibit Refund", "prohibit purchase.core.PlaceOrder", "goal BuyItem"),
            (budget, "prohibit PlaceOrder\n    " + budget, "policy Limits"),
        ]:
            with self.subTest(new=new):
                said = f"^MIGRATE .*allows PlaceOrder, which {owner} prohibits"
                with self.assertRaisesRegex(migrate.Manual, said):
                    rewritten((old, new))
        # What the package excludes stays off limits, so there is nothing to say.
        ex = dict(sources(PURCHASE)["exports"], excluded=["Refund", "PlaceOrder"])
        self.assertEqual(len(rewritten(exports=ex)[1]), 1)
        made, _ = rewritten(("prohibit Refund", "prohibit PlaceOrder"), exports=ex)
        with self.assertRaisesRegex(ValueError, "ACTION_EXCLUDED PlaceOrder"):
            spec = dict(sources(PURCHASE), source=made, exports=ex)
            spec["lock"][ex["module"]]["semanticDigest"] = y.digest(ex)
            y.call("compile", **spec)

    def test_only_an_approval_that_always_applies_replaces_another(self):
        budget = "budget { writes: 1 spend"
        always = (budget, "approval Buyer before PlaceOrder\n    " + budget)
        for condition in ("when p.total > $100", "when p.total > $0"):
            with self.assertRaisesRegex(migrate.Manual, "asks Buyer before PlaceOrder"):
                rewritten(always, ("when p.total > $100", condition))
        with self.assertRaisesRegex(migrate.Manual, "asks Buyer before PlaceOrder"):
            rewritten(always, ("approval Buyer when", "approval large: Buyer when"))
        made, _ = rewritten(
            always, ("approval Buyer when p.total > $100", "approval Buyer")
        )
        self.assertIn("approval Buyer {", made)
        self.assertNotIn("before PlaceOrder", made)
        self.compiled(made)

    def test_what_only_the_author_can_decide_is_refused(self):
        limits = "budget { writes: 1 spend: $300 elapsedSeconds: 7200 lookups: 3 }"
        for old, new, said in [
            ("onUnknown reconcile", "onUnknown hold", "holds an unknown outcome"),
            ("confirm Placed(p, e)", "confirm Placed(p, e) and e.accepted", "confirms more"),
            (FRESH, "require value(p.id) == p.item", "value"),
            (FRESH, "require verified(p)", "verified"),
            (limits, limits + "\n    approval Buyer before Other", "asks Buyer before Other"),
            ("subject t.subject", "subject t.subject budget { writes: 2 }", "several budgets"),
            ("7200", "Longest", "length of time"),
            ("apply Limits", "apply Nothing", "no policy Nothing"),
            ("claim Once", "decision D for o: Offer { waits Wait until o.at => Stop }\nclaim Once", "waits"),
            ("claim Once", "record Offer { total trust model }\nclaim Once", "ranking"),
            ("claim Once", "record Offer { total freshness 5m }\nclaim Once", "age"),
        ]:  # fmt: skip
            with self.subTest(new=new):
                with self.assertRaisesRegex(migrate.Manual, "^MIGRATE .*" + said):
                    rewritten((old, new))

    def test_words_inside_text_and_comments_are_left_alone(self):
        note = '// policy Limits { invariant x }\n    require p.id != "authority Buy uses 1"'
        made, _ = rewritten((FRESH, note))
        self.assertIn(note, made)

    def test_a_field_can_have_the_name_of_an_old_word(self):
        rule = "require p.policy == t.track and p.authority == t.material"
        self.assertIn(rule, rewritten((FRESH, rule))[0])


class Projects(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with contextlib.chdir(Path(folder.name).resolve()):
            project.start("orders", "purchase")
        self.root = Path(folder.name).resolve() / "orders"
        old = OLD.replace("purchase.core", "orders.core")
        (self.root / "module.yodel").write_text(old)
        exports = json.loads((self.root / "exports.json").read_text())
        exports["authorities"] = ["Buy"]
        (self.root / "exports.json").write_text(json.dumps(exports))
        raw = (self.root / "exports.json").read_bytes()
        lock = json.loads((self.root / "yodel.lock").read_text())
        lock["orders.core"]["rawDigest"] = hashlib.sha256(raw).hexdigest()
        (self.root / "yodel.lock").write_text(json.dumps(lock))

    def cli(self, *args):
        return subprocess.run(
            [y.ROOT / "yodel", *args], capture_output=True, text=True, cwd=self.root
        )

    def files(self):
        return {p.name: p.read_bytes() for p in self.root.iterdir() if p.is_file()}

    def test_the_command_moves_a_whole_project(self):
        before = self.files()
        self.assertNotEqual(self.cli("fmt", "--check").returncode, 0)
        self.assertEqual(self.files(), before)
        self.assertIn("yodel migrate", self.cli("check").stderr)
        self.assertNotEqual(self.cli("fmt").returncode, 0)
        preview = self.cli("migrate")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        for name in ("module.yodel", "exports.json", "yodel.lock"):
            self.assertIn(name, preview.stdout)
        self.assertEqual(self.files(), before)
        done = self.cli("migrate", "--apply")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("lookups", done.stdout)
        source = (self.root / "module.yodel").read_text()
        self.assertEqual(
            source, layout.tidy(NEW.replace("purchase.core", "orders.core"))
        )
        exports = json.loads((self.root / "exports.json").read_text())
        self.assertNotIn("authorities", exports)
        for command in (["check"], ["fmt", "--check"]):
            again = self.cli(*command)
            self.assertEqual(again.returncode, 0, again.stderr)
        verdicts = self.cli("test")
        # Every verdict is the same. The age still stands in the action, so the one
        # case that names its rule has to name another.
        self.assertIn("1 of 8 cases failed", verdicts.stderr)
        self.assertIn(
            "expected NEEDS_EVIDENCE from Current.fresh, "
            "got NEEDS_EVIDENCE from PlaceOrder.require.1",
            verdicts.stderr,
        )

    def test_a_refusal_changes_nothing(self):
        path = self.root / "module.yodel"
        path.write_text(
            path.read_text().replace("onUnknown reconcile", "onUnknown hold")
        )
        before = self.files()
        done = self.cli("migrate", "--apply")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("MIGRATE", done.stderr)
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
