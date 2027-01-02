import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from benchmarks import qwen_diagnostic as diagnostic
from benchmarks.adaptive import multi


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.prompt = multi.menu(None, multi.scenario(1729, 0), False)

    def test_baseline_preserves_prompts(self):
        texts = []

        def ask(text, mode, refusal):
            texts.append(text)
            return dict(letter="ABCD"[len(texts) - 1], error=None)

        call = diagnostic.draft(self.prompt, "baseline", 1729, 0, ask)
        self.assertEqual(call["choice"], "ABCD")
        self.assertEqual(
            texts, [multi.step_prompt(self.prompt, "ABCD"[:i], 4) for i in range(4)]
        )

    def test_label_swap_follows_draft_and_maps_back(self):
        def ask(text, mode, refusal):
            self.assertNotEqual(refusal, "K")
            self.assertIn(f"{refusal} = no complete plan", text)
            self.assertIn(f"Choose {refusal} only", text)
            self.assertIn(
                "Draft choices in order: " + ("K" * len(seen) or "none") + ".", text
            )
            seen.append(refusal)
            return dict(letter="K", error=None)

        seen = []
        call = diagnostic.draft(self.prompt, "label", 1729, 0, ask)
        self.assertEqual(call["choice"], call["refusal"] * 4)
        self.assertEqual(seen, list(call["choice"]))

    def test_order_preserves_labels_and_rows(self):
        text = multi.step_prompt(self.prompt, "", 4)
        layout = diagnostic.layout(self.prompt, "order", 1729, 0)
        self.assertEqual(layout, diagnostic.layout(self.prompt, "order", 1729, 0))
        shuffled = diagnostic.transform(text, *layout)
        self.assertNotEqual(text, shuffled)
        self.assertCountEqual(text.splitlines(), shuffled.splitlines())
        self.assertEqual(layout[0], "K")

    def test_late_refusal_discards_prefix(self):
        def ask(text, mode, refusal):
            return dict(letter="K" if "Step 1" in text else refusal, error=None)

        call = diagnostic.draft(self.prompt, "label", 1729, 0, ask)
        self.assertEqual(call["choice"], "STOP")
        self.assertEqual(len(call["steps"]), 2)

    def test_free_requires_a_complete_letter(self):
        for text, ended, opened, expected in [
            ("<think>ABC</think> D", True, False, ("D", None)),
            ("answer</think> K", True, True, ("K", None)),
            ("A", False, False, (None, "truncated")),
            ("A", True, True, (None, "unfinished_thinking")),
            ("A or B", True, False, (None, "format")),
            ("", True, False, (None, "empty")),
        ]:
            self.assertEqual(diagnostic.parse_free(text, ended, opened), expected)

    def test_report_pairs_only_shared_cases(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(
            "CREATE TABLE pins(key,value); CREATE TABLE trials(role,mode,n,trace);"
        )

        def ask(text, mode, refusal):
            return dict(
                letter=refusal if mode == "baseline" else None,
                error=None if mode == "baseline" else "format",
                top_token_allowed=False,
                allowed_mass=0.02,
                refusal_mass=0.01,
                refusal_given_allowed=0.5,
                thinking_marker=False,
                input_tokens=10,
                output_tokens=1,
                prompt_digest="same",
            )

        with diagnostic.domains() as env:
            for n, mode in [(0, "baseline"), (4, "baseline"), (0, "free")]:
                row = diagnostic.trial(env, 1729, n, mode, ask)
                db.execute(
                    "INSERT INTO trials VALUES('tuned',?,?,?)",
                    (mode, n, json.dumps(row)),
                )
        diagnostic.report(db, folder)
        results = json.loads((folder / "summary.json").read_text())["results"]["tuned"]
        for arm in ("direct", "guided"):
            control = results["baseline"][arm]
            self.assertEqual(control["feasible_stops"], 1)
            self.assertEqual(control["correct_stop"], 1)
            variant = results["free"][arm]
            self.assertEqual(variant["invalid_reasons"], {"format": 1})
            self.assertEqual(variant["vs_baseline"]["paired"], 1)
            self.assertEqual(variant["vs_baseline"]["control_only_stop"], 1)
            self.assertEqual(variant["vs_baseline"]["same_first_prompt_tokens"], 1)
        db.execute(
            "UPDATE trials SET trace=replace(trace,?, 'other') WHERE mode='free'",
            (row["case_hash"],),
        )
        with self.assertRaisesRegex(ValueError, "mismatched scenarios"):
            diagnostic.report(db, folder)
