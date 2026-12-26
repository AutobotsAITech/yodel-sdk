"""Which language a file is in, and what that lets it say."""

import unittest

import yodel as y
from sources import EXAMPLE, RULE, SOURCE, Case, change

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
        for source in (SOURCE, SOURCE.replace("language 2.1\n", "")):
            program = build(source)["semantic"]
            self.assertEqual(
                {program[k] for k in ("language", "ir", "minimum")}, {"2.1"}
            )

    def test_another_version_is_refused_and_says_how_to_go_on(self):
        for version in ("2.0", "2.2"):
            with self.assertRaisesRegex(ValueError, "LANGUAGE_VERSION") as caught:
                build(change(SOURCE, ("language 2.1", f"language {version}")))
        with self.assertRaisesRegex(ValueError, "yodel migrate"):
            build(change(SOURCE, ("language 2.1", "language 2.0")))
        self.assertIn("2.2", str(caught.exception))

    def test_an_included_file_is_in_the_same_language(self):
        source = self.including(SOURCE)
        build(source, a=HELPER)
        build(source, a="language 2.1\n" + HELPER)
        with self.assertRaisesRegex(ValueError, "LANGUAGE"):
            build(source, a="language 2.0\n" + HELPER)

    def test_an_included_file_can_bring_a_parameter(self):
        source = change(
            SOURCE,
            ("import purchase.core\n", 'import purchase.core\ninclude "a.yodel"\n'),
            ("p.total <= $300", "p.total <= Most"),
        )
        made = build(source, a="param Most = $300 within [$1 .. $300]\n")
        self.assertIn("purchase.Most", made["semantic"]["parameters"])

    def test_a_goal_cannot_be_included(self):
        goal = SOURCE[SOURCE.index("goal BuyItem") : SOURCE.index("action Place")]
        with self.assertRaisesRegex(ValueError, "INCLUDE_KIND"):
            build(self.including(SOURCE), a=HELPER + goal)

    def test_a_word_that_is_gone_says_what_to_write(self):
        for old, new, said in [
            ("budget {", "apply Limits\n    budget {", "goal"),
            ("require history.clear", "invariant history.clear", "require"),
            (
                "allow PlaceOrder as p {",
                "allow PlaceOrder as p {\n track p.id",
                "Leave it out",
            ),
            ("acquire Once", "authority Buy\n    acquire Once", "unentitled"),
            (RULE, "satisfy CurrentQuote(p)", "with `or`"),
        ]:
            with self.subTest(new), self.assertRaisesRegex(ValueError, "REMOVED") as e:
                build(change(SOURCE, (old, new)))
            self.assertIn(said, str(e.exception).split("\n", 3)[-1])
        for block in ("policy Limits { }", "requirement R for p: Offer { }"):
            with self.subTest(block), self.assertRaisesRegex(ValueError, "REMOVED"):
                build(change(SOURCE, ("action Place", block + "\naction Place")))

    def test_words_that_are_gone_are_ordinary_names(self):
        for word in ("policy", "requirement", "need", "satisfy", "either", "track"):
            with self.subTest(word):
                source = change(
                    SOURCE, ("goal BuyItem", f"const {word} = $300\n\ngoal BuyItem")
                ).replace("p.total <= $300", f"p.total <= {word}")
                build(source)


if __name__ == "__main__":
    unittest.main()
