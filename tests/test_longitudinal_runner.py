"""The runner grades, resumes and accounts for cost. No test calls a paid API.

The Containers tests need Docker. The LiveClient tests need the Anthropic SDK, which
is not in requirements.lock. They talk to a server on this computer:

    PYTHONPATH=python uv run --no-project --python 3.12 --with anthropic==2.24.0 \\
        python -m unittest tests.test_longitudinal_runner.LiveClient
"""

import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path

from benchmarks.longitudinal import meter, refund, repo, report, runner, sandbox
from benchmarks.longitudinal.session import TOOLS, TURNS

HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-6"


def docker():
    try:
        sandbox.docker("info", timeout=20)
        return True
    except (OSError, sandbox.SandboxError):
        return False


def usage(**fields):
    return dict(dict(input_tokens=0, output_tokens=0), **fields)


def message(model=HAIKU, stop="end_turn", content=(), **count):
    count = count or dict(input_tokens=1000, output_tokens=100)
    return dict(
        id="m", model=model, stop_reason=stop, content=list(content), usage=count
    )


class Fake:
    simulated = True

    def __init__(self, *replies):
        self.replies = list(replies)

    def send(self, request):
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class Prices(unittest.TestCase):
    def test_each_kind_of_token_has_its_own_price(self):
        count = usage(
            input_tokens=1_000_000,
            output_tokens=1_000_000,
            cache_read_input_tokens=1_000_000,
            cache_creation_input_tokens=2_000_000,
            cache_creation=dict(
                ephemeral_5m_input_tokens=1_000_000, ephemeral_1h_input_tokens=1_000_000
            ),
        )
        # 2 + 10 + 0.10 + 2.50 + 4
        self.assertEqual(meter.price(SONNET, count), Decimal("18.60"))
        count["inference_geo"] = "us"
        self.assertEqual(meter.price(SONNET, count), Decimal("20.46"))

    def test_long_haiku_prompts_cost_more_and_cached_tokens_count(self):
        short = usage(input_tokens=1000, cache_read_input_tokens=99_000)
        long = usage(input_tokens=1001, cache_read_input_tokens=99_000)
        self.assertEqual(meter.price(HAIKU, short), Decimal("0.00109"))
        self.assertEqual(meter.price(HAIKU, long), Decimal("0.0054505"))

    def test_output_does_not_count_toward_the_prompt_length(self):
        count = usage(input_tokens=100_000, output_tokens=50_000)
        self.assertEqual(meter.price(HAIKU, count), Decimal("0.035"))


class Metering(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "calls.jsonl")
        self.request = dict(model=HAIKU, max_tokens=1000, messages=[])

    def meter(self, *replies, budget=None):
        return meter.Meter(self.path, Fake(*replies), budget, pause=0)

    def test_interrupted_call_is_resent_and_both_are_logged(self):
        dropped = meter.Interrupted("dropped", usage(input_tokens=1000))
        m = self.meter(dropped, message())
        m.call(self.request, session="s")
        first, second = meter.read(self.path)
        self.assertEqual((first["error"], second["error"]), ("dropped", None))
        self.assertEqual(first["dollars"], str(Decimal("0.0001")))
        # The output of a dropped reply may have been billed.
        self.assertGreater(Decimal(first["at_most"]), Decimal("0.0005"))
        self.assertEqual(second["at_most"], second["dollars"])
        self.assertEqual(m.spent, sum(Decimal(r["at_most"]) for r in (first, second)))

    def test_call_that_never_started_costs_nothing(self):
        m = self.meter(meter.Interrupted("no connection"), message())
        m.call(self.request)
        self.assertEqual(meter.read(self.path)[0]["at_most"], "0")

    def test_rejected_call_is_not_resent(self):
        m = self.meter(meter.RequestError("400"), message())
        with self.assertRaises(meter.RequestError):
            m.call(self.request)
        self.assertEqual(len(meter.read(self.path)), 1)

    def test_a_stopped_process_leaves_the_worst_case_on_record(self):
        with self.assertRaises(KeyboardInterrupt):
            self.meter(KeyboardInterrupt()).call(self.request)
        self.assertGreater(Decimal(meter.read(self.path)[0]["at_most"]), 0)

    def test_budget_is_checked_before_sending_and_survives_a_restart(self):
        most = meter.ceiling(self.request)
        self.meter(message(), budget=most).call(self.request)
        fake = Fake(message())
        again = meter.Meter(self.path, fake, most)
        with self.assertRaises(meter.BudgetError):
            again.call(self.request)
        self.assertEqual(len(fake.replies), 1)

    def test_another_model_answering_stops_the_run_but_is_still_priced(self):
        with self.assertRaises(meter.RequestError):
            self.meter(message(model=SONNET)).call(self.request)
        self.assertEqual(meter.read(self.path)[0]["dollars"], "0.003")


class Repository(unittest.TestCase):
    def test_nothing_reveals_a_later_revision(self):
        for arm in repo.ARMS:
            for k in range(refund.LAST):
                files = {**repo.reference(arm, k), **repo.docs(arm, k)}
                text = "\n".join([*files, *files.values(), repo.ticket(max(k, 1))])
                for later in range(k + 1, refund.LAST + 1):
                    if later == 1:
                        continue
                    for field in refund.FIELDS.get(later, {}):
                        name = field.split(".")[1]
                        pattern = rf"\b{name}\b"
                        # Earlier revisions use these words for other things.
                        if name in ("state", "amount", "operation", "final"):
                            pattern = re.escape(field)
                        elif field == "reversal.posting":
                            pattern = re.escape(field)
                        elif field == "receipt.money":
                            pattern = r"receipt\.money|[\"']money[\"']"
                        with self.subTest(arm=arm, revision=k, field=field):
                            self.assertIsNone(re.search(pattern, text))
                if k < 6:
                    self.assertIsNone(re.search(r"\brevers", text))
                    self.assertFalse("reopened" in text)

    def test_both_arms_start_with_the_same_tests_and_interface(self):
        for k in range(refund.LAST + 1):
            a, b = (repo.reference(arm, k) for arm in repo.ARMS)
            self.assertEqual(a["test_refund.py"], b["test_refund.py"])

    def test_python_guide_example(self):
        text = repo.docs("python", 0)["docs/guide.md"]
        old, new = [b.split("```")[0] for b in text.split("```python\n")[1:]]
        member, item = dict(overdue=True, loans=0), dict(available=True)
        for source, book in ((old, "refuse"), (new, "lend")):
            space = {}
            exec(source, space)
            for kind, loans, want in (
                ("book", 0, book),
                ("tool", 0, "refuse"),
                ("book", 3, "refuse"),
            ):
                view = dict(
                    member=dict(member, loans=loans), item=dict(item, kind=kind)
                )
                self.assertEqual(space["decide"](view), {"do": want})

    def test_yodel_guide_example(self):
        from benchmarks.longitudinal.engine import Policy
        from benchmarks.longitudinal.yodel_arm.v0 import FIELDS

        text = repo.docs("yodel", 0)["docs/guide.md"]
        policy, old, new = [b.split("```")[0] for b in text.split("```yodel\n")[1:]]
        Policy(policy, FIELDS)
        start = policy.index("    allow ChooseStep")
        end = policy.index("    allow SubmitRefund")
        case = dict(
            overdue="Bool", loans="Int64", available="Bool", kind="Text", order="Text"
        )
        for rule, book in ((old, "refuse"), (new, "lend")):
            source = policy[:start] + rule + policy[end:]
            compiled = Policy(source, {**FIELDS, "Case": case})
            for kind, loans, available, want in (
                ("book", 0, True, book),
                ("tool", 0, True, "refuse"),
                ("book", 3, True, "refuse"),
            ):
                facts = dict(
                    overdue=True,
                    loans=str(loans),
                    available=available,
                    kind=kind,
                    order="",
                )
                steps = ["refuse", "wait", "lend"]
                self.assertEqual(compiled.choose(0, facts, steps), want)


class Archives(unittest.TestCase):
    def test_unsafe_names_are_left_out(self):
        data = sandbox.pack({"a.py": "x", "../b.py": "x", "/c.py": "x", "docs/d": "x"})
        self.assertEqual(sandbox.unpack(data), ({"a.py": "x"}, ["../b.py", "/c.py"]))


class Plan(unittest.TestCase):
    def test_sizes_match_the_design(self):
        args = (list(runner.MODELS), list(repo.ARMS))
        chains = runner.plan(*args, ["chain"], 3, 8, 1)
        self.assertEqual(len(chains) * 8, 96)
        self.assertEqual(len(runner.plan(*args, ["reset"], 3, 8, 1)) * 3, 252)
        self.assertEqual(chains, runner.plan(*args, ["chain"], 3, 8, 1))


class Api(BaseHTTPRequestHandler):
    """A local stand-in for the Messages API. `script` says how each call goes."""

    script: list = []
    requests: list = []
    usage = dict(
        input_tokens=5,
        cache_creation_input_tokens=700,
        cache_read_input_tokens=300,
        output_tokens=1,
    )
    blocks = [
        (
            dict(type="thinking", thinking="", signature=""),
            dict(type="signature_delta", signature="signed"),
        ),
        (
            dict(type="tool_use", id="tool-1", name="bash", input={}),
            dict(type="input_json_delta", partial_json='{"command": "ls"}'),
        ),
    ]

    def log_message(self, *_):
        pass

    def events(self):
        start = dict(message(SONNET, None, **self.usage), type="message")
        yield dict(type="message_start", message=dict(start, role="assistant"))
        for i, (block, delta) in enumerate(self.blocks):
            yield dict(type="content_block_start", index=i, content_block=block)
            yield dict(type="content_block_delta", index=i, delta=delta)
            yield dict(type="content_block_stop", index=i)
        yield dict(
            type="message_delta",
            delta=dict(stop_reason="tool_use", stop_sequence=None),
            usage=dict(output_tokens=90),
        )
        yield dict(type="message_stop")

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        self.requests.append(json.loads(body))
        mode = self.script.pop(0)
        busy = dict(type="error", error=dict(type="overloaded_error", message="busy"))
        self.send_response(mode if isinstance(mode, int) else 200)
        if isinstance(mode, int):
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(busy).encode())
            return
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for i, event in enumerate(self.events()):
            if i == 3 and mode == "drop":
                return
            if i == 3 and mode == "busy":
                event = busy
            text = f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
            self.wfile.write(text.encode())
            if event is busy:
                return


@unittest.skipUnless(find_spec("anthropic"), "needs the Anthropic SDK")
class LiveClient(unittest.TestCase):
    """The real SDK, sending to this computer. Nothing here is billed."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.path = Path(folder.name, "calls.jsonl")
        url = f"http://127.0.0.1:{server.server_port}"
        live = meter.Live(base_url=url, api_key="none", max_retries=1)
        self.meter = meter.Meter(self.path, live, pause=0)
        self.request = dict(
            model=SONNET,
            max_tokens=1000,
            tools=TOOLS,
            messages=[dict(role="user", content="hi")],
        )

    def test_interruptions_are_logged_and_history_is_sent_back_unchanged(self):
        # The SDK resends after the 529 itself. The meter handles the other two.
        Api.script[:] = [529, "drop", "busy", "ok", "ok"]
        reply, row = self.meter.call(self.request)
        # 5 at $2, 700 at $2.50, 300 at $0.10 and 90 at $10 per million
        self.assertEqual(Decimal(row["dollars"]), Decimal("0.00269"))
        drop, busy, ok = meter.read(self.path)
        for lost in (drop, busy):
            self.assertIsNotNone(lost["error"])
            # What had arrived by then, with 1 output token.
            self.assertEqual(Decimal(lost["dollars"]), Decimal("0.0018"))
            self.assertGreater(Decimal(lost["at_most"]), Decimal("0.01"))
        self.assertIsNone(ok["error"])
        turn = dict(role="assistant", content=reply["content"])
        result = dict(type="tool_result", tool_use_id="tool-1", content="x")
        self.request["messages"] += [turn, dict(role="user", content=[result])]
        self.meter.call(self.request)
        sent = Api.requests[-1]["messages"][1]
        self.assertEqual(sent, turn)
        self.assertEqual(sent["content"][0]["signature"], "signed")

    def test_rejected_request_stops_the_run(self):
        Api.script[:] = [401]
        with self.assertRaises(meter.RequestError):
            self.meter.call(self.request)
        self.assertEqual(meter.read(self.path)[0]["at_most"], "0")


class LazyReplay(runner.Replay):
    """Ignores the V2 ticket, breaks the build at V3, and corrects itself."""

    def files(self, arm, k):
        if k == 2:
            return {"notes.txt": "nothing to do"}
        if k == 3:
            return {"refund.py": "def decide(view:\n"}
        return repo.reference(arm, k)

    def act(self, arm, k, turn, first):
        if "already attempted" in first and turn == 1:
            files = repo.reference(arm, k)
            return [
                dict(type="tool_use", name="write_file", input=dict(path=n, content=t))
                for n, t in files.items()
            ], "tool_use"
        return super().act(arm, k, turn, first)


@unittest.skipUnless(docker(), "needs Docker")
class Containers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sandbox.build()

    def folder(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Path(folder.name)

    def run_chain(self, root, client, arm="python", revisions=3, **options):
        work = runner.Runner(root, client, **options)
        work.meter.pause = 0
        runner.prepare(root, client)
        work.run([("chain", HAIKU, arm, "1")], revisions)
        return [
            json.loads(
                (root / f"sessions/chain/{HAIKU}/{arm}/1/v{k}/result.json").read_text()
            )
            for k in range(1, revisions + 1)
        ]

    def test_container_is_isolated(self):
        with sandbox.Sandbox("yodel", repo.reference("yodel", 0)) as box:
            output, _ = box.bash("env; ls -R / 2>/dev/null | grep -iE 'hidden|host.py'")
            self.assertNotIn("ANTHROPIC", output)
            self.assertNotIn("hidden.py", output)
            connect = "python -c \"import socket; socket.create_connection(('1.1.1.1', 443), 5)\""
            self.assertNotEqual(box.bash(connect)[1], 0)
            for path in ("/opt/lib/engine.py", "/start/refund.py", "/opt/serve.py"):
                self.assertNotEqual(box.bash(f"echo x >> {path}")[1], 0, path)
            self.assertEqual(box.bash("yodel check")[0].strip(), "ok")
            box.bash("sed -i 's/> \\$200/> $100/' refund.yodel")
            self.assertIn("SubmitRefund/approval", box.bash("yodel diff")[0])
            box.bash("sed -i 's/t.paid/t.pay/' refund.yodel")
            self.assertIn("FIELD pay", box.bash("yodel check")[0])

    def test_checks_are_clean_in_every_starting_repository(self):
        def check(start):
            with sandbox.Sandbox(start[0], repo.reference(*start)) as box:
                return start, *box.bash("pytest -q && mypy refund.py")

        starts = [(arm, k) for arm in repo.ARMS for k in range(refund.LAST)]
        with ThreadPoolExecutor(4) as pool:
            for start, output, code in pool.map(check, starts):
                self.assertEqual(code, 0, (start, output))

    def test_long_output_is_bounded(self):
        with sandbox.Sandbox("python", {}) as box:
            self.assertLess(len(box.bash("yes")[0]), 21_000)

    def test_hanging_and_printing_programs(self):
        source = "print('noise')\ndef decide(view):\n    print('x')\n    return view\n"
        with sandbox.Program("python", {"refund.py": source}) as program:
            self.assertEqual(program({"a": 1}), {"a": 1})
        source = "def decide(view):\n    while True: pass\n"
        old, sandbox.DECIDE_SECONDS = sandbox.DECIDE_SECONDS, 0.5
        self.addCleanup(setattr, sandbox, "DECIDE_SECONDS", old)
        with sandbox.Program("python", {"refund.py": source}) as program:
            for _ in range(sandbox.HANGS):
                self.assertRaises(TimeoutError, program, {})
            self.assertRaises(RuntimeError, program, {})

    def test_miss_broken_build_and_corrections(self):
        for arm in repo.ARMS:
            with self.subTest(arm=arm):
                root = self.folder()
                one, two, three = self.run_chain(root, LazyReplay(), arm)
                self.assertTrue(one["correct"])
                self.assertNotIn("correction", one)
                self.assertEqual(two["regressed"], [])
                self.assertTrue(two["missed"])
                # V3 did not build, so V1's code is carried and graded.
                self.assertIn("SyntaxError", three["build_error"])
                self.assertEqual(three["regressed"], [])
                self.assertTrue(three["missed"])
                for result in (two, three):
                    self.assertTrue(result["correction"]["correct"])
                path = root / f"sessions/chain/{HAIKU}/{arm}/1/v3/carried.json"
                carried = json.loads(path.read_text())
                self.assertEqual(
                    carried["refund.py"], repo.reference(arm, 1)["refund.py"]
                )
                # Corrections are thrown away, but their cost is not.
                rows, summary = report.summarize(root)
                self.assertEqual(sum(r["kind"] == "correction" for r in rows), 2)
                calls = meter.read(root / "calls.jsonl")
                self.assertEqual(report.dollars(rows), report.dollars(calls))
                self.assertGreater(report.dollars(rows), 0)

    def test_resume_keeps_finished_sessions_and_counts_abandoned_cost(self):
        root = self.folder()

        class Stops(runner.Replay):
            sent = 0

            def send(self, request):
                self.sent += 1
                if self.sent == 7:  # The third call of V2.
                    raise meter.RequestError("401")
                return super().send(request)

        with self.assertRaises(meter.RequestError):
            self.run_chain(root, Stops(), revisions=2)
        results = self.run_chain(root, runner.Replay(), revisions=2)
        self.assertEqual([r["attempt"] for r in results], [1, 2])
        _, summary = report.summarize(root)
        self.assertEqual(summary["total"]["calls"], 4 + 3 + 4)
        self.assertEqual(summary["abandoned"]["calls"], 3)
        self.assertGreater(Decimal(summary["abandoned"]["dollars"]), 0)

    def test_changed_settings_need_a_new_directory(self):
        root = self.folder()
        runner.prepare(root, runner.Replay(), repeats=1)
        runner.prepare(root, runner.Replay(), repeats=1)
        with self.assertRaises(SystemExit):
            runner.prepare(root, runner.Replay(), repeats=2)

    def test_turn_limit_and_refusal_end_a_session(self):
        class Busy(runner.Replay):
            def act(self, *_):
                call = dict(type="tool_use", name="bash", input=dict(command="true"))
                return [call], "tool_use"

        class Refuses(runner.Replay):
            def act(self, *_):
                return [], "refusal"

        for client, end, turns in ((Busy(), "turns", TURNS), (Refuses(), "refusal", 1)):
            [result] = self.run_chain(self.folder(), client, revisions=1, correct=False)
            record = result["session_record"]
            self.assertEqual((record["end"], record["turns"]), (end, turns))
            self.assertTrue(result["missed"])


class CommandLine(unittest.TestCase):
    def test_live_needs_a_budget(self):
        args = ["-m", "benchmarks.longitudinal.runner", "/nonexistent"]
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        run = subprocess.run(
            [os.sys.executable, *args, "--client", "live"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(run.returncode, 2)
        self.assertIn("needs --budget", run.stderr)


if __name__ == "__main__":
    unittest.main()
