"""Shorter ways to write a policy mean exactly what they stand for.

`LONG` spells everything out and `SHORT` doesn't. They have to give the same program, so
nothing here can make a policy looser. Mentions are new, and have tests of their own.
"""

import tempfile
import unittest
from pathlib import Path

import jsonschema
import yodel as y
from yodel import cases, layout, review
from yodel.builder import Allow, Approval, Mention
from yodel.sdk import EXPORTS, pin

NOW = "2027-03-01T15:00:00.000Z"
LOAD, DRIVER = "EntityRef<Load>", "EntityRef<Driver>"
PROOF = "AtomicGuard AuthoritativeProof IntentCoverage OperationLookup".split()


def exports():
    def writes(action):
        return dict(
            mode="SIMULATION_ONLY",
            profile="SingleAttempt",
            effect=["external", "irreversible", "write"],
            requires=[f"deals.core.{c}" for c in PROOF],
            implementations={"Synthetic" + action: f"deals.{action}"},
            costs=dict(writes="1"),
            permittedFields=["load", "total"],
        )

    receipt = dict(operation="Text", load=LOAD, total="USD", done="Bool")
    return {k: v.copy() for k, v in EXPORTS.items()} | dict(
        module="deals.core",
        version="1.0.0",
        entities=["Driver", "Load"],
        roles=["Boss", "Owner"],
        enums=dict(Risk=["Low", "Blocked"]),
        issuers=dict(Board="Posting", Bids="Bid", Bookings="Booked", People="Limits"),
        connectors={a + "Provider": writes(a) for a in ("PlaceBid", "BookLoad")},
        records=dict(
            History=dict(clear="Bool", verified="Bool"),
            Request=dict(
                load=LOAD,
                driver=DRIVER,
                most="Optional<Decimal>",
                broker="Optional<Text>",
            ),
            Deal=dict(id="Text", load=LOAD, driver=DRIVER, broker="Text", total="USD"),
            Posting=dict(
                load=LOAD,
                broker="Text",
                price="Optional<USD>",
                miles="Optional<Decimal>",
                deadhead="Decimal",
                risk="Optional<Risk>",
            ),
            Limits=dict(driver=DRIVER, most="Optional<Decimal>", declined="List<Text>"),
            Bid=receipt,
            Booked=receipt,
        ),
    )


HEAD = """language 2.1
import deals.core
"""
ENDS = """
evidence BidPlaced for d: Deal observes b: Bid {
    issuer Bids
    require b.load == d.load
    require b.done and b.total == d.total
}

evidence LoadBooked for d: Deal observes b: Booked {
    issuer Bookings
    require b.load == d.load
    require b.done and b.total == d.total
}
"""
LONG = (
    HEAD
    + """
const Absurd = $100

function sane(d: Deal, p: Posting) { d.total < Absurd * p.miles }

goal WinLoad for t: Request {
    subject t.load
    require settled: history.clear because "Unsettled."
    budget { writes: 1 elapsed: 1440m }
    allow PlaceBid as d {
        require asked: d.load == t.load and d.driver == t.driver because "Another load."
        require near: match t.most is known {
            true => Posting(t.load).deadhead <= t.most,
            false => Limits(t.driver).most is unknown or Posting(t.load).deadhead <= Limits(t.driver).most
        } because "Too far."
        require believable: sane(d, Posting(t.load)) when Posting(t.load).miles is known because "Typo?"
        require listed: d.total >= Posting(t.load).price when Posting(t.load).price is known
            because "Too low."
    }
    allow BookLoad as d {
        require asked: d.load == t.load and d.driver == t.driver because "Another load."
        require near: match t.most is known {
            true => Posting(t.load).deadhead <= t.most,
            false => Limits(t.driver).most is unknown or Posting(t.load).deadhead <= Limits(t.driver).most
        } because "Too far."
        require believable: sane(d, Posting(t.load)) when Posting(t.load).miles is known because "Typo?"
        require atListed: Posting(t.load).price is known and d.total == Posting(t.load).price
            because "Not the listed price."
    }
    confirm history.verified
}

fact Posting for load: EntityRef<Load> returns Posting from Board
fact Limits for driver: EntityRef<Driver> returns Limits from People
claim Bidding(load: EntityRef<Load>) { suppress 10m }

action PlaceBid for d: Deal {
    require wanted: not (d.broker in Limits(d.driver).declined) because "Declined."
    require freshPosting: fresh(Posting(d.load), 5m) because "Old posting."
    require freshLimits: fresh(Limits(d.driver), 24h) because "Old profile."
    approval Owner { expires 15m }
    acquire Bidding(d.load)
    confirm BidPlaced
}

action BookLoad for d: Deal {
    require wanted: not (d.broker in Limits(d.driver).declined) because "Declined."
    require freshPosting: fresh(Posting(d.load), 5m) because "Old posting."
    require freshLimits: fresh(Limits(d.driver), 24h) because "Old profile."
    approval Owner { expires 15m }
    acquire Bidding(d.load)
    confirm LoadBooked
}
"""
    + ENDS
)
FACTS = """
const Absurd = $100

function sane(d: Deal, p: Posting) { d.total < Absurd * p.miles }

fact Posting for load: Load returns Posting from Board
fact Limits for driver: Driver returns Limits from People
"""
AGES = """    require freshPosting: fresh(Posting(d.load), 5m) because "Old posting."
    require freshLimits: fresh(Limits(d.driver), 24h) because "Old profile."
"""
RULES = (
    """
goal WinLoad for t: Request {
    subject t.load
    require settled: history.clear because "Unsettled."
    budget { writes: 1 elapsed: 24h }
    let post = Posting(t.load)
    let limits = Limits(t.driver)
    allow PlaceBid, BookLoad as d {
        require asked: d matches t on load, driver because "Another load."
        require near: NEAR because "Too far."
        require believable: sane(d, post) when post.miles is known because "Typo?"
    }
    allow PlaceBid as d {
        require listed: d.total >= post.price when post.price is known because "Too low."
    }
    allow BookLoad as d {
        require atListed: post.price is known and d.total == post.price
            because "Not the listed price."
    }
    confirm history.verified
}

claim Bidding(load: Load) { suppress 10m }

action PlaceBid, BookLoad for d: Deal {
    require wanted: not (d.broker in Limits(d.driver).declined) because "Declined."
AGES    approval Owner { expires 15m }
    acquire Bidding(d.load)
}

action PlaceBid for d: Deal { confirm BidPlaced }
action BookLoad for d: Deal { confirm LoadBooked }
""".replace(
        "NEAR",
        """match t.most is known {
            true => post.deadhead <= t.most,
            false => limits.most is unknown or post.deadhead <= limits.most
        }""",
    ).replace("AGES", AGES)
    + ENDS
)
SHORT = HEAD + FACTS + RULES
# The same, with each age where the fact is declared.
AGED = (
    SHORT.replace(AGES, "")
    .replace("from Board", 'from Board fresh 5m because "Old posting."')
    .replace("from People", 'from People fresh 24h because "Old profile."')
)


def request(source, includes=None):
    ex = exports()
    more = dict(includes=includes) if includes else {}
    return (
        dict(
            module="deals", source=source, file="module.yodel", exports=ex, lock=pin(ex)
        )
        | more
    )


def compiled(source, includes=None):
    return y.call("compile", **request(source, includes))


def warned(built):
    return {(c["code"], c["rule"]) for c in built["checks"] if c["result"] == "WARNING"}


def ref(kind, id):
    return dict(id=id, type=kind, tenant="t", catalog="c")


L, D = ref("Load", "L1"), ref("Driver", "D1")


class Case(unittest.TestCase):
    def same(self, short, long, **more):
        a, b = compiled(short, **more), compiled(long)
        self.assertEqual(a["semantic"]["decls"], b["semantic"]["decls"])
        self.assertEqual(a["semanticDigest"], b["semanticDigest"])
        self.assertEqual(a["messages"], b["messages"])
        return a

    def swap(self, *edits, source=SHORT):
        for old, new in edits:
            self.assertIn(old, source)
            source = source.replace(old, new, 1)
        return source

    def refuses(self, code, *edits, hint=None, source=SHORT):
        with self.assertRaisesRegex(y.CompileError, code) as caught:
            compiled(self.swap(*edits, source=source))
        first = caught.exception.diagnostics[0]
        self.assertIsNotNone(first.get("line"), first)
        self.assertIn(hint or "", first["hint"] or "")
        return first

    def judge(self, source, action="PlaceBid", total="2400", yes=(), **posting):
        """What a decision says about one deal, and the answer it came with."""
        row = dict(
            load=L, broker="B", price="2360", miles="967", deadhead="45", risk=None
        )
        limits = dict(driver=D, most="200", declined=[])
        deal = dict(id="1", load=L, driver=D, broker="B", total=total)
        ask = dict(load=L, driver=D, most=None, broker=None)
        observed = posting.pop("observed", NOW)
        ask |= {k[4:]: posting.pop(k) for k in [*posting] if k.startswith("ask_")}
        with y.Policy(compiled(source), exports()) as p:
            snapshot = p.snapshot(
                tenant="t", principal="D1", request=ask, candidates=[deal],
                history=dict(clear=True, verified=False), now=NOW,
                deadline="2027-03-02T15:00:00.000Z", trusted=True, usage=p.usage(),
                facts=dict(
                    Posting=p.fact("Posting", [row | posting], at=observed),
                    Limits=p.fact("Limits", [limits], at=NOW),
                ),
                approvals=yes, action=f"deals.{action}",
            )  # fmt: skip
            found = p.evaluate(snapshot)
            return found | dict(
                rules=[
                    r["rule"].rsplit(".", 1)[-1] for r in p.reasons(found["decision"])
                ],
                told=p.mentions(found),
                yes=p.approval(found, "Owner", at=NOW),
                verdict=found["decision"]["verdict"],
            )


class Same(Case):
    def test_the_short_policy_is_the_long_one(self):
        built = self.same(SHORT, LONG)
        self.assertEqual(warned(built) - warned(compiled(LONG)), set())
        self.assertLess(len(SHORT), len(LONG) * 0.8)

    def test_it_decides_the_same(self):
        for action, total, verdict in [
            ("PlaceBid", "2400", "NEEDS_APPROVAL"),
            ("PlaceBid", "2359", "DENY"),
            ("BookLoad", "2360", "NEEDS_APPROVAL"),
            ("BookLoad", "2400", "DENY"),
        ]:
            for source in (SHORT, LONG):
                with self.subTest(action=action, total=total):
                    found = self.judge(source, action, total)
                    self.assertEqual(found["verdict"], verdict)

    def test_shared_declarations_can_be_included(self):
        shared = "// For every policy\n" + FACTS + "\nconst Unused = $5\n"
        source = HEAD + 'include "../common.yodel"\n' + RULES
        built = self.same(source, LONG, includes={"../common.yodel": shared})
        span = built["sourceMap"]["deals.Posting"]
        self.assertEqual(span["file"], "../common.yodel")
        self.assertNotIn("deals.Unused", built["sourceMap"])
        self.assertNotIn(("UNUSED", "deals.Unused"), warned(built))

    def test_an_error_in_an_included_file_points_there(self):
        source = HEAD + 'include "../common.yodel"\n' + RULES
        for old, new, code in [
            ("Absurd = $100", "Absurd = ", "SYNTAX|DECLARATION"),
            ("Absurd = $100", "Absurd = %", "TOKEN"),
            ("from Board", "from Bored", "NAME_UNKNOWN"),
            (
                "const Absurd",
                "action X for d: Deal { confirm BidPlaced }\nconst Absurd",
                "INCLUDE_KIND",
            ),
        ]:
            with self.subTest(new=new):
                shared = {"../common.yodel": FACTS.replace(old, new)}
                with self.assertRaisesRegex(y.CompileError, code) as caught:
                    compiled(source, shared)
                files = {d["file"] for d in caught.exception.diagnostics}
                self.assertIn("../common.yodel", files)
        with self.assertRaisesRegex(y.CompileError, "INCLUDE_MISSING"):
            compiled(source)

    def test_a_file_is_included_from_this_folder_or_the_one_above(self):
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp).resolve()
            (top / "policies/deals").mkdir(parents=True)
            (top / "policies/common.yodel").write_text(FACTS)
            (top / "secret.yodel").write_text(FACTS)
            base = top / "policies/deals"
            found = y.included(
                base, 'include "../common.yodel"\n// include "x.yodel"\n'
            )
            self.assertEqual(found, {"../common.yodel": FACTS})
            line = 'include "../common.yodel"'
            for source in (
                "  " + line,
                "\t" + line,
                "/* Shared */ " + line,
                "/* Shared\n */" + line,
                f"language 2.1 import deals.core {line}",
                'include // Shared\r\n "../common.yodel"',
                HEAD + "  " + line + "\n" + RULES,
            ):
                with self.subTest(source=source):
                    self.assertEqual(y.included(base, source), found)
            (base / "other.yodel").write_text(FACTS)
            both = y.included(base, f'  {line} include "other.yodel"')
            self.assertEqual([*both], ["../common.yodel", "other.yodel"])
            for source in (f"// {line}", f"/*\n{line}\n*/", f"const A = $1\n{line}"):
                with self.subTest(source=source):
                    self.assertEqual(y.included(base, source), {})
            for bad in ("../../secret.yodel", "/etc/passwd", "../common.txt"):
                with (
                    self.subTest(bad=bad),
                    self.assertRaisesRegex(ValueError, "PATH_ESCAPE"),
                ):
                    y.included(base, f'include "{bad}"\n')


class Shared(Case):
    def test_an_action_still_has_one_block_of_its_own(self):
        block = "    allow BookLoad as d {"
        self.refuses(
            "ALLOW_DUPLICATE",
            (block, "    allow PlaceBid as d { require d.total > $1 }\n" + block),
        )
        # Not under its full name either, or only the first would count.
        self.refuses(
            "ALLOW_DUPLICATE|DUPLICATE",
            (block, "    allow deals.PlaceBid as d { require d.total > $1 }\n" + block),
        )

    def test_blocks_that_disagree_are_refused(self):
        self.refuses(
            "ALLOW_ALIAS",
            (
                "allow BookLoad as d {\n        require atListed: post.price is known and d.total",
                "allow BookLoad as x {\n        require atListed: post.price is known and x.total",
            ),
            hint="same name",
        )
        self.refuses(
            "ACTION_INPUT",
            (
                "action BookLoad for d: Deal {",
                "action BookLoad for x: Deal {",
            ),
        )
        self.refuses("DUPLICATE", ("require listed:", "require asked:"))

    def test_a_shared_action_is_not_a_whole_one(self):
        gone = "action BookLoad for d: Deal { confirm LoadBooked }\n"
        self.refuses("ACTION_INCOMPLETE", (gone, ""), hint="BookLoad")
        self.refuses(
            "ACTION_SHARED",
            (
                "    acquire Bidding(d.load)\n",
                "    acquire Bidding(d.load)\n    confirm BidPlaced\n",
            ),
        )
        self.refuses("MUTATION", ("    acquire Bidding(d.load)\n", ""))

    def test_the_shared_block_can_come_last(self):
        start = SHORT.index("action PlaceBid, BookLoad")
        end = SHORT.index("action PlaceBid for")
        block = SHORT[start:end]
        self.assertEqual(
            compiled(SHORT.replace(block, "") + block)["semanticDigest"],
            compiled(SHORT)["semanticDigest"],
        )

    def test_a_minus_sign_reads_the_same_in_each_action(self):
        shared = ("sane(d, post) when", "post.deadhead -5.5 < 900.5 when")
        rules = compiled(self.swap(shared))["semantic"]["decls"]["deals.WinLoad"][
            "allow"
        ]
        a, b = ({r[0].rsplit(".")[-1]: r[1] for r in x["require"]} for x in rules)
        self.assertEqual(a["believable"], b["believable"])


class Missing(Case):
    PRICED = "d.total >= post.price when post.price is known"

    def test_a_value_that_may_be_missing_has_to_be_checked(self):
        for rule in [
            "d.total >= post.price",
            "d.total == post.price",
            "d.total != post.price",
            "post.price + $5 < d.total",
            "min(post.price, $5) < d.total",
            "d.total >= post.price and post.price is known",
            "d.total >= post.price or post.price is known",
            "d.total >= post.price when post.price is unknown",
            "d.total >= post.price when post.miles is known",
            "post.risk != Blocked",
            'not (t.broker in ["A"])',
        ]:
            with self.subTest(rule=rule):
                self.refuses("UNCHECKED", (self.PRICED, rule), hint="is known")

    def test_each_kind_of_check_counts(self):
        for rule in [
            "post.price is known and d.total >= post.price",
            "post.price is unknown or d.total >= post.price",
            "not (post.price is known) or d.total >= post.price",
            "d.total >= post.price when post.price != none",
            "d.total >= post.price when post.miles is known and post.price is known",
            "match post.price is known { true => d.total >= post.price, false => true }",
            "post.risk is known and post.risk != Blocked",
            't.broker is known and t.broker in ["A"]',
            "t.broker == none or t.broker == d.broker",
        ]:
            with self.subTest(rule=rule):
                compiled(self.swap((self.PRICED, rule)))

    def test_a_missing_value_never_passes_as_a_good_one(self):
        source = self.swap((self.PRICED, "post.risk is known and post.risk != Blocked"))
        self.assertIn("listed", self.judge(source, risk=None)["rules"])
        self.assertIn("listed", self.judge(source, risk="Blocked")["rules"])
        self.assertEqual(self.judge(source, risk="Low")["verdict"], "NEEDS_APPROVAL")

    def test_else_gives_another_value(self):
        source = self.swap((self.PRICED, "d.total >= (post.price else $3000)"))
        self.assertIn("listed", self.judge(source, price=None)["rules"])
        self.assertEqual(self.judge(source, price="100")["verdict"], "NEEDS_APPROVAL")
        # What was asked for comes first, then the profile, then no limit at all.
        chain = self.swap(
            (self.PRICED, "post.deadhead <= t.most else limits.most else 999.5")
        )
        self.assertIn(
            "listed", self.judge(chain, deadhead="60", ask_most="50")["rules"]
        )
        self.assertNotIn(
            "listed", self.judge(chain, deadhead="260", ask_most="300")["rules"]
        )
        self.assertIn("listed", self.judge(chain, deadhead="201")["rules"])

    def test_else_stands_for_a_match(self):
        self.assertEqual(
            compiled(self.swap((self.PRICED, "d.total >= post.price else $5")))[
                "semanticDigest"
            ],
            compiled(
                self.swap(
                    (
                        self.PRICED,
                        "d.total >= match post.price is known { true => post.price, false => $5 }",
                    )
                )
            )["semanticDigest"],
        )

    def test_else_needs_something_that_may_be_missing(self):
        self.refuses("ELSE_ALWAYS", (self.PRICED, "d.total else $5 > $1"))
        self.refuses("TYPE", (self.PRICED, "d.total >= post.price else 5"))
        self.refuses(
            "UNCHECKED", (self.PRICED, "post.deadhead <= t.most else limits.most")
        )
        self.refuses("OPTIONAL", (self.PRICED, "d.total is known"))

    def test_the_functions_that_did_this_are_gone(self):
        for call in ("value(post.price) > $1", "present(post.price)"):
            with self.subTest(call=call):
                self.refuses("REMOVED", (self.PRICED, call), hint="is known")

    def test_mixed_logic_asks_for_parentheses(self):
        mixed = "d.total > $1 or d.total > $2 and d.total > $3"
        clear = "d.total > $1 or (d.total > $2 and d.total > $3)"
        a, b = (compiled(self.swap((self.PRICED, r))) for r in (mixed, clear))
        self.assertEqual(a["semanticDigest"], b["semanticDigest"])
        self.assertIn(("MIXED_LOGIC", "deals.WinLoad.PlaceBid.listed"), warned(a))
        self.assertNotIn("MIXED_LOGIC", str(warned(b)))
        # `when` isn't something the author has to put parentheses around.
        self.assertNotIn("MIXED_LOGIC", str(warned(compiled(LONG))))


class Age(Case):
    def test_every_action_that_relies_on_the_fact_checks_its_age(self):
        """The action itself never reads the posting. Only the goal does."""
        old = "2027-03-01T14:55:00.000Z"
        for action in ("PlaceBid", "BookLoad"):
            found = self.judge(AGED, action, "2360", observed=old)
            self.assertIn(
                ["deals.Posting.fresh", "STALE"], found["decision"]["reasons"]
            )
        built = compiled(AGED)
        self.assertEqual(built["messages"]["deals.Posting.fresh"], "Old posting.")
        self.assertEqual(warned(built), warned(compiled(LONG)))

    def test_an_old_fact_has_to_be_looked_up_again(self):
        for source, rule in [(AGED, "fresh"), (LONG, "freshPosting")]:
            found = self.judge(source, observed="2027-03-01T14:55:00.000Z")
            self.assertEqual(found["verdict"], "NEEDS_EVIDENCE")
            self.assertIn(rule, found["rules"])

    def test_a_rule_for_the_whole_goal_counts_for_every_action(self):
        far = "    require close: Posting(t.load).deadhead < 900.5\n    budget { writes: 1"
        source = self.swap(("    budget { writes: 1", far), source=AGED)
        found = self.judge(
            source,
            "BookLoad",
            "2360",
            deadhead="950",
            observed="2027-03-01T14:59:00.000Z",
        )
        self.assertEqual(
            (found["verdict"], found["rules"]), ("DENY", ["near", "close"])
        )

    def test_a_late_receipt_still_proves_the_action(self):
        """By then every fact is old, but nothing relies on it any more."""
        found = self.receipt(AGED, "2027-03-01T17:00:00.000Z")
        self.assertEqual(found["verdict"], "ALLOW")

    def receipt(self, source, later):
        """What the bid's receipt proves if it comes back later."""
        row = dict(
            load=L, broker="B", price="2360", miles="967", deadhead="45", risk=None
        )
        deal = dict(id="1", load=L, driver=D, broker="B", total="2400")
        receipt = dict(operation="", load=L, total="2400", done=True)
        with y.Policy(compiled(source), exports()) as p:
            given = dict(
                tenant="t", principal="D1", candidates=[deal], trusted=True,
                request=dict(load=L, driver=D, most=None, broker=None),
                history=dict(clear=True, verified=False), usage=p.usage(),
                deadline="2027-03-02T15:00:00.000Z", action="deals.PlaceBid",
                facts=dict(
                    Posting=p.fact("Posting", [row], at=NOW),
                    Limits=p.fact("Limits", [dict(driver=D, most="200", declined=[])], at=NOW),
                ),
            )  # fmt: skip
            receipt["operation"] = p.evaluate(p.snapshot(now=NOW, **given))["operation"]
            snapshot = p.snapshot(
                now=later,
                receipt=receipt,
                issuer="deals.core.Bids",
                observed=later,
                **given,
            )
            snapshot["evidence"] = [y.digest(receipt)]
            return p.verify(snapshot)["decision"]

    def test_a_rule_can_ask_for_less_but_not_for_more(self):
        def judged(age, observed):
            young = f'    require young: fresh(Posting(d.load), {age}) because "Old."\n'
            wanted = "    require wanted:"
            source = self.swap((wanted, young + wanted), source=AGED)
            return self.judge(source, observed=f"2027-03-01T14:{observed}:00.000Z")

        self.assertEqual(judged("1m", "58")["rules"], ["young"])
        self.assertIn("fresh", judged("6m", "55")["rules"])
        self.assertNotIn("young", judged("6m", "55")["rules"])

    def test_an_age_is_never_dropped_in_silence(self):
        """A proof that reads a fact wants it to be as young as anybody else."""
        proof = "require b.done and"
        read = proof.replace("b.done", "Posting(d.load).deadhead > 1.5 and b.done")
        asked = proof.replace("b.done", "fresh(Posting(d.load), 5m) and b.done")
        for source in (
            self.swap((proof, read), source=AGED),
            self.swap((proof, asked)),
        ):
            for later, late in [("15:04", False), ("17:00", True)]:
                with self.subTest(later=later):
                    found = self.receipt(source, f"2027-03-01T{later}:00.000Z")
                    self.assertEqual(found["verdict"] == "ALLOW", not late)
                    codes = {code for _, code in found["reasons"]}
                    self.assertEqual("STALE" in codes, late)

    def test_a_changed_age_is_reviewed(self):
        old, new = AGED, self.swap(("fresh 5m", "fresh 6m"), source=AGED)
        sides = [review.Side(compiled(s), s, exports()) for s in (old, new)]
        rows = review.compare(*sides)
        self.assertEqual({r["effect"] for r in rows}, {"looser"})
        self.assertIn("fresh 5m", rows[0]["old"])


class Mentions(Case):
    ASKS = "approval Owner { expires 15m }"
    LOW = 'approval Owner { mention cheap: "That\'s cheap." when d.total < $2400 expires 15m }'

    def setUp(self):
        self.source = self.swap((self.ASKS, self.LOW))

    def test_the_person_is_told_if_it_applies(self):
        self.assertEqual(
            self.judge(self.source, total="2390")["told"], ["That's cheap."]
        )
        self.assertEqual(self.judge(self.source, total="2400")["told"], [])
        self.assertNotIn("mentions", self.judge(self.source, total="2400"))

    def test_a_yes_covers_what_was_said(self):
        about = 'mention far: "It\'s far." when Posting(d.load).deadhead > 100.5'
        source = self.swap((self.ASKS, f"approval Owner {{ {about} expires 15m }}"))
        near = self.judge(source, deadhead="45")
        self.assertEqual(self.judge(source, yes=[near["yes"]])["verdict"], "ALLOW")
        # The same terms, but now there is something the person wasn't told.
        far = self.judge(source, deadhead="150", yes=[near["yes"]])
        self.assertEqual(
            (far["verdict"], far["told"]), ("NEEDS_APPROVAL", ["It's far."])
        )
        told = self.judge(source, deadhead="150", yes=[far["yes"]])
        self.assertEqual(told["verdict"], "ALLOW")

    def test_a_yes_covers_only_what_was_shown(self):
        """The second approval's warning always holds, but it isn't always asked for."""
        second = (
            "approval far: Owner when Posting(d.load).deadhead > 100.5 "
            '{ mention long: "It\'s a long way." when d.total > $1 '
            "expires 15m }\n    "
        )
        source = self.swap((self.ASKS, second + self.ASKS))
        near = self.judge(source, deadhead="45")
        self.assertEqual((near["verdict"], near["told"]), ("NEEDS_APPROVAL", []))
        again = self.judge(source, deadhead="45", yes=[near["yes"]])
        self.assertEqual(again["verdict"], "ALLOW")
        far = self.judge(source, deadhead="150", yes=[near["yes"]])
        self.assertEqual(
            (far["verdict"], far["told"]), ("NEEDS_APPROVAL", ["It's a long way."])
        )
        told = self.judge(source, deadhead="150", yes=[far["yes"]])
        self.assertEqual(told["verdict"], "ALLOW")

    def test_nobody_is_asked_before_it_is_clear_what_to_say(self):
        about = 'mention low: "It\'s new." when fresh(Posting(d.load), 1m)'
        source = self.swap((self.ASKS, f"approval Owner {{ {about} expires 15m }}"))
        found = self.judge(source, observed="2027-03-01T14:58:00.000Z")
        self.assertEqual(found["verdict"], "NEEDS_EVIDENCE")
        self.assertIn("low", found["rules"])

    def test_better_words_keep_a_yes_and_another_condition_does_not(self):
        words = self.source.replace("That's cheap.", "That's below the usual price.")
        self.assertEqual(
            compiled(words)["semanticDigest"], compiled(self.source)["semanticDigest"]
        )
        other = self.source.replace("< $2400", "< $2500")
        self.assertNotEqual(
            compiled(other)["semanticDigest"], compiled(self.source)["semanticDigest"]
        )

    def test_a_policy_without_mentions_keeps_its_fingerprints(self):
        self.assertEqual(
            self.judge(SHORT)["fingerprint"], self.judge(LONG)["fingerprint"]
        )

    def test_a_mention_needs_a_name_of_its_own(self):
        twice = self.LOW.replace(
            "expires", 'mention cheap: "Again." when d.total < $5 expires'
        )
        self.refuses("DUPLICATE", (self.ASKS, twice))
        named = self.LOW.replace("approval Owner", "approval cheap: Owner")
        self.refuses("DUPLICATE", (self.ASKS, named))

    def test_the_schema_describes_them(self):
        schema = y.decode((y.ROOT / "schemas/ir-2.1.json").read_bytes())
        if hasattr(jsonschema, "Draft202012Validator"):
            jsonschema.Draft202012Validator(schema).validate(compiled(self.source))
        self.assertIn("mention", schema["$defs"]["Approval"]["properties"])

    def test_a_case_can_say_what_is_mentioned(self):
        with y.Policy(compiled(self.source), exports()) as p:
            row = dict(
                load=L, broker="B", price=None, miles=None, deadhead="45", risk=None
            )
            limits = dict(driver=D, most=None, declined=[])
            deal = dict(id="1", load=L, driver=D, broker="B", total="100")
            base = dict(
                tenant="t", principal="D1", candidates=[deal], trusted=True, now=NOW,
                request=dict(load=L, driver=D, most=None, broker=None),
                history=dict(clear=True, verified=False), action="deals.PlaceBid",
                deadline="2027-03-02T15:00:00.000Z",
                facts=dict(
                    Posting=p.fact("Posting", [row], at=NOW),
                    Limits=p.fact("Limits", [limits], at=NOW),
                ),
            )  # fmt: skip
            case = dict(name="cheap", expect="NEEDS_APPROVAL")
            self.assertIsNone(cases.check(p, base, case))
            self.assertIsNone(cases.check(p, base, case | dict(mentions=["cheap"])))
            wrong = cases.check(p, base, case | dict(mentions=[]))
            self.assertIn("got ['cheap']", wrong)

    def test_the_builder_writes_them(self):
        said = Mention("cheap", "That's cheap.", "d.total < $2400")
        built = Approval("Owner", "15m", mention=(said,)).render()
        source = self.swap(("approval Owner { expires 15m }", built))
        self.assertEqual(
            compiled(source)["semanticDigest"], compiled(self.source)["semanticDigest"]
        )
        self.assertTrue(Allow(("A", "B"), "d").render().startswith("allow A, B as d"))


class Layout(Case):
    def test_long_lines_are_wrapped_and_nothing_else_changes(self):
        for source in (LONG, SHORT):
            new = layout.tidy(source)
            layout.check(request(source), new)
            self.assertEqual(layout.tidy(new), new)
            self.assertLessEqual(max(map(len, new.splitlines())), layout.WIDTH + 20)
            self.assertEqual(
                compiled(new)["semanticDigest"], compiled(source)["semanticDigest"]
            )

    def test_words_and_comments_are_never_broken(self):
        words = "and when because or " * 8
        for line in [
            f'    require a: x because "{words}"',
            f"    require x // {words}",
            f"    /* {words} */",
        ]:
            with self.subTest(line=line):
                self.assertIn(words.strip(), layout.tidy(line + "\n"))

    def test_another_policy_is_never_written(self):
        with self.assertRaisesRegex(ValueError, "LAYOUT"):
            layout.check(request(LONG), LONG.replace("15m", "16m"))


class Workflows(unittest.TestCase):
    def test_a_standard_workflow_allows_its_own_reads(self):
        root = y.ROOT / "examples/concierge/shopping"
        short = y.gather(root, "shopping", None, "module.yodel")
        self.assertNotIn("allow Look", short["source"])
        listed = short["source"].replace(
            "        prefer c.known\n    }\n",
            "        prefer c.known\n    }\n    allow Look\n    allow Lookup\n",
        )
        self.assertNotEqual(listed, short["source"])
        a, b = (
            y.call("compile", **short | dict(source=s))
            for s in (short["source"], listed)
        )
        self.assertEqual(a["semanticDigest"], b["semanticDigest"])
        allow = a["semantic"]["decls"]["shopping.BuyThings"]["allow"]
        names = [x["action"].rsplit(".", 1)[-1] for x in allow]
        self.assertEqual(names, ["PlaceOrder", "Look", "Lookup"])


if __name__ == "__main__":
    unittest.main()
