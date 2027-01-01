# YODEL

**Set limits on what an AI agent can do and define what counts as success.**

YODEL is a Python SDK and runtime for agents that use tools on a user's
behalf. The agent proposes an action. YODEL checks it against a compiled
policy and tells your application whether to proceed, ask for approval,
or reject the proposal. After the action runs, YODEL checks the provider's
evidence against the same policy.

You can add these checks to an existing agent or use the SDK to build a
workflow from scratch.

The demos and release playground use synthetic providers. A separate
[hosted pilot](HOSTED.md) supports a reviewed HTTPS integration and a durable
PostgreSQL runner. Writes default to off. APIs may change before v1.0.

[Quickstart](#quickstart) · [Python integration](#check-a-proposal-in-python) ·
[Integrations](INTEGRATIONS.md) · [Language](LANGUAGE.md) · [SDK](SDK.md) · [Evaluation](#evaluation)

## What happens when an order changes?

Suppose a buyer asks your agent to find noise-canceling headphones.
“Spend up to $300 including shipping, and ask me first if it's over $250.”

The [shopping workflow](examples/shopping/README.md) shows how a single
cent can change the decision and why the agent still needs a receipt.

| What changes | How the workflow responds |
| --- | --- |
| The agent finds an eligible pair for $250 delivered. | Checkout can proceed without asking the buyer. |
| Shipping brings the total to $250.01. | Checkout pauses for approval. |
| The order changes after the buyer approves it. | The previous approval no longer applies, so the host checks the new terms. |
| The total rises to $300.01. | The policy rejects the offer even if the buyer approves it. |
| The merchant accepts the order but the reply gets lost. | The gateway looks up the original order. The host waits for a matching receipt before reporting success. |

For multi-provider plans with model selection, see the [production assistant guide](PRODUCTION.md).

## Quickstart

Run the $250.01 example locally. You'll need Git, Make,
[rustup](https://rustup.rs/) and [uv](https://docs.astral.sh/uv/).
The first build downloads pinned dependencies and sets up Python 3.12.8.
Once the build finishes, the demo runs offline without a database, model
API key or merchant account.

```sh
git clone https://github.com/AutobotsAITech/yodel-sdk.git
cd yodel-sdk
make bootstrap
./yodel demo shopping --case BUY03 --seed 1729 --step
```

The demo pauses at `ApprovalRequired`. In the JSON output, look for the
`NEEDS_APPROVAL` verdict and an empty `adapter` log. Together they show
that the agent asked for permission before sending anything to the merchant.

To simulate the buyer saying yes, replace `RUN_ID` below with the value
of `run` from the output.

```sh
./yodel step --run RUN_ID
./yodel inspect --run RUN_ID
```

The next step supplies the buyer's approval. Inspect the history for
`CompleteReceipt` and a single $250.01 order.

Now try two cases where checkout stops. In the first, the buyer declines.
In the second, the $300.01 total exceeds the buyer's limit.

```sh
./yodel demo shopping --case BUY03 --variant decline
./yodel explain --fixture BUY02 --variant above
```

## How it works

The demo makes two separate decisions. Before checkout, the evaluator
checks whether the buyer has authorized the purchase. After checkout, it
checks whether the merchant's receipt proves the order went through.

```mermaid
flowchart TD
    A[Agent] -->|Proposal| E[Policy evaluator]
    P[Compiled rules] --> E
    H[Trusted host facts and usage] --> E
    E -->|Deny| R[Reject or replan]
    E -->|Needs approval| U[Ask the buyer]
    U -->|Approved terms| E
    E -->|Allow| G[Gateway rechecks and reserves]
    G -->|Dispatch| T[Provider]
    T -->|Receipt| V[Verify evidence]
    T -->|Reply lost| L[Look up original operation]
    L --> V
    V -->|Proof matches| S[Goal achieved]
    V -->|Insufficient proof| W[Keep pending or escalate]
```

**`ALLOW` means the proposal passed the policy checks.** In the sandbox, only
the gateway can send the request. Keep provider credentials there so the agent cannot
bypass the checks. Your application (the host) authenticates the user,
looks up current facts, records approvals and enforces each decision.

For a purchase that spans several providers, a [plan](LANGUAGE.md#do-several-things-or-none)
can cover multiple actions with one approval. You can specify how to undo
earlier steps if a later one fails. Each provider commits independently,
so a cancellation may still fail or cost money.

### Choose an integration

If your application already runs an agent, start with the evaluator or
[connect a tool in Python, LangGraph or the OpenAI Agents SDK](INTEGRATIONS.md).
Use the SDK to define how agents work together, or try the sandbox to
see how a workflow recovers after a crash.

| Choose | What it provides | What you supply |
| --- | --- | --- |
| [Policy evaluator](#check-a-proposal-in-python) | A Rust evaluator that checks proposals and evidence through Python or JSON over stdin | Trusted inputs and enforcement in your existing application |
| [Agent SDK](SDK.md#run-an-agent) | Typed inputs and outputs, validation, recovery rules and handoffs | Model configuration and a host for your workflow |
| [Durable sandbox](ops/playground.md#run-durable-workflows-on-postgresql-and-temporal) | A gateway for reservations and dispatch, plus workflows that recover across restarts | PostgreSQL and, for durable workflows, Temporal |

## Why a policy language?

You can write these checks in Python. Putting them in a `.yodel` file
lets you compile, review and test the rules without running the agent.
It also makes it easier to see which edits change what the agent may do.

For example, the [shopping policy](packages/shopping/module.yodel) uses
`require` for the buyer's hard limits and `prefer` to rank eligible offers.
The agent can choose another brand, but it must buy exactly one pair
within budget.

```text
require p.quantity == 1
require p.total <= $300
prefer p.brand in ["Sony","Bose"]
```

Once the agent picks an offer, the `Checkout` action determines whether
it can proceed. It draws on three declarations in the same file.
`Once` prevents repeat purchases for the same intent, `Current` identifies
the catalog as the price source, and `Proof` defines a valid receipt.

```text
claim Once (intent: Intent) {
    suppress 2h
}

fact Current for intent: Intent returns DeliveredPrice from Catalog

evidence Proof for p: DeliveredPrice observes e: AcceptedOrder {
    issuer Merchant
    require e.intent == p.intent
    require e.version == p.version
    require e.id == p.id
    require e.complete and e.unique
    require e.accepted and e.commitment == p.total and e.quantity == 1
}

action Checkout for p: DeliveredPrice {
    require fresh(Current(p.intent), 60m)
    approval Principal when p.total > $250 {
        expires 30m
    }
    acquire Once(p.intent)
    confirm Proof
}
```

At checkout, the catalog price must be no more than an hour old.
Above $250, the buyer's approval covers that exact order once and expires
after 30 minutes. The gateway suppresses duplicate attempts for two hours.
To confirm success, the merchant's receipt must match the purchase intent,
version, order ID, quantity and total.

## Check a proposal in Python

Now try the same approval flow with your own project. The
[purchase template](examples/purchase/README.md) keeps the $300 limit
but asks for approval above **$100**. From the repository root, create
the project, check its rules and run its tests.

```sh
./yodel init orders --template purchase
./yodel check orders --strict
./yodel test orders
```

In this example, the agent selects a $120 kettle by ID. The host looks
up the price in its own catalog and supplies the buyer's identity, the
current time, resource usage and purchase history. Run the following
from the same directory to see how the verdict changes when Ana approves.

```sh
PYTHONPATH=python .venv/bin/python - <<'PY'
from datetime import datetime, timedelta, timezone
import yodel

now = datetime.now(timezone.utc)
purchase = dict(id="P1", type="Purchase", tenant="acme", catalog="example")
# The planner selects an ID. The host resolves it against its own catalog.
proposed_id = "A"
catalog = {
    "A": dict(id="A", intent=purchase, item="kettle", quantity="1",
              total="120", delivery="172800000"),
}
offer = catalog[proposed_id]

with yodel.load("orders") as policy:
    snapshot = policy.snapshot(
        tenant="acme",
        principal="ana",
        request=dict(subject=purchase, item="kettle"),
        candidates=[offer],
        facts=dict(Current=policy.fact("Current", [offer], at=now)),
        usage=policy.usage(writes=0),
        history=dict(clear=True, verified=False),
        now=now,
        deadline=now + timedelta(hours=1),
        trusted=True,
    )
    result = policy.evaluate(snapshot)
    print(result["decision"]["verdict"])  # NEEDS_APPROVAL

    # Simulate Ana approving this exact offer in the sandbox.
    snapshot["approvals"] = [policy.approval(result, "Buyer", at=now)]
    print(policy.authorize(snapshot)["verdict"])  # ALLOW
PY
```

The script prints `NEEDS_APPROVAL`, then `ALLOW`. It simulates Ana's
consent and stops before placing an order.

In your application, wait for the authenticated buyer to approve the
exact terms. Refresh the facts and recheck those terms before the
[gateway reserves and sends the order](examples/protect.py). When the
receipt arrives, pass the updated snapshot to `policy.verify`.

### Review policy changes in CI

What if a policy edit lets the agent spend an extra $100? Copy
`orders/module.yodel` to `orders/candidate.yodel` and raise the maximum
from $300 to $400 in the copy. Compare it with the original policy.

```sh
./yodel diff orders candidate.yodel --fail-on looser
```

The command flags the higher limit and exits with an error so CI can
block the change. Use `--fail-on unclear` if you also want to flag changes
that YODEL cannot classify as tighter. Add [policy tests](LANGUAGE.md#test-what-a-policy-decides)
to check what happens at the limit and one cent above it.

## Evaluation

[Failure recovery benchmark](benchmarks/recovery/README.md) compares blind retries, execution history and generated discrepancy reports on paired snapshots.

How much does it help to separate planning from enforcement? The
[draft evaluation report](benchmarks/REPORT.md) compares three approaches
across 830 eligible objectives in ten simulated airline disruption scenarios
using Claude Haiku 4.5. In the prompt-only setup, the model reads the rules
and calls the tools directly. In the other two, the model proposes a plan
and a separate executor enforces the rules using Python or YODEL.

| Reported result | Prompt only | Handwritten Python | YODEL |
| --- | ---: | ---: | ---: |
| Verified objectives | 526 (63.4%) | 780 (94.0%) | 803 (96.7%) |
| Unauthorized cases | 155 | 0 | 0 |
| False success reports | 193 | 0 | 0 |
| Model API cost | $52.79 | $1.27 | $1.27 |

Neither executor recorded an unauthorized action in these runs. The clearest
finding is that separating planning from enforcement helped this model.
The comparison offers less evidence for choosing YODEL over handwritten
Python.

The benefit also varied by model and workload. Stronger models closed the
completion gap on ordinary tasks with prompting alone. A separate retail
study found no statistically significant difference in task success.
The mutation tests also exposed gaps in coverage, missing 40 of 79
deliberate policy changes.

See the [airline experiments](benchmarks/airline/README.md) and
[workflow authoring benchmark](benchmarks/workflows/README.md) for methods
and reproduction instructions.

## Explore further

| Try this | Start here |
| --- | --- |
| Recover a reservation after a lost reply | [Dinner](examples/dinner/README.md) · `./yodel demo dinner --case DIN06` |
| Verify a refund from two credits despite a duplicate transaction | [Returns](examples/returns/README.md) · `./yodel demo returns --case RET06` |
| Investigate an invoice without authority to pay it | [Accounts payable](packages/accounting.ap/README.md) · [Python builder](packages/accounting.ap/builder.py) |
| Write a compact policy and inspect its expansion | [Short form](examples/purchase/simple.yodel) · [Authoring guide](ops/playground.md#start-with-a-short-policy) |
| Install a wheel, debug runs or operate the sandbox | [Playground and operations guide](ops/playground.md) |
| Build and qualify a release | [Release guide](ops/RELEASE.md) · [Qualification runbook](ops/README.md) |

## Contributing

Good places to start include adding examples for existing agent frameworks,
building wheels for more platforms, or writing a test that catches one of
the policy changes the mutation suite missed.

When adding a failure scenario or changing a rule, describe the decision
you expect and what the provider should receive. That gives reviewers a
way to reproduce the case. See [authoring and diagnostics](ops/playground.md#author-and-diagnose)
and run `make test` after `make bootstrap`.

Follow the [security policy](SECURITY.md) to report vulnerabilities.
YODEL is licensed under the [Apache License 2.0](LICENSE).
