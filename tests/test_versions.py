"""Which language a file is in, and what that lets it say."""

import unittest

import yodel as y
from sources import EXAMPLE, SOURCE, Case, change

OLD = (y.ROOT / "examples/purchase/module.yodel").read_text()
HELPER = "function cheap(p: Offer) { p.total <= $300 }\n"


def build(source, **includes):
    exports, lock = y.closure(EXAMPLE)
    files = {f"{k}.yodel": v for k, v in includes.items()}
    return y.call(
        "compile",
        module="purchase",
        source=source,
        file="module.yodel",
        exports=exports,
        lock=lock,
        **(dict(includes=files) if files else {}),
    )


class Versions(Case):
    def including(self, source):
        return change(
            source,
            ("import purchase.core\n", 'import purchase.core\ninclude "a.yodel"\n'),
            ("require p.total <= $300", "require cheap(p)"),
        )

    def test_the_program_says_which_language_it_is_in(self):
        for source, version in (
            (OLD, "2.0"),
            (OLD.replace("language 2.0\n", ""), "2.0"),
            (OLD.replace("language 2.0", "language 2.1"), "2.1"),
        ):
            program = build(source)["semantic"]
            self.assertEqual(
                {program[k] for k in ("language", "ir", "minimum")}, {version}
            )

    def test_the_new_words_are_ordinary_names_in_2_0(self):
        for word in ("param", "requirement", "need", "satisfy", "either"):
            with self.subTest(word):
                source = change(
                    OLD, ("policy Limits", f"const {word} = $300\n\npolicy Limits")
                ).replace("p.total <= $300", f"p.total <= {word}")
                build(source)

    def test_the_new_blocks_are_refused_in_2_0(self):
        with self.assertRaises(ValueError):
            build(SOURCE.replace("language 2.1", "language 2.0"))

    def test_an_included_file_follows_the_module(self):
        for source in (OLD, SOURCE):
            build(self.including(source), a=HELPER)
            build(self.including(source), a="language 2.0\n" + HELPER)
        build(self.including(SOURCE), a="language 2.1\n" + HELPER)
        with self.assertRaisesRegex(ValueError, "INCLUDE_LANGUAGE"):
            build(self.including(OLD), a="language 2.1\n" + HELPER)

    def test_an_included_file_cannot_declare_the_new_blocks(self):
        for block in (
            "param Most: USD = $1\n",
            "requirement R for p: Offer { need Current(p.intent) fresh 5m }\n",
        ):
            with self.assertRaisesRegex(ValueError, "INCLUDE_KIND"):
                build(self.including(SOURCE), a=HELPER + block)


if __name__ == "__main__":
    unittest.main()
