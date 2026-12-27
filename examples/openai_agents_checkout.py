# /// script
# requires-python = ">=3.12"
# dependencies = ["openai-agents==0.29.0", "socksio==1.0.0"]
# ///
"""Run PYTHONPATH=python uv run --python 3.12 examples/openai_agents_checkout.py from the repo root."""

import asyncio
import json

import yodel
from agents import (
    Agent,
    Model,
    ModelResponse,
    RunConfig,
    RunContextWrapper,
    Runner,
    Usage,
    function_tool,
)
from checkout_replay import Checkout, ask_buyer, parse_args
from openai.types.responses import ResponseFunctionToolCall


async def needs_review(
    ctx: RunContextWrapper[Checkout], params: dict, call_id: str
) -> bool:
    verdict, _ = ctx.context.check(params["quote_id"])
    return verdict == "NEEDS_APPROVAL"


@function_tool(needs_approval=needs_review, failure_error_function=None)
def checkout(ctx: RunContextWrapper[Checkout], quote_id: str) -> str:
    """Check out the selected quote under the buyer's policy."""
    # A False approval callback skips the prompt, so check the verdict here too.
    return ctx.context.finish(quote_id)


class ScriptedModel(Model):
    """Propose a single checkout without calling a model API."""

    def __init__(self, quote_id: str, call_id: str):
        self.call_id = call_id
        self.quote_id = quote_id

    async def get_response(self, *args, **kwargs):
        call = ResponseFunctionToolCall(
            type="function_call",
            name="checkout",
            call_id=self.call_id,
            arguments=json.dumps({"quote_id": self.quote_id}),
        )
        return ModelResponse(output=[call], usage=Usage(), response_id=None)

    def stream_response(self, *args, **kwargs):
        raise NotImplementedError


async def run_checkout(host: Checkout, args, call_id: str) -> str:
    agent = Agent[Checkout](
        name="Shopper",
        model=ScriptedModel(args.quote_id, call_id),
        tools=[checkout],
        tool_use_behavior="stop_on_first_tool",
    )
    config = RunConfig(tracing_disabled=True)
    result = await Runner.run(
        agent, "Buy the headphones", context=host, run_config=config
    )
    if result.interruptions:
        (item,) = result.interruptions
        state = result.to_state()
        quote = json.loads(item.arguments)["quote_id"]
        verdict, review = host.check(quote)
        if item.name != "checkout" or verdict != "NEEDS_APPROVAL" or not review:
            raise RuntimeError("Review no longer matches this call")
        approved = ask_buyer(args, review)
        host.respond(review, approved)
        if not approved:
            state.reject(item)
            return "DECLINED"
        state.approve(item)
        result = await Runner.run(agent, state, run_config=config)
    return result.final_output


async def main() -> None:
    args = parse_args()
    with yodel.load("packages/shopping") as policy:
        host = Checkout(policy, args.case, args.bad_receipt)
        outcome = await run_checkout(host, args, "call_17")
        # BUY05 needs a new interruption for the revised terms. The previous
        # tool call is complete, so give the new proposal its own call ID.
        if outcome == "NEEDS_APPROVAL":
            outcome = await run_checkout(host, args, "call_18")
        print(outcome)


if __name__ == "__main__":
    asyncio.run(main())
