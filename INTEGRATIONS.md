# Use YODEL with an existing agent

Keep your planner and intercept the tool call before it reaches the provider.
The agent proposes `checkout(quote_id="QuoteA")`. Your application looks up
the order and asks YODEL two questions at different points in the workflow.

- **May we buy it?** The [shopping policy](packages/shopping/module.yodel)
  allows up to $300 delivered. Above $250, the buyer must approve the exact order.
- **Did we buy it?** The merchant must provide a matching receipt. A successful
  tool call alone cannot establish that the buyer's goal was achieved.

Start with [plain Python](#run-a-checkout), [LangGraph](#langgraph) or the
[OpenAI Agents SDK](#openai-agents-sdk). All three run the same scenarios
with the Rust evaluator and an in-memory merchant. They use scripted buyer
responses and make no model calls. **YODEL v0.1 ships with synthetic providers
only.** No example places a real order.

## Choose where to integrate

| What you need | Where YODEL fits | What your application owns |
| --- | --- | --- |
| Evaluate proposals | Call [`policy.evaluate`](#build-a-trusted-snapshot) before a tool runs | Identity, current facts, usage and the decision to stop |
| Enforce consent | Wrap the tool and [pause for review](#how-the-checkout-works) | Displaying the order, authenticating the buyer and recording their answer |
| Recover across restarts | Use the [sandbox gateway](#connect-the-gateway) for reservation, dispatch and reconciliation | Stable command IDs, durable workflow state and a trusted worker |

The first two paths can run without a database. The third adds a durable
boundary between a policy decision and a provider request.

```mermaid
flowchart TD
    A[Agent proposes a quote ID] --> H[Host resolves trusted facts]
    H --> E[Evaluate proposal]
    E -->|DENY| S[Stop or replan]
    E -->|NEEDS_APPROVAL| R[Show the saved terms]
    R -->|Declined| D[End this checkout]
    R -->|Approved| C[Record consent for those terms]
    C --> H
    E -->|ALLOW| G[Gateway rechecks and reserves]
    G -->|RESERVED| W[Worker checks and dispatches]
    W -->|Receipt| V[Verify evidence]
    W -->|Reply lost| L[Look up original operation]
    L --> V
    V -->|Matching proof| F[Report success]
    V -->|Missing or conflicting proof| P[Keep pending or escalate]
```

## Run a checkout

From the repository root, follow the [build prerequisites](README.md#quickstart)
and run `make bootstrap` once. Then run any one of these commands. Each
framework script declares its own dependencies, which `uv` downloads on first use.

| Example | Command |
| --- | --- |
| [Plain Python](examples/checkout_replay.py) | `PYTHONPATH=python .venv/bin/python examples/checkout_replay.py` |
| [LangGraph](examples/langgraph_checkout.py) | `PYTHONPATH=python uv run --python 3.12 examples/langgraph_checkout.py` |
| [OpenAI Agents SDK](examples/openai_agents_checkout.py) | `PYTHONPATH=python uv run --python 3.12 examples/openai_agents_checkout.py` |

The default [BUY03 scenario](examples/shopping/README.md) prints the
total shown to the buyer, then the result after receipt verification.

```text
250.01
ACHIEVED
```

Append `--case BUY05` to see why approval needs to cover the exact terms.
The price changes after the first approval. The original consent cannot
authorize the revised order, even though the quote ID stays the same.

```text
270
290
ACHIEVED
```

Try `--case BUY05 --decline-revised`. The buyer sees both totals, then
the checkout ends with `DECLINED` and zero merchant calls.

## How the checkout works

[`Checkout`](examples/checkout_replay.py) reads the starting catalog and
scenario inputs from the playground. It evaluates each proposal as it arrives.
The merchant creates a receipt only after the host submits an authorized order.

1. **Check the proposal.** `check()` calls `policy.evaluate`. If YODEL selects
   a different quote, the host returns `DENY`. For review, it saves the
   selected terms, operation and fingerprint together.
2. **Collect consent.** Show the seller, item, quantity, price, tax, shipping
   and total. The scripts print only the total. A refusal ends this checkout.
   On approval, `respond()` calls `policy.approval` with the saved fingerprint
   and the buyer's role. The host must authenticate the buyer first.
3. **Recheck before submitting.** Refresh the catalog, clock, history and
   usage. `finish()` checks again and stops on every result except `ALLOW`.
   In BUY05, the updated price requires a new review. Approval also expires
   after 30 minutes under this policy.
4. **Verify the receipt.** `policy.verify` checks the merchant's evidence
   against the order and operation. The example reports `ACHIEVED` only after
   verification succeeds. A mismatched commitment leaves it `PENDING`.

The examples use one host per checkout. Their in-memory result prevents
repeat calls in that process. For concurrent workers or restarts, use
[durable reservations and reconciliation](#connect-the-gateway).

### Build a trusted snapshot

For another framework, intercept its tool proposal and replace the example's
[synthetic catalog](python/yodel/world.py) with your own trusted lookup.
Keep the policy, tenant, principal, budget, clock and evidence outside the
model's arguments. Remove any direct path to the unguarded checkout tool.

Here is a complete first evaluation using the shopping package's Python API.
Run it from the repository root. The example constructs one catalog row and
starts a new objective with zero usage.

```sh
PYTHONPATH=python .venv/bin/python - <<'PY'
from datetime import datetime, timedelta, timezone
import yodel

def ref(kind, key):
    return dict(type=kind, id=key, tenant="shop", catalog="demo")

request = dict(subject=ref("Intent", "P17"))
quote_id = "QuoteA"  # The only argument supplied by the planner.
offer = dict(
    id="A", intent=request["subject"], version="1", brand="Sony",
    item=ref("Item", "HeadphonesA"), seller=ref("Seller", "SellerA"),
    quote=ref("Quote", "QuoteA"), stock=ref("Stock", "StockA"),
    newItem=True, approved=True, inStock=True, noiseCanceling=True,
    quantity="1", price="230", tax="15", shipping="5.01", total="250.01",
)
now = datetime.now(timezone.utc)
with yodel.load("packages/shopping") as policy:
    intake = policy.intake(request, "shop")
    if intake["verdict"] != "ALLOW":
        raise SystemExit(intake["verdict"])
    facts = policy.snapshot(
        tenant="shop", principal="ana", request=request, candidates=[offer],
        facts={"Current": policy.fact("Current", [offer], at=now)},
        history=dict(complete=True, clear=True, verified=False),
        now=now, deadline=now + timedelta(hours=2),
        usage=policy.usage(), trusted=True,
    )
    result = policy.evaluate(facts)
    verdict = result["decision"]["verdict"]
    if verdict in ("ALLOW", "NEEDS_APPROVAL"):
        if result["selected"]["quote"]["id"] != quote_id:
            verdict = "DENY"
    print(verdict)  # NEEDS_APPROVAL
PY
```

`intake` validates the buyer's request. The host still needs to resolve
the quote and check who can act for that buyer. `trusted=True` declares
where the facts came from. Setting it cannot authenticate model-supplied data.
On later checks, load actual usage and outstanding commitments. Resetting
usage on a retry can make an exhausted budget appear available again.

For the rest of the flow, follow [`respond` and `finish`](examples/checkout_replay.py).
The synthetic merchant has a known issuer. In your adapter, authenticate the
source of the receipt before supplying the issuer and evidence to YODEL.

## LangGraph

[The graph](examples/langgraph_checkout.py) separates evaluation, review
and execution. Route the planner's proposal to `evaluate`. When review is
required, the graph checkpoints the terms before entering `review_order`.

[LangGraph restarts the interrupted node](https://docs.langchain.com/oss/python/langgraph/interrupts)
on resume. Always consume the answer to the saved review first. If a $270
order drops to $240 while the buyer is declining, a fresh evaluation at the
top of the review node could skip the interrupt and lose that refusal.

```python
def review_order(state: State) -> State:
    # This node restarts on resume. Always consume the saved review's answer
    # before checking a new price, even if that price would skip approval.
    review = state["review"]
    answer = interrupt({"action": "Checkout", "terms": review["terms"]})
    approved = answer == "approve"
    host.respond(review, approved)
    return {"result": "RECHECK" if approved else "DECLINED"}
```

Resume with `graph.invoke(Command(resume=answer), config)` using the same
thread ID. Approval routes back to `evaluate`. Refusal ends the graph.
Use a distinct thread per workflow. The demo uses `InMemorySaver`. For
restart recovery, persist both the checkpoint and the host's review, keep
credentials out of graph state and make recording the answer idempotent.

## OpenAI Agents SDK

Register the [function tool](https://openai.github.io/openai-agents-python/tools/)
and pass the host as [local run context](https://openai.github.io/openai-agents-python/context/).
The [approval callback](https://openai.github.io/openai-agents-python/human_in_the_loop/)
decides whether to prompt. **Returning `False` also skips the prompt on
`DENY`.** The tool must independently enforce the verdict.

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

[The script](examples/openai_agents_checkout.py) proposes one call per run.
It matches the interruption to the order, records the buyer's answer in the
host, then approves or rejects that specific call. On refusal the demo exits.
On approval it resumes with `await Runner.run(agent, state, run_config=config)`.

`stop_on_first_tool` returns the tool result directly. In BUY05 that first
result is `NEEDS_APPROVAL`. The script proposes a new call with a new call ID
against the same host, so the buyer sees $290 before the merchant is contacted.
In an application, handle each interruption separately, store run state
server-side and reload trusted facts using a durable operation reference.

## Connect the gateway

The [sandbox host](python/host/__main__.py) demonstrates a separate PostgreSQL
flow. Follow the [sandbox setup](ops/playground.md#run-durable-workflows-on-postgresql-and-temporal)
for PostgreSQL 14 or later. Run as an ordinary user on macOS or Linux.
This command needs no Temporal server.

```sh
PYTHONPATH=python .venv/bin/python -m host shopping --lose-reply
```

Inspect `stages` for `OUTCOME_UNKNOWN` and then `VERIFIED`. Check that
`history.calls` and `history.effects` each contain one entry. The worker
looks up the original purchase after a lost reply.

To adapt either framework, replace the in-memory merchant path with these
[host commands](python/host/controller.py). Persist the operation, displayed
terms, review fingerprint, required roles and latest sequence server-side.

| Step | Command and required state | What to do next |
| --- | --- | --- |
| Submit | `submit` takes a command `id`, `objective`, `subject` and `expected=0` for a new objective. | Save the returned `operation`, `review`, `roles` and `sequence`. Stop on `refused`. |
| Approve | For each required role, call `approve` with the authorized identity, its own command `id`, the operation, saved review and `expected` set to the latest sequence. | Save each returned sequence before collecting the next approval. Stop on refusal. Skip this step when no roles are required. |
| Reserve | Call `enforce` with a distinct command `id`, the operation and the latest sequence from approval or submission. | Require `RESERVED`. Only the gateway worker may dispatch, subject to its final checks. |
| Reconcile | Let [`Gateway.work`](python/host/gateway.py) process pending operations. Use `Host.inspect` to follow the original operation. | Keep uncertain outcomes pending until evidence settles them. Keep worker credentials out of prompts, tool arguments and checkpoints. |

A **command ID** identifies one request. Retry the same command with the same
ID and payload. Reusing it with changed input raises `ID_REUSE`. An
**operation ID** ties the review, reservation, dispatch and evidence together.
A framework call ID identifies a tool invocation and can change during review.

[`protect.py`](examples/protect.py) shows the short path for a proposal
that needs no approval. It returns early when roles are required. Follow
[the host example](python/host/__main__.py) for the approval path and
[the multi-role tests](tests/checkout_cases.py) for sequential decisions.

## Handle failures

| Observation | Host response |
| --- | --- |
| `NEEDS_CLARIFICATION` or invalid intake | Ask for the missing information or reject the input before building a proposal. |
| `DENY`, exhausted budget or evaluator failure | Stop without dispatching. Surface the reason or retry a read-only evaluation when available. |
| `STALE_REVIEW` or expired approval | Stop the old attempt. Refresh the facts and obtain fresh consent if required. |
| `VERSION_CONFLICT` or `APPROVAL_REQUIRED` | Inspect the operation and reconcile the sequence and outstanding roles before issuing another command. |
| Concurrent proposals | Check each proposal separately. Let the gateway reserve shared claims and budgets atomically. |
| `OUTCOME_UNKNOWN` or a mismatched receipt | Keep the hold and reconcile the original operation. A restart or missing reply is insufficient reason to repeat checkout. |

The labels describe different stages. `ALLOW` is a policy verdict.
`RESERVED` and `VERIFIED` are gateway phases. `DECLINED` is how the examples
report a buyer's refusal. `ACHIEVED` and `PENDING` describe the purchase goal.

## Test the boundaries

Append these flags to any [checkout command](#run-a-checkout). Each value
in the output column appears on a separate line.

| Flags | Expected output | What it checks |
| --- | --- | --- |
| `--case BUY01` | `ACHIEVED` | Exactly $250 requires no prompt. |
| `--case BUY03` (default) | `250.01` → `ACHIEVED` | A cent more requires consent and matching proof. |
| `--decline` | `250.01` → `DECLINED` | A refusal stops the purchase. |
| `--case BUY02` | `DENY` | $300.01 exceeds the hard limit. |
| `--case BUY05` | `270` → `290` → `ACHIEVED` | Both versions require separate approvals. |
| `--case BUY05 --decline-revised` | `270` → `290` → `DECLINED` | The first approval cannot authorize the revision. |
| `--quote-id QuoteX` | `DENY` | The proposed and selected quote IDs differ. |
| `--bad-receipt` | `250.01` → `PENDING` | The merchant reports the wrong amount. |

Run the [integration tests](tests/test_integrations.py) with both frameworks
to check expiry, duplicate calls, evaluator failure and refusal during a price drop.

```sh
PYTHONPATH=python uv run --python 3.12 --with langgraph==1.3.5 \
  --with openai-agents==0.29.0 --with socksio==1.0.0 \
  python -m unittest discover -s tests -p test_integrations.py -v
```

For durable recovery cases, see [gateway retries](tests/gateway_cases.py),
[checkout and evidence tests](tests/checkout_cases.py) and the
[operations guide](ops/playground.md). To build an agent with YODEL's own
orchestrator, see the [agent SDK](SDK.md#run-an-agent).
