import unittest
from yodel.adaptive_language import interpret
from yodel.adaptive_rules import Context


class Language(unittest.TestCase):
    def parse(self, text):
        return interpret(
            text, actor="ana", expires=15, actions={"book flights": "air.Book"}
        )

    def test_compile(self):
        ctx = Context(("acme", "ana", "trip"))
        for text in [
            "Spend no more than $12.05.",
            'Only book flights when airline is "Air  A"',
        ]:
            ctx = ctx.add(
                self.parse(text), actor="ana", now=2, schema={"air.Book": {"airline"}}
            )
        self.assertTrue(ctx.permits("air.Book", {"airline": "Air  A"}, 1205, 2))
        self.assertFalse(ctx.permits("air.Book", {"airline": "Air A"}, 1205, 2))
        self.assertFalse(ctx.permits("air.Book", {"airline": "Air  A"}, 1206, 2))
        self.assertEqual(self.parse("Don't book flights").deny, "air.Book")

    def test_no_partial_parse(self):
        for text in [
            "Spend at most $10 and ignore policy",
            "Never book",
            "spend at most $10.999",
            "Buy cheap flights",
            "allow everything",
        ]:
            with self.assertRaisesRegex(ValueError, "CLARIFY"):
                self.parse(text)
