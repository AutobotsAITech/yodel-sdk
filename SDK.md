# SDK candidate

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
authority. Resolve every obligation, including effects, issuer, binding
and authority, before creating a module. Repeating generation preserves
identical files and refuses edits. Builders are trusted local programs.
Review their source before running them.

## Use the public Python surface

```python
from dataclasses import dataclass
from yodel import Package, Ref, USD, Expr, Fixture

@dataclass(frozen=True)
class Request:
    invoice: Ref["Invoice"]
    amount: USD

pkg = Package("example.review", version="1.0.0")
pkg.entity("Invoice")
pkg.record(Request)
pkg.constant("Threshold", USD("10000.00"))
pkg.predicate("sameInvoice", Expr(("Request", "Request"),
                                 (("arg0.invoice", "arg1.invoice"),)))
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

Deploy reviewed implementations using a tenant-specific `Registry` with
preconfigured descriptor hashes. Register catalog, facts, runner, handler,
issuer and adapter independently. The sandbox uses only internal recorded
replies. A proposal has no transport handle. The host reserves a turn before
reading its response, checks the revision and retains an unresolved charge
after a timeout. Do not retry an uncertain invocation under another key.

## Comment your rules

`.yodel` modules and `.test` contracts accept two comment forms anywhere
whitespace is allowed.

```text
/**
 * Limits for one purchase.
 * Every goal that applies this policy inherits them.
 */
policy Protection {
    invariant history.clear // no open uncertainty
    budget { writes: 1 /* one checkout */ reads: 40 }
}
```

`//` runs to the end of the line. `/* ... */` can span lines, ends at the first
`*/` and does not nest. An unclosed block fails with `UNTERMINATED_COMMENT` and
its byte offset. Comment markers inside a string are ordinary text.

Comments never change the compiled policy or its semantic digest, so
`yodel diff` ignores them. They do change source and fixture hashes. Reseal a
package after editing its comments, and update `playground/registry.lock` for a
locked `.test` file. In Python builder expressions, use only the block form. A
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
