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

    @patch.object(local.subprocess, "run")
    def test_user_site_launcher(self, probe):
        launcher = self.root / "Library/Python/3.12/bin/mlx_lm.server"
        launcher.parent.mkdir(parents=True)
        python = self.root / "Frameworks/Python.framework/Versions/3.12/bin/python3.12"
        python.parent.mkdir(parents=True)
        python.touch(mode=0o755)
        launcher.write_text(f"#!{python}\n")
        probe.side_effect = [
            SimpleNamespace(returncode=1),
            SimpleNamespace(returncode=0),
        ]
        command = local.worker_python(launcher, {})
        self.assertEqual(command, [str(python), "-E", "-P"])
        self.assertEqual(probe.call_args_list[0].args[0][:2], [str(python), "-I"])
        self.assertEqual(probe.call_args_list[1].args[0][:3], command)

    @patch.object(local.subprocess, "run")
    def test_venv_launcher_keeps_isolation(self, probe):
        launcher = self.root / "mlx_lm.server"
        launcher.write_text("#!/bin/sh\n")
        python = self.root / "python"
        python.touch(mode=0o755)
        probe.return_value = SimpleNamespace(returncode=0)
        self.assertEqual(local.worker_python(launcher, {}), [str(python), "-I"])
        probe.assert_called_once()

    @patch.object(local.subprocess, "run")
    def test_missing_worker_dependencies(self, probe):
        launcher = self.root / "mlx_lm.server"
        launcher.write_text("#!/usr/bin/env python3\n")
        probe.return_value = SimpleNamespace(returncode=1)
        with self.assertRaisesRegex(SystemExit, "uv pip install"):
            local.worker_python(launcher, {})

    def test_missing_weights(self):
        with patch("sys.argv", ["run", "--live", "--out", str(self.root / "study")]):
            with self.assertRaisesRegex(SystemExit, "--weights"):
                run.main()
        self.assertFalse((self.root / "study").exists())

    def test_purchase_and_custom_limits(self):
        self.args.models = ["haiku", "sonnet"]
        self.args.suite = "purchase"
        self.assertEqual(
            [c["max_tokens"] for c in run.selected_models(self.args).values()],
            [512, 512],
        )
        self.args.suite = "multi"
        self.args.models = ["haiku"]
        self.args.config = self.root / "models.toml"
        self.args.config.write_text(
            '[haiku]\nprovider="anthropic"\nfamily="haiku"\nmax_tokens=888'
        )
        self.assertEqual(run.selected_models(self.args)["haiku"]["max_tokens"], 888)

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


class ShortAnswers(unittest.TestCase):
    @patch("benchmarks.adaptive.models.request")
    def test_mlx_request(self, request):
        from benchmarks.adaptive import models

        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "config.json").write_text("{}")
            (Path(root) / "weights.safetensors").touch()
            cfg = models.resolve(next(iter(local.checkpoints(Path(root)).values())))
            active = dict(cfg, provider="chat", url="http://localhost")
            request.return_value = dict(choices=[dict(message=dict(content="A"))])
            self.assertEqual(models.infer(active, "prompt")["choice"], "A")
            body = request.call_args.args[2]
            self.assertEqual(body["max_tokens"], 64)
            self.assertEqual(body["temperature"], 0)
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
            models.infer(dict(active, enable_thinking=True), "prompt")
            body = request.call_args.args[2]
            self.assertTrue(body["chat_template_kwargs"]["enable_thinking"])
            self.assertNotIn("temperature", body)

    @patch("benchmarks.adaptive.models.request")
    def test_invalid_diagnostics(self, request):
        from benchmarks.adaptive import models

        cfg = dict(provider="chat", url="http://localhost", model="test", max_tokens=64)
        for content, finish, reason in [
            ("A", "length", "truncated"),
            ("<think>private A", "stop", "unfinished_thinking"),
            (None, "stop", "reasoning_only"),
            ("A or B", "stop", "format"),
            ("Option A", "stop", "format"),
        ]:
            request.return_value = dict(
                choices=[
                    dict(
                        message=dict(content=content, reasoning="private"),
                        finish_reason=finish,
                    )
                ]
            )
            result = models.infer(cfg, "prompt")
            self.assertEqual(result["choice"], "INVALID")
            self.assertEqual(result["invalid_reason"], reason)
            self.assertEqual(result["finish_reason"], finish)
            self.assertNotIn("private", str(result))
            self.assertNotIn("chat_template_kwargs", request.call_args.args[2])
