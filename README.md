# YODEL

**Give AI agents explicit limits on what they can do and require evidence that they succeeded.**

The model proposes an action. A compiled policy decides whether the action
is allowed, needs approval, or must be rejected. Your application controls
the credentials and checks the outcome against evidence from the provider.

Use the Python SDK to check proposals from an existing agent, or run a
workflow with the PostgreSQL and Temporal sandbox.

**v0.1 ships with synthetic providers only.** The demos cannot place real
orders, book tables, or move money. APIs may change before v1.0.

[Quickstart](#quickstart) · [Python integration](#check-a-proposal-in-python) ·
[Language](LANGUAGE.md) · [SDK](SDK.md) · [Evaluation](#evaluation)

## What happens when an order changes?

A buyer wants one pair of noise-canceling headphones. They will spend up to
$300 including shipping and want to approve any total above $250.

| What happens | What the shopping workflow does |
| --- | --- |
| An eligible order totals $250 | Checkout can proceed without a prompt. |
| Shipping adds one cent | The buyer must approve $250.01 before checkout. |
| The order changes after approval | The original approval no longer covers the changed order. |
| The total reaches $300.01 | The hard limit rules out the offer even with approval. |
| The merchant accepts but the reply disappears | The gateway reconciles the original operation. The host needs a matching receipt to report success. |

## Quickstart

Install Git, Make, [rustup](https://rustup.rs/) and [uv](https://docs.astral.sh/uv/).
The first build downloads pinned dependencies and uses Python 3.12.8.
After that, the demo runs offline without a database, model key or merchant account.

```sh
git clone https://github.com/AutobotsAITech/yodel-sdk.git
cd yodel-sdk
make bootstrap
./yodel demo shopping --case BUY03 --seed 1729 --step
```

Look for `ApprovalRequired` in the JSON. The verdict is `NEEDS_APPROVAL`
and the empty `adapter` log shows that nothing went to the merchant.
Replace `RUN_ID` with the value of `run` in the output.

```sh
./yodel step --run RUN_ID
./yodel inspect --run RUN_ID
```

The script supplies approval. Look for `CompleteReceipt` and one $250.01
order. Compare that result with a refusal and an over-budget offer.

```sh
./yodel demo shopping --case BUY03 --variant decline
./yodel explain --fixture BUY02 --variant above
```

The first ends with no checkout request. The second rules out the $300.01
offer. See [all shopping scenarios](examples/shopping/README.md).

## How it works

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

**An `ALLOW` decision is not a dispatch grant.** Keep tool credentials
in the gateway. A model with independent access to the provider can bypass
the checks. The host must authenticate the principal, obtain authoritative
facts, record genuine approvals and enforce the result.

| Choose | What it provides | What you supply |
| --- | --- | --- |
| [Policy evaluator](#check-a-proposal-in-python) | A Rust evaluator that checks proposals and evidence through Python or JSON over stdin | Trusted inputs and enforcement in your existing application |
| [Agent SDK](SDK.md#run-an-agent) | Typed inputs and outputs, validation, recovery rules and handoffs | Model configuration and a host for your workflow |
| [Durable sandbox](ops/playground.md#run-durable-workflows-on-postgresql-and-temporal) | A gateway for reservations and dispatch, plus workflows that recover across restarts | PostgreSQL and, for durable workflows, Temporal |

A [plan](LANGUAGE.md#do-several-things-or-none) can group actions under
one approval and specify compensating actions if a step fails. Separate
providers can still commit independently. Undo operations can fail or incur costs.

## Why a policy language?

You can implement the same checks in Python. A `.yodel` file makes the
rules available to the compiler, test runner and reviewer without running
the planner. For example, a reviewer can see which change raises a spending
limit and which change only affects a preference.

The [shopping module](packages/shopping/module.yodel) separates the goal's
constraints from the conditions for checkout. Inside the goal, these rules
make the quantity and total mandatory while leaving the brand negotiable.

```text
require p.quantity == 1
require p.total <= $300
prefer p.brand in ["Sony","Bose"]
```

The action ties together price freshness, approval, duplicate suppression
and evidence. These declarations come from the same module.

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

The catalog price must be at most an hour old. Above $250, a single-use
approval covers the exact order for 30 minutes. The gateway uses the claim
to suppress duplicates for two hours. A merchant receipt must match the
intent, version, order ID, quantity and total.

## Check a proposal in Python

To try your own rules, create a **separate starter project**. This
[purchase template](examples/purchase/README.md) asks above **$100** and
caps spending at $300. Run everything from the repository root.

```sh
./yodel init orders --template purchase
./yodel check orders --strict
./yodel test orders
```

Here the agent selects an offer ID. The host looks up the price in a
synthetic catalog and supplies the identity, clock, usage and history.
The example checks a $120 kettle before and after simulated consent.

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

Expect `NEEDS_APPROVAL` followed by `ALLOW`. No order is sent.
In an application, pause for authenticated consent before recording approval.
Refresh the facts and recheck the terms before dispatch. Use
`policy.verify` to evaluate evidence afterwards. See the
[gateway example](examples/protect.py) for reservation and dispatch.

### Review policy changes in CI

Copy `orders/module.yodel` to `orders/candidate.yodel` and raise the
maximum from $300 to $400 in the copy. Run the comparison against the
original project.

```sh
./yodel diff orders candidate.yodel --fail-on looser
```

The command reports the expanded authority and exits with an error.
Use `--fail-on unclear` to flag changes the evaluator cannot prove are
tighter as well. See [policy tests](LANGUAGE.md#test-what-a-policy-decides)
for writing cases that exercise the boundary.

## Evaluation

The [draft evaluation report](benchmarks/REPORT.md) compares three ways
to handle 830 eligible objectives in ten synthetic airline disruption
worlds with Claude Haiku 4.5. In the Python and YODEL arms, the model
proposes a plan and a separate executor controls the tools.

| Reported result | Prompt only | Handwritten Python | YODEL |
| --- | ---: | ---: | ---: |
| Verified objectives | 526 (63.4%) | 780 (94.0%) | 803 (96.7%) |
| Unauthorized cases | 155 | 0 | 0 |
| False success reports | 193 | 0 | 0 |
| Model API cost | $52.79 | $1.27 | $1.27 |

Both independent executors avoided unauthorized actions in this study.
The results give stronger evidence for separating planning from enforcement
than for choosing one implementation. Stronger prompt-only models closed
the completion gap on ordinary workloads. The retail study found no
statistically significant difference in task success, and 40 of 79 policy
mutations survived the mutation suite. These tests leave gaps in coverage.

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

## Where to contribute next

Potential improvements include prebuilt wheels for more platforms, examples
for existing agent frameworks and tests for the surviving policy mutations.
These are open areas for exploration, with no committed release dates.

### Contributing

For a new failure scenario or a policy change, include the
expected decision and provider effects so reviewers can reproduce the case.
See [authoring and diagnostics](ops/playground.md#author-and-diagnose)
and run `make test` after bootstrap.

Follow the [security policy](SECURITY.md) to report vulnerabilities.
YODEL is licensed under the [Apache License 2.0](LICENSE).
