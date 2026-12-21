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

    def test_budget_preview(self):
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

    def test_no_budget(self):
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

    def test_replay(self):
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

    def test_prompt_arm_requires_claude(self):
        for arm in ("prompt", "all"):
            result = self.command(
                "freeze", "--out", self.root, "--scale", "smoke", "--arm", arm, ok=False
            )
            self.assertIn("no scripted planner", result.stderr)
            self.assertFalse(self.root.exists())
