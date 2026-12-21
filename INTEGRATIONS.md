# Use YODEL with an existing agent framework

Keep your agent's planner and put YODEL where the framework would normally
call a tool. In these examples the agent proposes `checkout(quote_id="QuoteA")`.
The host looks up the order, asks the buyer to review a $250.01 purchase and
checks the merchant's receipt before returning `ACHIEVED`.

| Framework | Where to add YODEL | How to pause for review |
| --- | --- | --- |
| [LangGraph](#langgraph) | In a node between the planner and the tool | Call `interrupt` and resume the same thread with `Command`. |
| [OpenAI Agents SDK](#openai-agents-sdk) | In a function tool and its `needs_approval` callback | Inspect the interrupted call, record a decision and resume the run state. |

**What runs locally.** Both examples use the actual framework and YODEL's Rust
evaluator. The [BUY03 shopping scenario](examples/shopping/README.md) supplies
the order, scripted consent and synthetic receipt. There is no model API call,
database or live purchase. The examples replay an existing outcome. For a
worker that sends requests, see [Connect the gateway](#connect-the-gateway).

## Set up the examples

Run the examples from the repository root. Follow the
[build prerequisites](README.md#try-the-offline-playground) and run
`make bootstrap` once to build YODEL. Each script declares its own framework
dependency. On the first run, `uv` downloads that dependency into a separate
environment. You can run either example independently.

| Script | Run from the repository root |
| --- | --- |
| [LangGraph](examples/langgraph_checkout.py) | `PYTHONPATH=python uv run --python 3.12 examples/langgraph_checkout.py` |
| [OpenAI Agents SDK](examples/openai_agents_checkout.py) | `PYTHONPATH=python uv run --python 3.12 examples/openai_agents_checkout.py` |

Both scripts print the total presented for approval and the verified outcome.

```text
250.01
ACHIEVED
```

## Shared checkout helper

Both scripts import [`Checkout`](examples/checkout_replay.py).
The host owns the [shopping policy](packages/shopping/module.yodel), catalog,
approval and evidence. The agent supplies only a quote ID. `yodel.evaluate`
returns both the decision and the selected order, so the host can check that
the agent requested the same quote the policy evaluated.

`Fixture.run()` simulates the whole scenario up front. The helper starts at
the first snapshot. `replay_review()` advances to the recorded response for
these cases. Only the fixture can supply the YODEL approval in this demo.
`finish()` checks the terms again before it reads the receipt. An `ALLOW`
for the action and an `ACHIEVED` goal answer different questions.

## LangGraph

Run [`examples/langgraph_checkout.py`](examples/langgraph_checkout.py)
with a scripted refusal after [setup](#set-up-the-examples).

```sh
PYTHONPATH=python uv run --python 3.12 examples/langgraph_checkout.py --decline
```

Expect `250.01` then `DECLINED`. The graph stops before the receipt check.

In an existing graph, route the planner's checkout proposal to this node.
The example starts directly at the node with the planner's proposed quote.
[LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)
restart the node when the caller resumes the same thread. Keep everything
before `interrupt()` safe to repeat. Here that work only replays local data.

```python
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
```

To integrate your approval UI, show the buyer the full `terms` from the
interrupt, including seller, item, quantity, shipping and total. Resume only
after the authenticated buyer responds. Use a distinct thread ID per
workflow and a persistent checkpointer if the process can restart. On resume,
load the original review and refresh the current facts separately so that a
changed quote cannot inherit the old approval.

## OpenAI Agents SDK

Run [`examples/openai_agents_checkout.py`](examples/openai_agents_checkout.py)
with a price change after [setup](#set-up-the-examples).

```sh
PYTHONPATH=python uv run --python 3.12 examples/openai_agents_checkout.py --case BUY05
```

Expect `270` then `NEEDS_APPROVAL`. The script resumes the interrupted call,
but YODEL sees that the new $290 total needs fresh consent.

Register the [function tool](https://openai.github.io/openai-agents-python/tools/)
on your agent. Pass the host through
[local run context](https://openai.github.io/openai-agents-python/context/).
The model sees the quote ID argument. The host retains the policy inputs.

The SDK's [approval callback](https://openai.github.io/openai-agents-python/human_in_the_loop/)
decides whether to pause. **Returning `False` skips the prompt, including on
`DENY`.** The tool therefore calls `finish()` on every invocation and stops
on any verdict other than `ALLOW`.

```python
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
```

`ScriptedModel` emits one tool call.
`stop_on_first_tool` returns the tool's result directly. In an existing app,
keep your model and register `checkout` in place of the unguarded tool.

The script handles a single interrupted checkout. Use `--decline` to reject
that call and end the demo. In your app, inspect each interruption, show
the matching order and record the authenticated decision in the host.
Call `state.approve(item)` for that specific approved call or
`state.reject(item)` for a refusal. Keep the run state server-side. Store
an operation reference in context when resuming across processes, and
reload the trusted facts from your own store.

## Test the boundaries

Append any of these flags to either [run command](#set-up-the-examples).
Use `--help` to see all options.

| Flags | Expected output | What it checks |
| --- | --- | --- |
| `--case BUY01` | `ACHIEVED` | The $250 order needs no prompt. |
| `--case BUY03` (default) | `250.01` then `ACHIEVED` | One cent more requires consent and a matching receipt. |
| `--decline` | `250.01` then `DECLINED` | The buyer refuses the default order. |
| `--case BUY02` | `DENY` | Approval cannot lift the $300 limit. |
| `--case BUY05` | `270` then `NEEDS_APPROVAL` | The price changes to $290 after review. Show the revised terms before proceeding. |
| `--quote-id QuoteX` | `DENY` | The agent requests a different quote from the one YODEL selected. |

## Connect the gateway

When adapting either example to the [durable sandbox](README.md#run-durable-workflows-on-postgresql-and-temporal),
replace the replay helper with your host's operations. Keep the same
framework integration points.

1. **Prepare the proposal.** Validate user input with `yodel.intake`. Build
   the snapshot from trusted facts, identity, time and budget. Use a stable
   operation reference across retries. The [minimal tool integration](examples/protect.py)
   shows how to submit a proposal and handle required roles.
2. **Record consent.** Retain the review and sequence returned by `submit`.
   For an approved proposal, call the host's `approve` with the authorized
   principal, operation, review and expected sequence. A framework resume
   signal alone cannot grant YODEL approval.
3. **Enforce and execute.** Refresh the facts and check the decision again.
   Call `enforce` and require `RESERVED` before the gateway worker dispatches.
   Keep worker credentials out of model inputs, graph state and tool arguments.
4. **Verify or reconcile.** Verify the actual issuer and receipt against the
   goal. On a lost reply, keep the operation pending and look it up by its
   original ID. Never repeat checkout just because a node restarted.

The [sandbox host](python/host/__main__.py) implements this flow. With
PostgreSQL installed, run the following from the repository root using
YODEL's bootstrap environment.

```sh
PYTHONPATH=python .venv/bin/python -m host shopping --lose-reply
```

Look for `OUTCOME_UNKNOWN` followed by `VERIFIED`, with one provider call and
one purchase in `history`. YODEL v0.1 supports synthetic providers only.
