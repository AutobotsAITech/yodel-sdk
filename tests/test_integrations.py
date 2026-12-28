"""Checkout safety checks. Framework-specific tests use optional demo dependencies."""

import asyncio
import sys
import unittest
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from unittest.mock import patch

import yodel
from yodel.world import instant

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
with patch.object(sys, "path", [str(EXAMPLES), *sys.path]):
    from checkout_replay import Checkout


def installed(distribution):
    try:
        version(distribution)
    except PackageNotFoundError:
        return False
    return True


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.policy = self.enterContext(
            yodel.load(EXAMPLES.parent / "packages/shopping")
        )

    def test_no_prompt_and_no_second_purchase(self):
        host = Checkout(self.policy, "BUY01")
        self.assertEqual(host.finish("QuoteA"), "ACHIEVED")
        self.assertEqual(host.finish("QuoteA"), "ACHIEVED")
        self.assertEqual(host.finish("QuoteX"), "DENY")
        self.assertEqual(sum(e["kind"] == "call" for e in host.merchant.log), 1)

    def test_tool_checks_even_if_framework_skips_prompt(self):
        for case, quote, expected in [
            ("BUY02", "QuoteA", "DENY"),
            ("BUY03", "QuoteX", "DENY"),
            ("BUY03", "QuoteA", "NEEDS_APPROVAL"),
        ]:
            with self.subTest(case=case, quote=quote):
                host = Checkout(self.policy, case)
                self.assertEqual(host.finish(quote), expected)
                self.assertFalse(host.merchant.log)

    def test_revised_terms_need_their_own_answer(self):
        for approved in (False, True):
            with self.subTest(approved=approved):
                host = Checkout(self.policy, "BUY05")
                _, first = host.check("QuoteA")
                self.assertEqual(first["terms"]["total"], "270")
                host.respond(first, True)
                self.assertEqual(host.finish("QuoteA"), "NEEDS_APPROVAL")
                self.assertFalse(host.merchant.log)
                _, revised = host.check("QuoteA")
                self.assertEqual(revised["terms"]["total"], "290")
                self.assertNotEqual(first["fingerprint"], revised["fingerprint"])
                host.respond(revised, approved)
                self.assertEqual(
                    host.finish("QuoteA"), "ACHIEVED" if approved else "DECLINED"
                )
                self.assertEqual(len(host.merchant.effects), int(approved))

    def test_expired_approval_blocks_submission(self):
        host = Checkout(self.policy, "BUY03")
        _, review = host.check("QuoteA")
        host.respond(review, True)
        host.facts.update(instant=instant(1800), cutoff=instant(1800))
        self.assertEqual(host.finish("QuoteA"), "NEEDS_APPROVAL")
        self.assertFalse(host.merchant.log)

    def test_mismatched_receipt_stays_pending_without_resending(self):
        host = Checkout(self.policy, "BUY01", bad_receipt=True)
        self.assertEqual(host.finish("QuoteA"), "PENDING")
        self.assertEqual(host.finish("QuoteA"), "PENDING")
        self.assertEqual(sum(e["kind"] == "call" for e in host.merchant.log), 1)

    def test_evaluator_failure_never_reaches_merchant(self):
        host = Checkout(self.policy, "BUY01")
        with (
            patch.object(self.policy, "evaluate", side_effect=TimeoutError),
            self.assertRaises(TimeoutError),
        ):
            host.finish("QuoteA")
        self.assertFalse(host.merchant.log)

    @unittest.skipUnless(
        installed("langgraph"), "requires the LangGraph example dependencies"
    )
    def test_decline_survives_price_drop_during_interrupt(self):
        with patch.object(sys, "path", [str(EXAMPLES), *sys.path]):
            from langgraph_checkout import Command, build_graph

        host = Checkout(self.policy, "BUY05")
        graph = build_graph(host)
        config = {"configurable": {"thread_id": "price-drop"}}
        paused = graph.invoke({"quote_id": "QuoteA"}, config)
        self.assertEqual(paused["__interrupt__"][0].value["terms"]["total"], "270")
        host.reprice({"price": "220", "total": "240"})
        self.assertEqual(host.check("QuoteA")[0], "ALLOW")
        result = graph.invoke(Command(resume="decline"), config)
        self.assertEqual(result["result"], "DECLINED")
        self.assertFalse(host.merchant.log)

    @unittest.skipUnless(
        installed("openai-agents"),
        "requires the OpenAI Agents SDK example dependencies",
    )
    def test_new_tool_call_for_new_review(self):
        from argparse import Namespace

        with patch.object(sys, "path", [str(EXAMPLES), *sys.path]):
            from openai_agents_checkout import run_checkout

        host = Checkout(self.policy, "BUY05")
        args = Namespace(quote_id="QuoteA", decline=False, decline_revised=True)

        async def review_twice():
            self.assertEqual(await run_checkout(host, args, "first"), "NEEDS_APPROVAL")
            self.assertEqual(await run_checkout(host, args, "second"), "DECLINED")

        with patch("builtins.print") as output:
            asyncio.run(review_twice())
        self.assertEqual([c.args[0] for c in output.call_args_list], ["270", "290"])
        self.assertFalse(host.merchant.log)
