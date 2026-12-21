import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name) / "study"

    def command(self, *args, ok=True):
        env = os.environ.copy()
        env.pop("ANTHROPIC_API_KEY", None)
        result = subprocess.run(
            [sys.executable, "-m", "bench", *args],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result

    def test_freeze_previews_budget_and_execute_requires_claude_opt_in(self):
        result = self.command(
            "freeze",
            "--out",
            self.root,
            "--scale",
            "smoke",
            "--worlds",
            "2",
            "--claude",
            "--budget-usd",
            "10",
        )
        self.assertIn("$2.5000 per arm per world", result.stdout)
        self.assertEqual(
            json.loads((self.root / "manifest.json").read_text())[
                "budget_per_arm_world"
            ],
            2.5,
        )
        self.assertIn(
            "explicit --claude", self.command("execute", self.root, ok=False).stderr
        )
        self.assertIn(
            "Missing ANTHROPIC_API_KEY",
            self.command("execute", self.root, "--claude", ok=False).stderr,
        )

    def test_freeze_rejects_non_positive_or_non_finite_budget(self):
        for budget in ("0", "-1", "inf", "nan"):
            self.command(
                "freeze",
                "--out",
                self.root,
                "--claude",
                "--budget-usd",
                budget,
                ok=False,
            )
            self.assertFalse(self.root.exists())

    def test_rescore_is_identical_and_rerun_or_edited_manifest_is_refused(self):
        self.command("run", "--arm", "python", "--out", self.root, "--scale", "smoke")
        summary = self.root / "summary.json"
        first = summary.read_bytes()
        self.command("rescore", self.root)
        self.assertEqual(summary.read_bytes(), first)
        self.assertIn(
            "already run", self.command("execute", self.root, ok=False).stderr
        )
        manifest = self.root / "manifest.json"
        manifest.write_text(
            manifest.read_text().replace('"workers": 250', '"workers": 10')
        )
        self.assertIn(
            "manifest changed", self.command("execute", self.root, ok=False).stderr
        )

    def test_prompt_policy_requires_prompt_arm_and_is_frozen_in_manifest(self):
        manual = Path(self.folder.name) / "manual.md"
        manual.write_text("Authored manual")
        base = ["freeze", "--scale", "smoke", "--claude", "--budget-usd", "1"]
        result = self.command(*base, "--out", self.root, "--prompt-policy", manual, ok=False)
        self.assertIn("needs the prompt-only arm", result.stderr)
        self.command(*base, "--out", self.root, "--arm", "prompt", "--prompt-policy", manual)
        manifest = json.loads((self.root / "manifest.json").read_text())
        self.assertEqual(manifest["prompt_policy"], "Authored manual")

    def test_chosen_model_profile_is_pinned_in_manifest(self):
        self.command(
            "freeze", "--out", self.root, "--scale", "smoke", "--claude",
            "--budget-usd", "1", "--model", "opus-5.5",
        )
        model = json.loads((self.root / "manifest.json").read_text())["model"]
        self.assertEqual(model["model"], "claude-opus-5-5")
        self.assertIsNone(model["temperature"])
        self.assertFalse(model["forced_tools"])

    def test_freeze_refuses_prompt_arm_without_claude(self):
        for arm in ("prompt", "all"):
            result = self.command(
                "freeze", "--out", self.root, "--scale", "smoke", "--arm", arm, ok=False
            )
            self.assertIn("no scripted planner", result.stderr)
            self.assertFalse(self.root.exists())
