# SDK candidate

Start with [dinner](examples/dinner/README.md), [shopping](examples/shopping/README.md)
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

See the [accounting builder](packages/accounting.ap/builder.py) for a complete
AgentSpec, Limits, Harness and Graph example. Register every result tag,
check and permitted patch, then call `sources, lock = pkg.seal()` and
`yodel.compile(sources, lock)`. Canonical exports belong in `exports.json`,
the lock in `yodel.lock` and source in `module.yodel`. Review each pinned
digest. The expression builder supports conjunctions of typed equality
tests on arguments and history. It has no executable callbacks.

Deploy reviewed implementations using a tenant-specific `Registry` with
preconfigured descriptor hashes. Register catalog, facts, runner, handler,
issuer and adapter independently. The sandbox uses only internal recorded
replies. A proposal has no transport handle. The host reserves a turn before
reading its response, checks the revision and retains an unresolved charge
after a timeout. Do not retry an uncertain invocation under another key.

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
