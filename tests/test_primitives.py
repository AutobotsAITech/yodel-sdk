"""Python, the core, the SDK and the model schemas agree on every primitive."""

import copy
import unittest
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum, StrEnum

import jsonschema
import yodel as y
from yodel.primitives import TYPES, valid, wire
from yodel.snapshot import check_value, trusted_parameters
from test_language import NEXT, STATE, TENANT, choose, compiled, offered, package, shop

EX = copy.deepcopy(y.EXPORTS) | dict(module="test")


class Primitives(unittest.TestCase):
    def test_python_accepts_and_rejects_the_shared_examples(self):
        for ty, rules in TYPES.items():
            for v in rules["accept"]:
                with self.subTest(ty=ty, accept=v):
                    self.assertTrue(valid(ty, v))
                    check_value(v, ty, EX, "t")
            for v in rules["reject"]:
                with self.subTest(ty=ty, reject=v):
                    self.assertFalse(valid(ty, v))
                    with self.assertRaisesRegex(ValueError, f"TYPE {ty}"):
                        check_value(v, ty, EX, "t")

    def test_model_schemas_accept_every_valid_value(self):
        for ty, rules in TYPES.items():
            # A pattern can't count digits, compare numbers or read a calendar.
            exact = not rules.keys() & {"range", "digits", "calendar"}
            for v in rules["accept"]:
                jsonschema.validate(v, rules["schema"])
            for v in rules["reject"]:
                # Python's `$` allows a final newline. JSON Schema's doesn't.
                if exact and not str(v).endswith("\n"):
                    with self.subTest(ty=ty, reject=v):
                        with self.assertRaises(jsonschema.ValidationError):
                            jsonschema.validate(v, rules["schema"])

    def test_sdk_values_are_written_the_way_the_core_reads_them(self):
        for value, text in [
            ("250.50", "250.5"),
            (Decimal("-0.00"), "0"),
            (1000, "1000"),
        ]:
            self.assertEqual(y.USD(value), text)
        for bad in ["250.001", "1" + "0" * 36, 0.3, True, "1e3"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                y.USD(bad)
        for ty, value, text in [
            ("Decimal", Decimal("1E+5"), "100000"),
            ("Date", date(2027, 1, 1), "2027-01-01"),
            (
                "Instant",
                datetime(2027, 1, 1, tzinfo=UTC),
                "2027-01-01T00:00:00.000Z",
            ),
            ("Duration", timedelta(minutes=30), "1800000"),
        ]:
            self.assertEqual(wire(ty, value), text)
        for ty, value in [
            ("Instant", datetime(2027, 1, 1)),
            ("Duration", timedelta(microseconds=1)),
            ("Decimal", Decimal("NaN")),
        ]:
            with self.subTest(ty=ty), self.assertRaises(ValueError):
                wire(ty, value)

    def test_neither_boundary_lets_fractions_of_a_cent_into_a_decision(self):
        built, ex = shop()
        snap = offered("BUY01")
        params = trusted_parameters(built, ex, snap)
        y.call("evaluate", **params)
        for where in ["candidate", "fact"]:
            bad = copy.deepcopy(params)
            seen = bad["snapshot"]
            rows = (
                seen["candidates"]
                if where == "candidate"
                else seen["facts"]["Current"]["rows"]
            )
            rows[0]["price"] = "250.001"
            with self.subTest(where=where):
                with self.assertRaisesRegex(ValueError, "TYPE USD"):
                    y.call("evaluate", **bad)
                with self.assertRaisesRegex(ValueError, "TYPE USD"):
                    trusted_parameters(built, ex, seen)

    def test_policies_and_exports_hold_the_same_values(self):
        with self.assertRaisesRegex(ValueError, "CENTS"):
            shop(extra="const Fee = $0.005\n")
        data = y.inputs("shopping")
        for ty, value in [("USD", "250.001"), ("Int64", 3), ("Date", "2027-02-29")]:
            data["exports"]["constants"]["Odd"] = [ty, value]
            pin = data["lock"][data["exports"]["module"]]
            pin["semanticDigest"] = y.digest(data["exports"])
            with self.subTest(ty=ty), self.assertRaisesRegex(ValueError, "CONSTANT"):
                y.call("compile", **data)

    def test_a_constant_can_be_a_member_of_an_enum(self):
        class Status(StrEnum):
            New = "New"
            Paused = "on hold"

        class Level(Enum):
            Low = 1

        sdk = y.Package("shopping", "1.0.0")
        for t in [Status, Level]:
            sdk.enum(t)
        sdk.constant("First", Status.New)
        sdk.constant("Held", Status.Paused)
        sdk.constant("Lowest", Level.Low)
        constants = sdk.exports["constants"]
        self.assertEqual(constants["First"], ["Status", "New"])
        # The enum exports member names, so a constant is one of them too.
        self.assertEqual(constants["Held"], ["Status", "Paused"])
        self.assertEqual(constants["Lowest"], ["Level", "Low"])

        def add(ex):
            ex["constants"].update(constants)
            ex["enums"].update(sdk.exports["enums"])

        y.call("compile", **package(change=add))
        constants["First"][1] = "Neww"
        with self.assertRaisesRegex(ValueError, "CONSTANT First"):
            y.call("compile", **package(change=add))

    def test_a_field_type_can_be_an_alias_of_an_alias_or_a_full_name(self):
        for ty in [
            "Value",
            "shopping.core.USD",
            "shopping.core.Value",
            "Optional<Value>",
        ]:

            def add(ex, amount="10.05", ty=ty):
                ex["aliases"].update(Value="Money", Money="USD")
                ex["records"]["Fee"] = dict(amount=ty, all="List<Value>")
                ex["constants"]["TestFee"] = ["Fee", dict(amount=amount, all=["1"])]

            with self.subTest(ty=ty):
                ex = compiled(change=add)[1]
                value = ex["constants"]["TestFee"][1]
                check_value(value, "Fee", ex, "t")
                with self.assertRaisesRegex(ValueError, "TYPE USD"):
                    check_value(dict(value, amount="0.001"), "Fee", ex, "t")
                with self.assertRaisesRegex(ValueError, "TYPE USD"):
                    check_value(dict(value, all=["0.001"]), "Fee", ex, "t")
                with self.assertRaisesRegex(ValueError, "CONSTANT TestFee"):
                    compiled(change=lambda ex: add(ex, "0.001"))

        def loop(ex):
            ex["aliases"].update(A="B", B="A")
            ex["records"]["Loop"] = dict(a="A")

        with self.assertRaisesRegex(ValueError, "TYPE_CYCLE"):
            compiled(change=loop)
        ex = copy.deepcopy(EX)
        ex["aliases"].update(A="B", B="A")
        with self.assertRaisesRegex(ValueError, "TYPE_CYCLE"):
            check_value("x", "A", ex, "t")


class Snapshot(unittest.TestCase):
    """The core refuses what the Python check refuses, whoever calls it."""

    def setUp(self):
        self.built = shop()
        self.snap = offered("BUY01")
        self.params = trusted_parameters(*self.built, self.snap)

    def refused(self, code, change):
        bad = copy.deepcopy(self.params)
        change(bad["snapshot"])
        for op in ["evaluate", "authorize", "verify"]:
            with self.assertRaisesRegex(ValueError, code):
                y.call(op, **bad)
        with self.assertRaisesRegex(ValueError, code):
            trusted_parameters(*self.built, bad["snapshot"])

    def test_another_spelling_of_an_instant_cannot_miss_a_deadline(self):
        at = self.snap["deadline"]
        self.assertTrue(at.endswith(".000Z"))
        late = copy.deepcopy(self.params)
        late["snapshot"]["instant"] = at
        result = y.call("evaluate", **late)
        self.assertEqual(result["decision"]["verdict"], "DENY")
        answer = dict(
            role="shopping.core.Principal",
            issued=self.snap["cutoff"],
            fingerprint="",
            declined=False,
            revoked=False,
            used=False,
        )
        for text in [at.replace(".000Z", "Z"), at.replace("Z", "+00:00"), "", None]:
            for key in ["instant", "cutoff", "deadline", "observed"]:
                with self.subTest(key=key, text=text):
                    self.refused("TYPE Instant", lambda s: s.update({key: text}))
            with self.subTest(key="fact", text=text):
                self.refused(
                    "TYPE Instant",
                    lambda s: s["facts"]["Current"].update(observed=text),
                )
            if text is not None:
                with self.subTest(key="issued", text=text):
                    self.refused(
                        "TYPE Instant",
                        lambda s: s.update(approvals=[dict(answer, issued=text)]),
                    )

    def test_coverage_in_another_spelling_is_an_error_not_an_answer(self):
        same = dict(issuer="i", tenant="t", subject="s", scope="c", version="1")
        at = "2027-01-01T00:00:00.000Z"
        cell = dict(same, value=True, recorded=at, observed=at, complete=True)
        query = dict(same, instant=at, cutoff=at, maxAge="1000")

        def ask(**change):
            facts = [dict(cell, retracted=None, **change)]
            return y.call("fact", **query, facts=facts)["finding"]

        self.assertEqual(ask(), "TRUE")
        cell.pop("observed")
        self.assertEqual(ask(observed=at.replace(".000Z", "Z")), "ERROR")

    def test_the_spending_cap_is_whole_cents(self):
        y.call(
            "evaluate", **self.params | dict(snapshot=self.snap | dict(spendCap="1000"))
        )
        self.refused("TYPE USD", lambda s: s.update(spendCap="250.001"))

    def test_usage_is_written_in_the_unit_of_its_budget(self):
        def bill(ex):
            for connector in ex["connectors"].values():
                connector["amounts"]["liability"] = "total"

        limits = "inferenceCost: $1 liability: $300"
        built = shop(("inferenceCost: $0", limits), change=bill)
        self.snap["usage"]["liability"] = "0"

        def asked(**used):
            snap = self.snap | dict(usage=self.snap["usage"] | used)
            self.params = trusted_parameters(*built, snap)
            return y.call("evaluate", **self.params)["decision"]

        self.assertEqual(asked(inferenceCost="0.0015")["verdict"], "ALLOW")
        over = asked(inferenceCost="1.0001")
        self.assertIn("BUDGET_EXHAUSTED", str(over))
        asked()
        self.built = built
        for meter, used in [
            ("spend", "0.001"),
            ("liability", "0.001"),
            ("inferenceCost", "-0.001"),
            ("inferenceCost", "1e-3"),
            ("reads", "0.001"),
            ("spend", "-1"),
            ("reads", "-1"),
            ("reads", 1),
            ("reads", None),
        ]:
            with self.subTest(meter=meter, used=used):
                self.refused(
                    f"USAGE {meter}", lambda s: s["usage"].update({meter: used})
                )

    def test_a_decision_table_reads_only_a_state_of_its_type(self):
        built, ex = compiled(extra=NEXT)
        self.assertTrue(choose((built, ex), "NextAction", STATE)["outcome"])
        direct = dict(
            program=built["semantic"],
            exports=ex,
            decision="shopping.NextAction",
            instant="2026-12-01T00:00:00.000Z",
            tenant=TENANT,
        )
        for code, change in [
            ("TYPE USD", dict(price="10.001")),
            ("TYPE Status", dict(status="Neww")),
            ("TYPE Instant", dict(deadline="2027-01-01T00:00:00Z")),
            ("CLOSED_RECORD", dict(extra="1")),
        ]:
            state = STATE | change
            with self.subTest(change=change):
                with self.assertRaisesRegex(ValueError, code):
                    y.call("decide", **direct, input=state)
                with self.assertRaisesRegex(ValueError, code):
                    choose((built, ex), "NextAction", state)
        with self.assertRaisesRegex(ValueError, "TYPE Instant"):
            y.call(
                "decide", **direct | dict(instant="2026-12-01T00:00:00Z"), input=STATE
            )
