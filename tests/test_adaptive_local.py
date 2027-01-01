"""Local model lifecycle tests without MLX, credentials or a compiled policy."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from benchmarks.adaptive import local, run


class LocalModels(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.args = SimpleNamespace(config=None, weights=self.root, models=None)

    def test_missing_weights(self):
        with patch("sys.argv", ["run", "--live", "--out", str(self.root / "study")]):
            with self.assertRaisesRegex(SystemExit, "--weights"):
                run.main()
        self.assertFalse((self.root / "study").exists())

    def test_discovery(self):
        with self.assertRaisesRegex(SystemExit, "No MLX checkpoints"):
            run.selected_models(self.args)
        for name in ("first", "nested/second"):
            folder = self.root / name
            folder.mkdir(parents=True)
            (folder / "config.json").write_text("{}")
            (folder / "model.safetensors").touch()
        configs = run.selected_models(self.args)
        self.assertEqual(list(configs), ["first", "nested/second"])
        self.assertEqual(configs["first"]["model"], str(self.root / "first"))
        self.args.models = ["nested/second", "haiku"]
        self.assertEqual(list(run.selected_models(self.args)), self.args.models)

    @patch.object(run, "checkpoints", side_effect=AssertionError)
    @patch.object(local, "server_binary", side_effect=AssertionError)
    def test_remote_only(self, binary, discover):
        self.args.weights = None
        self.args.models = ["haiku"]
        cfg = run.selected_models(self.args)["haiku"]
        with local.serving(cfg) as active:
            self.assertIs(active, cfg)

    @patch.object(local, "server_binary", return_value="mlx_lm.server")
    @patch.object(local.subprocess, "Popen")
    @patch.object(local, "request")
    def test_start_and_stop_on_failure(self, request, popen, binary):
        process = popen.return_value
        process.poll.return_value = None
        cfg = dict(provider="mlx", model=str(self.root))
        request.side_effect = [local.NotSent(), {"data": [{"id": str(self.root)}]}]
        with patch.object(local.time, "sleep"), self.assertRaises(KeyboardInterrupt):
            with local.serving(cfg) as active:
                self.assertEqual(active["provider"], "chat")
                self.assertTrue(active["url"].startswith("http://127.0.0.1:"))
                self.assertNotIn("url", cfg)
                raise KeyboardInterrupt
        self.assertEqual(request.call_count, 2)
        process.terminate.assert_called_once()
        process.wait.assert_called_once()
