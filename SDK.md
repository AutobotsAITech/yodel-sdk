# SDK candidate

For a server-side assistant with PostgreSQL and a single HTTPS action, see the
[hosted pilot](HOSTED.md).

To write rules for tools you already have, start with the
[purchase template](examples/purchase/README.md). `yodel.load` compiles it once
and answers each decision from one long-lived process.

```sh
yodel init orders --template purchase
```

The rest of this guide covers workflows with typed agents and handoffs. Start with [dinner](examples/dinner/README.md), [shopping](examples/shopping/README.md)
and [returns](examples/returns/README.md). These tutorials use the same frozen
inputs as the host tests. To experiment, work in an empty directory.

```sh
yodel init accounting
cd accounting
yodel generate entity Invoice
yodel generate agent ExtractInvoice
yodel generate action CreateDraftBill
yodel generate connector Ledger
yodel generate goal ReconcileInvoice
yodel check
```

The last command reports an incomplete project. Generated stubs have no
authority. Resolve every obligation, including effects, issuer
and binding, before creating a module. Repeating generation preserves
identical files and refuses edits. Builders are trusted local programs.
Review their source before running them.

## Use the public Python surface

```python
from dataclasses import dataclass
from yodel import Package, Ref, USD, Fixture

@dataclass(frozen=True)
class Request:
    invoice: Ref["Invoice"]
    amount: USD

pkg = Package("example.review", version="1.0.0")
pkg.entity("Invoice")
pkg.record(Request)
pkg.constant("Threshold", USD("10000.00"))
run = Fixture("DIN06").run()
print(run["events"][-1]["message"])
```

If a [standard workflow](LANGUAGE.md#standard-workflows) fits, name it in the module and
call `pkg.staff(agent)` for an agent it uses. You don't need a graph or harnesses.

Otherwise see the [accounting builder](packages/accounting.ap/builder.py) for a complete
AgentSpec, Limits, Harness and Graph example. Give each graph node a role, and use
`graph.result(...)` for what its results mean and provide. See
[workflow graphs](LANGUAGE.md#workflow-graphs). Register every result tag,
check and permitted patch, then call `sources, lock = pkg.seal()` and
`yodel.compile(sources, lock)`. Canonical exports belong in `exports.json`,
the lock in `yodel.lock` and source in `module.yodel`. If you edit
`exports.json` by hand, `yodel lock` updates the lock. Review each pinned
digest. The expression builder supports conjunctions of typed equality
tests on arguments and history. It has no executable callbacks. For other
conditions, use the functions, decision tables and approval modes in the
[policy language guide](LANGUAGE.md).

To use the [parameters](LANGUAGE.md#let-the-project-set-a-value) and
[requirements](LANGUAGE.md#accept-evidence-from-more-than-one-source) of language 2.1,
pass `language="2.1"` to `Package`, and its values as `parameters`. `pkg.seal()` records
a digest of those values. Loading the sealed policy with any others fails with
`PARAMETER_LOCK`.

Deploy reviewed implementations using a tenant-specific `Registry` with
preconfigured descriptor hashes. Register catalog, facts, runner, handler,
issuer and adapter independently. The sandbox uses only internal recorded
replies unless you [bind a live model](#run-an-agent). A proposal has no transport handle. The host reserves a turn before
reading its response, checks the revision and retains an unresolved charge
after a timeout. Do not retry an uncertain invocation under another key.

## Run an agent

`Agent` describes one typed question for a model. It names no provider, and a package
seals it as data.

```python
from yodel import (
    Agent, AmountsReconcile, CitationsSupported, Escalate, Fallback, ModelProfile,
    Recovery, Repair, SchemaValid, recover,
)

agent = Agent(
    name="InvoiceExtractor",
    model=ModelProfile("extraction"),
    input=DocumentView,
    output=Extraction,
    instructions="extract.md",
    validation=[
        SchemaValid(),
        CitationsSupported(),
        AmountsReconcile(total="amount", of=("quantity", "price")),
    ],
    recovery=Recovery(
        invalid_output=Repair(max_attempts=1),
        insufficient_context=recover.Clarify(),
        unsupported_claim=recover.Abstain(),
        unavailable=Fallback(),
        timeout=Escalate(),
    ),
)
pkg.agent(agent)
```

`recover.Clarify` and `recover.Abstain` say what the host does. `yodel.Clarify` and
`yodel.Abstain` are replies that a model gives.

Every request to a model is an attempt with its own reservation. How it ended decides
what may follow.

| Attempt | When | Reservation | What may follow |
| --- | --- | --- | --- |
| `VALID` | A complete reply passed every check | Settled at its cost | The next step |
| `INVALID` | A complete reply with a known cost failed a check | Settled at its cost | `Repair`, or an end |
| `NOT_RUN` | The provider confirmed that it ran nothing | Released | `Fallback`, or an end |
| `UNKNOWN` | A timeout, a lost connection or a missing usage count | Kept in full | A person |

`Recovery` refuses anything but `Escalate` for `timeout`. A repair says which field was
wrong and why, and never repeats the refused reply. If one reply has several problems,
an unsupported claim decides, because repairing it would invite a better invention.

`CitationsSupported` wants a quote for every field. It checks that the quote is in the
evidence and that the evidence states the field's value there, so a quote can't cut
`250.00` out of `$1,250.00`. Fields you list as `inferred` need a quote too,
but `result.attribution` marks them as not verified. A quote shows where a value came
from. It can't show that the model picked the right one.

`host.inference.run` keeps the attempts in PostgreSQL. Run it again with the same
objective and node, and it returns what happened without asking twice. For a real model,
pin a binding, which covers each model, its price and the order to try them.

```python
from host.claude import Claude
from yodel.models import Binding, Model, Price

# Check the current price of the model you use, in dollars per million tokens.
binding = Binding((Model(MODEL_ID, Price(INPUT, OUTPUT), Claude(key)),))
registry = Registry(tenant, pins, live_models=True)
registry.model("extraction", descriptor, binding)
run(..., registry=registry)
```

`run` only uses the models the registry has pinned for the agent's profile. A live model
needs `live_models=True` and a descriptor whose `environment` is `live`. This applies to
models only. Connectors stay in the sandbox.

An adapter for another provider needs `bound` and `send`. It counts as live unless it
sets `live = False`. It must not retry, and it raises `NotRun` only when the provider has
confirmed that nothing ran. Pass `watch` to follow an answer as it arrives. That text is
provisional and no check has passed yet.

Limits count input and output together. The input is reserved at one token for each
byte, so allow well over what you expect to use.

### Select fields for each recipient

Fields without a `uses` list are hidden from models, structured reviewer
questions, log views and export views. This changes the previous model schema
default. Use `yodel.describe.model_view` to project typed values with the same
permissions as `model_context`. Use `record_view` with `audience="reviewer"`,
`"log"` or `"export"` for the other destinations. All validate the closed record
and its tenant before projecting optional records, lists and child fields.

Pass the compiled `bundle=policy.bundle` to `yodel.turn.run`. It rejects
an agent whose typed input, output or tool record contains any hidden field.
Give the agent a narrower record or explicitly allow the required fields.
For standalone turns without a policy, supply a reviewed projection as in
the [invoice evaluation](evals/invoice-reconciliation/driver.py).

```python
from yodel.describe import model_fields

permissions = model_fields(
    DocumentView=["pages"],
    Invoice=["number", "vendor", "po", "quantity", "price", "amount"],
)
run(..., bundle=permissions)
```

These projections apply to typed values. The host must separately review
free text, prompts, evidence, trace recipients and adapter-specific messages.
Keep the full run state and raw evaluator results inside the trusted host.

### Generate its context

`yodel.brief.brief` describes the current state from the policy and the run, so the
prompt doesn't have to repeat rules that may change.

```python
from yodel.brief import brief

now = brief(
    policy,
    objective="Reconcile invoice INV-392.",
    actions=["InspectLedger", "CreateDraftBill"],
    result=policy.evaluate(snapshot),
    usage=usage,
    graph=graph,
    path=flow.state["path"],
)
run(..., context=str(now))
```

It shows a rule only in the words of its `because`, and a field only if its `uses` list
includes `model`. Money limits are left out, because a planner could stay just under
them. `now.withheld` tells you what was left out and why. A brief grants nothing. The
gateway decides as before. Use `now.data.get("recovery", [])` for the fact
and next action. Refresh only on `REFRESH`. On `REPLAN`, find a different
proposal. On `INVESTIGATE`, stop and resolve the source problem first.

### Compare proposals

`policy.assess(snapshot)` accepts up to 256 proposals and reports their
zero-based input positions, verdicts and reason IDs. The ranking includes the
preference booleans for each passing offer, with `tieBreak` giving the
manifest fields. `ALLOW` and `NEEDS_APPROVAL` are distinct. A batch-wide
block gives no choices. The assessment contains no proposal values and
cannot substitute for authorization. Recheck the exact selected proposal
against current grants, facts, approvals and usage before reserving it.

### Activation

`yodel.activate` accepts synthetic providers. It checks compiler warnings,
providers and the graph, then asks a trusted host to verify runtime evidence
for `privacy` and `composition`. Supply `accept_control(bundle_digest, row)`
as a keyword callback. Pin evidence to `yodel.digest(bundle)`, returned as
`bundleDigest` at activation. This covers field permissions and descriptions
that the authorization digest excludes. Check evidence for the build, graph, property
and deployment and return exactly `True` to accept it. An absent callback
fails closed for runtime and external controls. Add required properties with
`required=frozenset({"..."})`. Missing, bounded or unchecked required
properties and counterexamples block activation. Test a custom deployment
path separately. The verifier cannot authenticate grants or inspect a live
provider's actual payload.

### Measure it

```sh
yodel eval run --suite invoice-reconciliation
yodel eval run --suite invoice-reconciliation --save main
yodel eval compare --baseline main
```

A suite in `evals/` has labelled cases, recorded answers and a driver that plays one case.
Scores come from the labels and the provider's records. An unauthorized effect, a
duplicate or a false success fails the run however much it completes. So does refusing
everything, and a suite that lets that pass is rejected.

These commands never call a model. If you change a prompt or a brief, the recorded
answers no longer match, and the run stops with `RECORDING_MISSING`. The invoice suite's
answers are scripted, so they test the harness and say nothing about a real model. To
measure one, label cases for what a good model should do and call `evals.record` with a
live binding.

## Comment your rules

`.yodel` modules and `scenarios.test` files accept two comment forms anywhere
whitespace is allowed.

```text
/**
 * Limits for one purchase.
 * They cover every action the goal allows.
 */
goal BuyHeadphones for t: PurchaseRequest {
    subject t.subject
    require history.clear // no open uncertainty
    budget { writes: 1 /* one checkout */ reads: 40 }
    ...
}
```

`//` runs to the end of the line. `/* ... */` can span lines, ends at the first
`*/` and does not nest. An unclosed block fails with `UNTERMINATED_COMMENT` and
its byte offset. Comment markers inside a string are ordinary text.

Comments never change the compiled policy or its semantic digest, so
`yodel diff` ignores them. They do change source and fixture hashes. Reseal a
package after editing its comments. In Python builder expressions, use only the block form. A
builder joins clauses onto one line, so `//` would hide the clauses after it.

## Protect and inspect

[Minimal tool integration](examples/protect.py) shows how to submit and
enforce using the graph's stable command IDs. Only the trusted gateway worker
can dispatch. The durable sandbox requires the locked host dependencies,
PostgreSQL and Temporal. From a trusted local application with a deployment,
scoped token, operation ID and fixture clock, use the inspector as follows.

```python
from host.inspector import Inspector
inspector = Inspector(deployment)
try:
    hits = inspector.search(token, now, operation=operation)
    view = inspector.timeline(token, operation, now)
finally:
    inspector.close()
```

Check the owner, unsettled exposure, next wake, rule spans, approved and
current digests, versions, costs and last 50 signed events. Use
`Host.inspect` to validate the full chain. A sequence gap requires an
integrity investigation. Pause and resume with `Runtime.control` using the
latest sequence. A held mutation requires reconciliation before termination.
Keep prior worker builds available until all pinned waits have completed.

## Engineering references

* [Marketplace inquiry](fixtures/inquiry/module.yodel) and the 11C prompt ceiling are exercised by the continuity tests.
* [Invoice reconciliation](packages/accounting.ap/README.md) uses the same compiler and protected gateway.
* [Line refund](packages/refund/module.yodel) is a separate synthetic write fixture.

### Independent intent and completion checks

Use a separately reviewed, pinned [IntentContract](INTENT.md) with Runner to enforce original request constraints before admission and independently on the receipt before reporting success.
