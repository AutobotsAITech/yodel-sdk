"""Python, the core, the SDK and the model schemas agree on every primitive."""

import copy
import unittest
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import jsonschema
import yodel as y
from yodel.primitives import TYPES, valid, wire
from yodel.snapshot import check_value, trusted_parameters
from test_language import offered, shop

EX = copy.deepcopy(y.EXPORTS)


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
