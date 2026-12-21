# /// script
# requires-python = ">=3.12"
# dependencies = ["openai-agents==0.29.0"]
# ///
"""Run PYTHONPATH=python uv run --python 3.12 examples/openai_agents_checkout.py from the repo root."""

import json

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
from openai.types.responses import ResponseFunctionToolCall

from checkout_replay import Checkout, parse_args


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

    def __init__(self, quote_id: str):
        self.quote_id = quote_id

    async def get_response(self, *args, **kwargs):
        call = ResponseFunctionToolCall(
            type="function_call",
            name="checkout",
            call_id="call_17",
            arguments=json.dumps({"quote_id": self.quote_id}),
        )
        return ModelResponse(output=[call], usage=Usage(), response_id=None)

    def stream_response(self, *args, **kwargs):
        raise NotImplementedError


def main() -> None:
    args = parse_args()
    agent = Agent[Checkout](
        name="Shopper",
        model=ScriptedModel(args.quote_id),
        tools=[checkout],
        tool_use_behavior="stop_on_first_tool",
    )
    host = Checkout(args.case)
    config = RunConfig(tracing_disabled=True)
    result = Runner.run_sync(
        agent, "Buy the headphones", context=host, run_config=config
    )

    if result.interruptions:
        (item,) = result.interruptions
        state = result.to_state()
        quote = json.loads(item.arguments)["quote_id"]
        verdict, order = host.check(quote)
        if item.name != "checkout" or verdict != "NEEDS_APPROVAL" or not order:
            raise RuntimeError("Review no longer matches this call")
        print(order["total"])
        if args.decline:
            state.reject(item)
            print("DECLINED")
            return
        host.replay_review()
        state.approve(item)
        result = Runner.run_sync(agent, state, run_config=config)

    print(result.final_output)


if __name__ == "__main__":
    main()
