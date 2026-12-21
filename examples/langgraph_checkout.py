# /// script
# requires-python = ">=3.12"
# dependencies = ["langgraph==1.3.5"]
# ///
"""From the repository root, run PYTHONPATH=python uv run --python 3.12 examples/langgraph_checkout.py."""

from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from checkout_replay import Checkout, parse_args


class State(TypedDict, total=False):
    quote_id: str
    result: str


def build_graph(host: Checkout):
    def checkout(state: State) -> State:
        # On resume LangGraph restarts this node. Keep the first check read-only.
        quote = state["quote_id"]
        verdict, order = host.check(quote)
        if verdict == "NEEDS_APPROVAL":
            answer = interrupt({"action": "Checkout", "terms": order})
            if answer != "approve":
                return {"result": "DECLINED"}
            host.replay_review()
        elif verdict != "ALLOW":
            return {"result": verdict}
        return {"result": host.finish(quote)}

    builder = StateGraph(State)
    builder.add_node("checkout", checkout)
    builder.add_edge(START, "checkout")
    builder.add_edge("checkout", END)
    return builder.compile(checkpointer=InMemorySaver())


def main() -> None:
    args = parse_args()
    graph = build_graph(Checkout(args.case))
    config = {"configurable": {"thread_id": "order-17"}}
    result = graph.invoke({"quote_id": args.quote_id}, config)
    if result.get("__interrupt__"):
        print(result["__interrupt__"][0].value["terms"]["total"])
        answer = "decline" if args.decline else "approve"
        result = graph.invoke(Command(resume=answer), config)
    print(result["result"])


if __name__ == "__main__":
    main()
