"""The Claude adapter against a local server: what counts as an answer, and what doesn't."""

import json
import socket
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer

import yodel as y
from host.claude import Claude
from yodel.models import Binding, Model, NotRun, Price, Recorder, Request, Tape
from yodel.turn import MemoryLedger
from test_turn import agent, finish, turn

KEY = "sk-secret"
ASK = Request("Read.", {}, {}, dict(type="object"), 8000, 2)


def stream(reply, *, stop="tool_use", usage=True, name="small", calls=1):
    text = json.dumps(dict(reply=reply))
    rows = [
        dict(
            type="message_start",
            message=dict(model=name, usage=dict(input_tokens=100, output_tokens=1)),
        ),
        dict(type="ping"),
    ]
    for i in range(calls):
        block = dict(type="tool_use", name="reply", input={})
        rows.append(dict(type="content_block_start", index=i, content_block=block))
        for part in (text[:9], text[9:]):
            delta = dict(type="input_json_delta", partial_json=part)
            rows.append(dict(type="content_block_delta", index=i, delta=delta))
    end = dict(type="message_delta", delta=dict(stop_reason=stop))
    rows.append(end | dict(usage=dict(output_tokens=50) if usage else {}))
    rows.append(dict(type="message_stop"))
    return rows


class Server(HTTPServer):
    def __init__(self, *replies):
        super().__init__(("127.0.0.1", 0), Handler)
        self.replies = list(replies)
        self.asked = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.asked.append((dict(self.headers), body))
        reply = self.server.replies.pop(0)
        if isinstance(reply, int):
            self.send_response(reply)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        for row in reply:
            if isinstance(row, float):
                time.sleep(row)
                continue
            try:
                self.wfile.write(f"event: {row['type']}\n".encode())
                self.wfile.write(b"data: " + json.dumps(row).encode() + b"\n\n")
                self.wfile.flush()
            except OSError:
                return


class Adapter(unittest.TestCase):
    def serve(self, *replies):
        server = Server(*replies)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        claude = Claude(
            KEY,
            lambda seconds: HTTPConnection(
                "127.0.0.1", server.server_port, timeout=seconds
            ),
        )
        return server, claude

    def model(self, claude, name="small", **options):
        return Model(name, Price("1", "5"), claude, options)

    def test_a_whole_answer_is_streamed_and_counted(self):
        server, claude = self.serve(stream(dict(tag="Abstain", reason="é")))
        seen = []
        answer = claude.send(self.model(claude, temperature=0), ASK, seen.append)
        self.assertEqual(answer.reply, dict(tag="Abstain", reason="é"))
        self.assertEqual((answer.usage.input, answer.usage.output), (100, 50))
        self.assertEqual(len(seen), 2)
        headers, body = server.asked[0]
        self.assertEqual((body["model"], body["temperature"]), ("small", 0))
        # Input and output together stay within what was reserved.
        bound = claude.bound(self.model(claude, temperature=0), ASK)
        self.assertEqual(body["max_tokens"] + bound, 8000)
        self.assertEqual(headers["x-api-key"], KEY)
        self.assertNotIn(KEY, repr(claude) + repr(self.model(claude)) + str(body))

    def test_only_a_clear_refusal_means_that_nothing_ran(self):
        for status in (400, 401, 403, 404, 413, 429, 529):
            _, claude = self.serve(status)
            with self.assertRaisesRegex(NotRun, str(status)):
                claude.send(self.model(claude), ASK, print)
        for status in (302, 408, 500, 502, 503, 504):
            server, claude = self.serve(status, stream({}))
            with self.assertRaises(ConnectionError):
                claude.send(self.model(claude), ASK, print)
            self.assertEqual(len(server.asked), 1)
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
        claude = Claude(KEY, lambda s: HTTPConnection("127.0.0.1", port, timeout=s))
        with self.assertRaisesRegex(NotRun, "CONNECT"):
            claude.send(self.model(claude), ASK, print)

    def test_part_of_an_answer_is_not_an_answer(self):
        whole = stream(dict(tag="Abstain", reason="x"))
        overloaded = dict(type="error", error=dict(type="overloaded_error"))
        slow = [0.6] * 5
        for rows in (
            [],
            whole[:-1],
            whole[:4],
            [*whole[:4], overloaded],
            stream({}, usage=False),
            whole[1:],
            [*whole[:4], *slow, *whole[4:]],
            # Each wait is short, but together they are too long.
            [x for row in whole for x in (row, 0.4)],
        ):
            _, claude = self.serve(rows)
            with self.assertRaises((OSError, KeyError, ValueError)) as e:
                claude.send(self.model(claude), ASK, lambda event: None)
            self.assertNotIsInstance(e.exception, NotRun)

    def test_a_malformed_count_keeps_the_reservation_and_is_not_repaired(self):
        def counted(**changes):
            rows = stream(None)
            rows[0]["message"]["usage"].update(changes)
            return rows

        odd = stream(None)
        odd[-2]["usage"]["output_tokens"] = True
        for rows in (
            odd,
            counted(input_tokens=True),
            counted(input_tokens=-1, cache_read_input_tokens=100),
            counted(input_tokens=1.0),
            counted(cache_creation_input_tokens=False),
            counted(cache_read_input_tokens=-5),
            counted(cache_read_input_tokens="5"),
        ):
            server, claude = self.serve(rows, stream(finish()))
            spec = agent(limits=y.Limits(1, 20_000, 2))
            binding = Binding((self.model(claude),))
            result = turn(None, spec, binding=binding)
            self.assertEqual(result.attempts[0].outcome, "UNKNOWN")
            self.assertEqual((result.status, result.tokens), ("escalate", 20_000))
            self.assertEqual(len(server.asked), 1)
        rows = counted(cache_creation_input_tokens=None, cache_read_input_tokens=7)
        _, claude = self.serve(rows)
        answer = claude.send(self.model(claude), ASK, lambda event: None)
        self.assertEqual(answer.usage.input, 107)

    def test_a_complete_answer_without_a_usable_reply_has_a_known_cost(self):
        for rows, reason in [
            (stream({}, stop="max_tokens"), "TRUNCATED"),
            (stream({}, calls=0), "NO_REPLY"),
            (stream({}, calls=2), "NO_REPLY"),
            (stream(1.5), "NOT_JSON"),
        ]:
            _, claude = self.serve(rows)
            answer = claude.send(self.model(claude), ASK, lambda event: None)
            self.assertEqual((answer.reply, answer.reason), (None, reason))
            self.assertEqual(answer.usage.total, 150)

    def test_a_turn_repairs_falls_back_and_stops_at_an_unknown(self):
        def go(*replies):
            server, claude = self.serve(*replies)
            models = tuple(self.model(claude, n) for n in ("small", "large"))
            ledger = MemoryLedger(100_000, 10**7)
            spec = agent(limits=y.Limits(1, 20_000, 2))
            result = turn(None, spec, ledger, binding=Binding(models))
            return result, [body["model"] for _, body in server.asked]

        result, asked = go(stream(None, calls=0), stream(finish()))
        self.assertEqual((result.status, asked), ("finished", ["small", "small"]))
        result, asked = go(429, stream(finish(), name="large"))
        self.assertEqual((result.status, asked), ("finished", ["small", "large"]))
        result, asked = go(500, stream(finish()))
        self.assertEqual((result.status, asked), ("escalate", ["small"]))
        self.assertEqual(result.tokens, 20_000)
        result, asked = go(stream(finish(), name="other"), stream(finish()))
        self.assertEqual((result.status, asked), ("escalate", ["small"]))
        self.assertEqual(result.attempts[0].reason, "MODEL_DRIFT")


class Deployments(unittest.TestCase):
    def test_a_live_model_is_pinned_and_allowed_on_purpose(self):
        binding = Binding((Model("small", Price("1", "5"), Claude(KEY)),))
        descriptor = dict(
            scope="t",
            version="1",
            identity="claude",
            digest=binding.digest,
            environment="live",
        )
        pins = {"model.extraction": y.digest(descriptor)}
        with self.assertRaisesRegex(ValueError, "DEPLOYMENT"):
            y.Registry("t", pins).model("extraction", descriptor, binding)
        registry = y.Registry("t", pins, live_models=True)
        registry.model("extraction", descriptor, binding)
        found = registry.resolve("model", "extraction", pins["model.extraction"])
        self.assertIs(found, binding)
        dearer = Binding((Model("small", Price("2", "5"), Claude(KEY)),))
        with self.assertRaisesRegex(ValueError, "DEPLOYMENT"):
            registry.model("extraction", descriptor, dearer)
        # Calling it a sandbox model doesn't make it one, even when recording.
        for adapter in (Claude(KEY), Recorder(Claude(KEY), Tape()), object()):
            binding = Binding((Model("small", Price("1", "5"), adapter),))
            sandbox = descriptor | dict(environment="sandbox")
            pinned = {"model.extraction": y.digest(sandbox)}
            for allowed in (False, True):
                with self.assertRaisesRegex(ValueError, "DEPLOYMENT"):
                    y.Registry("t", pinned, live_models=allowed).model(
                        "extraction", sandbox, binding
                    )
        # Nothing else becomes live with it.
        with self.assertRaisesRegex(ValueError, "DEPLOYMENT"):
            registry.adapter("extraction", descriptor, object())


if __name__ == "__main__":
    unittest.main()
