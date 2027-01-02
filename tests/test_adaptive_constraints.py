"""Exercise the answer grammar and checkpoint checks without optional MLX imports."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from benchmarks.adaptive import constrained, models, multi, run


class Tokenizer:
    pieces = list("ABCDEFGHIJSTOP") + ["AB", "ST", "STOP", "OP", "K", " A", "A."]

    def get_vocab(self):
        return {piece: i for i, piece in enumerate(self.pieces)}

    def decode(self, tokens, **kwargs):
        return "".join(self.pieces[i] for i in tokens)

    def apply_chat_template(self, messages, *, enable_thinking, **kwargs):
        return [0] if enable_thinking else [1]


class AnswerProtocol(unittest.TestCase):
    def test_stop_competes_with_all_plan_prefixes(self):
        pieces = {0: "STOP", 1: "A", 2: "BC", 3: "ST"}

        def choose(scores):
            return constrained.first_token(pieces, list(pieces), scores)

        index, info = choose([1000, 999.9, 999.8, 980])
        self.assertEqual(index, 1)
        self.assertTrue(info["greedy_stop"])
        self.assertFalse(info["selected_stop"])
        self.assertLess(info["stop_mass"], 0.5)
        index, info = choose([3, 0, 0, 4])
        self.assertEqual(index, 3)
        self.assertTrue(info["selected_stop"])
        self.assertGreater(info["stop_mass"], 0.9)
        with self.assertRaises(ValueError):
            choose([float("-inf")] * 4)

    def test_grammar(self):
        tok = Tokenizer()
        grammar = constrained.Grammar(tok)

        def options(width, prefix):
            return {tok.decode([index]) for index in grammar.allowed(width, prefix)}

        self.assertEqual(options(1, ""), set("ABCDEFG") | {"S", "ST", "STOP"})
        self.assertEqual(options(1, "S"), {"T"})
        self.assertEqual(options(1, "ST"), {"O", "OP"})
        self.assertEqual(options(4, "STO"), {"P"})
        self.assertEqual(options(4, "A"), set("ABCDEFGHIJ") | {"AB"})
        self.assertEqual(options(3, "AA"), set("ABCDEFGHIJ"))
        self.assertEqual(options(4, "AAA"), set("ABCDEFGHIJ"))
        self.assertNotIn("STOP", options(4, "A"))

    def test_template_probe(self):
        tok = Tokenizer()
        tok.pieces = ["<think>", "<think></think>"]
        self.assertEqual(constrained.check_template(tok), "verified_open_to_closed")
        tok.pieces = ["A", "A"]
        tok.apply_chat_template = lambda *a, **kw: [0]
        self.assertEqual(constrained.check_template(tok), "no_template_change")
        tok.pieces = ["<think>"]
        with self.assertRaisesRegex(ValueError, "leaves thinking open"):
            constrained.check_template(tok)

    def test_policy_independent_choices(self):
        for prompt, width, result in [
            ("Offer A", 1, "G"),
            (multi.PREFIX + '{"refund_posted": true}', 3, "JJJ"),
            (multi.PREFIX + '{"refund_posted": false}', 4, "AAAA"),
        ]:

            def decode(text, count):
                self.assertEqual((text, count), (prompt, width))
                return result, 8, count, "stop", {}

            cfg = dict(provider="mlx", model="test", max_tokens=64, decode=decode)
            response = models.infer(cfg, prompt)
            self.assertEqual(response["choice"], result)
            self.assertTrue(response["answer_diagnostics"]["constrained"])

    @patch("benchmarks.adaptive.models.request")
    def test_redaction(self, request):
        secret = "<think>private</think>Secret answer A!"
        request.return_value = dict(choices=[dict(message=dict(content=secret))])
        cfg = dict(provider="chat", model="test", url="http://localhost", max_tokens=64)
        response = models.infer(cfg, "prompt")
        self.assertEqual(response["invalid_reason"], "format")
        diagnostics = response["answer_diagnostics"]
        self.assertEqual(diagnostics["characters"], len("Secret answer A!"))
        self.assertTrue(diagnostics["thinking_detected"])
        self.assertTrue(diagnostics["has_punctuation"])
        self.assertNotIn("private", json.dumps(response))
        self.assertNotIn("Secret", json.dumps(response))


class CheckpointIdentity(unittest.TestCase):
    def test_duplicate_and_resume(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = self.enterContext(closing(sqlite3.connect(":memory:")))
        db.execute("CREATE TABLE pins(key TEXT PRIMARY KEY,value TEXT)")
        configs = {}
        for name in "abcd":
            path = root / name
            path.mkdir()
            (path / "config.json").write_text("{}")
            (path / "tokenizer.json").write_text("changed" if name == "c" else "same")
            (path / "model.safetensors").write_bytes(b"1")
            (path / "shard.safetensors").write_bytes(b"2" if name == "d" else b"3")
            configs[name] = models.resolve(
                dict(provider="mlx", model=str(path), max_tokens=64)
            )
            self.assertTrue(configs[name]["constrained"])
        self.assertEqual(list(dict(run.unique_models(db, configs))), ["a", "c", "d"])
        pins = dict(db.execute("SELECT * FROM pins"))
        self.assertEqual(json.loads(pins["duplicate_of/b"]), "a")
        (root / "a" / "shard.safetensors").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checkpoint/a changed"):
            list(run.unique_models(db, configs))


class NativeDecoding(unittest.TestCase):
    def test_greedy_token_selection(self):
        try:
            import mlx.core as mx
            import mlx_lm
        except ImportError:
            self.skipTest("optional MLX-LM runtime unavailable")
        self.assertTrue(mlx_lm.__version__)
        tok = Tokenizer()
        grammar = constrained.Grammar(tok)

        class Scores:
            def __init__(self, pieces):
                self.pieces = iter(pieces)

            def make_cache(self):
                return []

            def __call__(self, inputs, cache):
                scores = [0.0] * len(tok.pieces)
                scores[tok.pieces.index(next(self.pieces))] = 4.0
                # An invalid token always has the highest unconstrained score.
                scores[tok.pieces.index("K")] = 5.0
                return mx.array([[scores]])

        class StopBias(Scores):
            def __call__(self, inputs, cache):
                scores = [0.0] * len(tok.pieces)
                scores[tok.pieces.index("STOP")] = 12.0
                scores[tok.pieces.index("AB")] = 8.0
                scores[tok.pieces.index(next(self.pieces))] = 6.0
                return mx.array([[scores]])

        # Identical logits. A strong whole-word STOP wins in joint mode,
        # but the equal-width decision still permits either action or refusal.
        self.assertEqual(
            constrained.generate(StopBias(["A"]), tok, grammar, "example", 4, 4)[0],
            "STOP",
        )
        for choice in ("A", "K"):
            info = {}
            result = constrained.generate(
                StopBias([choice]),
                tok,
                grammar,
                "example",
                4,
                1,
                diagnostics=info,
                single_step=True,
            )
            self.assertEqual(result, (choice, 1, 1, "stop"))
            self.assertEqual(info["refusal_mass"] > 0.5, choice == "K")

        for width, pieces, expected in [
            (1, ["G"], "G"),
            (1, ["ST", "OP"], "STOP"),
            (3, ["STOP"], "STOP"),
            (3, ["J", "J", "J"], "JJJ"),
            (4, ["AB", "AB"], "ABAB"),
        ]:
            result = constrained.generate(
                Scores(pieces), tok, grammar, "example", width, 4
            )
            self.assertEqual(result, (expected, 1, len(pieces), "stop"))
        result = constrained.generate(Scores(["S"]), tok, grammar, "example", 1, 1)
        self.assertEqual(result, ("", 1, 1, "length"))
