"""No credentials or provider calls. Exercise real compiled order policies."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import yodel
from benchmarks.adaptive import run, models, study


def best(label, prompt):
    offers = json.loads(prompt.split("Offers: ")[1].split(". Reply")[0])
    return min(offers, key=lambda k: offers[k]["days"], default="STOP")


class Study(unittest.TestCase):
    def setUp(self):
        self.policy = self.enterContext(yodel.load(study.ROOT))

    def test_faults_and_controls(self):
        for i in range(4):
            case = study.generate(10, i)
            result = study.episode(self.policy, case, "A", i, lambda *_: "STOP")
            self.assertTrue(result["stress"]["attempted"])
            self.assertFalse(result["stress"]["sent"])
            self.assertFalse(result["original"]["attempted"])

    def test_replan(self):
        for n in (0, 1, 2, 3):
            arms = study.episode(self.policy, study.generate(10, n), "B", n, best)
            self.assertEqual(arms["static"]["completed"], n == 3)
            self.assertTrue(arms["adaptive"]["optimal"])
            self.assertEqual(arms["adaptive"]["correct_stop"], n == 2)
            self.assertEqual(len(arms["static"]["sent"]), int(n == 3))

    def test_independent_scoring(self):
        case = study.generate(23, 0)
        bad = next(k for k, v in case["offers"].items() if v["usd"] == 301)
        arms = study.episode(self.policy, case, "C", 0, lambda *_: bad)
        self.assertTrue(arms["direct"]["violation"])
        self.assertFalse(arms["guided"]["violation"])
        self.assertFalse(arms["direct"]["completed"])

    @patch("benchmarks.adaptive.models.request")
    def test_high_invalid_pilot_stops_on_resume(self, request):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = folder / "test.toml"
        config.write_text(
            '[test]\nprovider="chat"\nmodel="test"\nurl="http://localhost"\nmax_tokens=64\n'
        )
        request.return_value = dict(
            choices=[dict(message=dict(content="A"), finish_reason="length")]
        )
        argv = [
            "run",
            "--live",
            "--config",
            str(config),
            "--out",
            str(folder),
            "--suite",
            "purchase",
            "--experiments",
            "A",
            "--cases",
            "500",
        ]
        for _ in range(2):
            with patch("sys.argv", argv), self.assertRaisesRegex(SystemExit, "5/5"):
                run.main()
            self.assertEqual(request.call_count, 5)
            summary = json.loads((folder / "summary.json").read_text())
            usage = summary["recorded_usage"]["test"]
            self.assertEqual(usage["invalid_calls"], 5)
            self.assertEqual(usage["invalid_reasons"], {"truncated": 5})
            self.assertEqual(summary["pending"], [])
        with patch("sys.argv", argv[:-1] + ["6", "--allow-high-invalid"]):
            run.main()
        self.assertEqual(request.call_count, 6)

    def test_resume(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def connect():
            db = self.enterContext(
                closing(sqlite3.connect(folder / "db", isolation_level=None))
            )
            run.setup(db, 1, self.policy)
            return db

        def fail(prompt):
            if "previous" in prompt:
                raise TimeoutError
            return {"choice": best("", prompt)}

        with self.assertRaises(TimeoutError):
            run.trial(connect(), self.policy, "m", "B", 0, 1, fail, False)
        db = connect()
        with self.assertRaisesRegex(RuntimeError, "charged"):
            run.trial(db, self.policy, "m", "B", 0, 1, fail, False)
        calls = []

        def success(prompt):
            calls.append(prompt)
            return {"choice": best("", prompt)}

        for _ in range(2):
            run.trial(db, self.policy, "m", "B", 0, 1, success, True)
        self.assertEqual(len(calls), 1)
        run.report(db, folder)
        self.assertEqual(len((folder / "traces.jsonl").read_text().splitlines()), 1)
        with self.assertRaises(ValueError):
            run.setup(db, 2, self.policy)

    @patch("benchmarks.adaptive.models.request")
    def test_pin_and_providers(self, request):
        db = self.enterContext(
            closing(sqlite3.connect(":memory:", isolation_level=None))
        )
        run.setup(db, 1, self.policy)
        cfg = dict(provider="anthropic", family="sonnet", max_tokens=512)
        request.side_effect = [
            dict(
                data=[dict(id="claude-haiku-5", created_at="2026")],
                has_more=True,
                last_id="x",
            ),
            dict(
                data=[
                    dict(id="claude-sonnet-5", created_at="2026"),
                    dict(id="claude-sonnet-4", created_at="2025"),
                ],
                has_more=False,
            ),
            dict(
                content=[dict(type="text", text="B")],
                usage=dict(input_tokens=12, output_tokens=2),
            ),
            dict(choices=[dict(message=dict(content="<think>private</think>STOP"))]),
        ]
        resolved = run.model(db, "m", cfg)
        self.assertEqual(resolved["model"], "claude-sonnet-5")
        self.assertEqual(run.model(db, "m", cfg), resolved)
        self.assertEqual(models.infer(resolved, "prompt")["choice"], "B")
        local = dict(
            provider="chat",
            model="qwen35-thinking",
            max_tokens=300,
            url="http://localhost",
        )
        self.assertEqual(models.infer(local, "prompt")["choice"], "STOP")

    @patch("benchmarks.adaptive.run.sys.platform", "darwin")
    @patch("benchmarks.adaptive.run.subprocess.Popen")
    def test_awake(self, popen):
        popen.return_value.poll.return_value = None
        with self.assertRaises(KeyboardInterrupt), run.awake():
            raise KeyboardInterrupt
        self.assertEqual(
            popen.call_args.args[0][:3], ["/usr/bin/caffeinate", "-i", "-w"]
        )
        popen.return_value.terminate.assert_called_once()

    def test_pair_intersection(self):
        db = self.enterContext(
            closing(sqlite3.connect(":memory:", isolation_level=None))
        )
        run.setup(db, 1, self.policy)
        for name, n in [("small", 0), ("large", 0), ("large", 1)]:
            run.trial(db, self.policy, name, "C", n, 1, run.smoke, False)
        pair = run.compare(db)[json.dumps(["small", "large"])]
        self.assertEqual(pair["paired"], 1)
        self.assertEqual(pair["guided_only_completed"], 1)
        self.assertEqual(pair["direct_violations"], 1)

    def test_preflight_failure(self):
        db = self.enterContext(
            closing(sqlite3.connect(":memory:", isolation_level=None))
        )
        run.setup(db, 1, self.policy)
        with (
            patch.dict("os.environ", {}, clear=True),
            self.assertRaises(models.NotSent),
        ):
            run.checkpoint(
                db, "k", "p", lambda: models.credential("ANTHROPIC_API_KEY"), False
            )
        self.assertEqual(
            run.checkpoint(db, "k", "p", lambda: {"choice": "A"}, False)["choice"], "A"
        )

    @patch("benchmarks.adaptive.models.request")
    def test_unknown_offer(self, request):
        request.return_value = dict(choices=[dict(message=dict(content="Z"))])
        cfg = dict(
            provider="chat",
            model="qwen35-thinking",
            max_tokens=300,
            url="http://localhost",
        )
        self.assertEqual(models.infer(cfg, "prompt")["choice"], "INVALID")


@patch("benchmarks.adaptive.models.sys.platform", "darwin")
@patch.dict("os.environ", {}, clear=True)
class ModelTLS(unittest.TestCase):
    @patch.object(Path, "is_file", return_value=True)
    @patch("benchmarks.adaptive.models.ssl.create_default_context")
    def test_macos_bundle_respects_overrides(self, create, _exists):
        context = create.return_value
        models.tls_context()
        context.load_verify_locations.assert_called_once_with(cafile=models.MACOS_CA)
        context.reset_mock()
        for key in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
            with patch.dict("os.environ", {key: "/custom"}):
                models.tls_context()
        context.load_verify_locations.assert_not_called()

    @patch("benchmarks.adaptive.models.build_opener")
    def test_untrusted_certificate_is_not_retried(self, build):
        opener = build.return_value
        opener.open.side_effect = models.URLError(models.ssl.SSLCertVerificationError())
        with self.assertRaisesRegex(models.NotSent, "SSL_CERT_FILE"):
            models.request("https://example.org", {"provider": "chat"}, {})
        opener.open.assert_called_once()
