# /// script
# requires-python = ">=3.12"
# dependencies = ["langgraph==1.3.5"]
# ///
"""From the repository root, run PYTHONPATH=python uv run --python 3.12 examples/langgraph_checkout.py."""

from typing import TypedDict

import yodel
from checkout_replay import Checkout, ask_buyer, parse_args
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt


class State(TypedDict, total=False):
    quote_id: str
    review: dict | None
    result: str


def build_graph(host: Checkout):
    def evaluate(state: State) -> State:
        verdict, review = host.check(state["quote_id"])
        return {"result": verdict, "review": review}

    def review_order(state: State) -> State:
        # This node restarts on resume. Always consume the saved review's answer
        # before checking a new price, even if that price would skip approval.
        review = state["review"]
        answer = interrupt({"action": "Checkout", "terms": review["terms"]})
        approved = answer == "approve"
        host.respond(review, approved)
        return {"result": "RECHECK" if approved else "DECLINED"}

    def execute(state: State) -> State:
        return {"result": host.finish(state["quote_id"])}

    def route(state: State) -> str:
        return {"NEEDS_APPROVAL": "review", "ALLOW": "execute"}.get(
            state["result"], END
        )

    builder = StateGraph(State)
    builder.add_node("evaluate", evaluate)
    builder.add_node("review", review_order)
    builder.add_node("execute", execute)
    builder.add_edge(START, "evaluate")
    builder.add_conditional_edges("evaluate", route)
    builder.add_conditional_edges(
        "review", lambda state: "evaluate" if state["result"] == "RECHECK" else END
    )
    builder.add_conditional_edges(
        "execute",
        lambda state: "evaluate" if state["result"] == "NEEDS_APPROVAL" else END,
    )
    return builder.compile(checkpointer=InMemorySaver())


def main() -> None:
    args = parse_args()
    with yodel.load("packages/shopping") as policy:
        graph = build_graph(Checkout(policy, args.case, args.bad_receipt))
        config = {"configurable": {"thread_id": "order-17"}}
        result = graph.invoke({"quote_id": args.quote_id}, config)
        while result.get("__interrupt__"):
            prompt = result["__interrupt__"][0].value
            answer = "approve" if ask_buyer(args, prompt) else "decline"
            result = graph.invoke(Command(resume=answer), config)
        print(result["result"])


if __name__ == "__main__":
    main()
