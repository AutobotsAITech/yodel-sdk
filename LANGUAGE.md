# Policy language guide

This guide covers named expressions, decision tables, approval binding and field
descriptions. The [shopping module](packages/shopping/module.yodel) shows the
rest of the language. Keep integrations and application algorithms in Python.

Everything here is optional. A module that uses none of it compiles to the same
program and digest as before. A program that needs a newer evaluator lists
`expressions`, `decisions` or `approvalBinding` in its `features`, and an
evaluator refuses a feature it doesn't know.

## Name conditions and values

```yodel
const HardLimit = $300

predicate eligible(p: DeliveredPrice) {
    p.newItem and p.approved and p.inStock and p.quantity == 1
}

function goods(p: DeliveredPrice) returns USD { p.price * p.quantity }

predicate withinBudget(p: DeliveredPrice) {
    let delivered = goods(p) + p.tax + p.shipping
    delivered <= HardLimit
}
```

A predicate returns `Bool`. A function returns the type you declare. Both see
only their parameters and constants, so pass in anything else they need. They
can call each other but not themselves.

Use `let` inside any block. The name lasts until the block ends, can't shadow
another name and must be used.

```text
allow Checkout as p {
    let current = Current(p.intent)
    require eligible(p)
    require p.id == current.id
    require p.version == current.version
}
```

The compiler expands names in place. Moving a condition into a predicate leaves
the digest unchanged, so `yodel diff` reports nothing to review.

### Read a field from a fact

`Current(p.intent).version` reads the current row whose key equals the argument.
If several rows match, it uses the one with the candidate's `id`. A missing or
untrusted row is `UNKNOWN`, and two different rows are `CONFLICTED`. Neither
can satisfy a requirement.

Reading a field doesn't check the row's age. Keep
`require fresh(Current(p.intent), 60m)`, which also requires the candidate to
equal a current row.

### Match every case

```text
match s.status {
    New or Pending => $0,
    Reserved => s.price
}
```

A `match` on an enum or `Bool` must cover each value once. Any other type needs
`otherwise`. An `otherwise` that can never run is an error, so a new enum member
can't slip into it unnoticed. Where the type is known, write `New` for
`Status.New`.

### Operations

| Operation | Works on |
| --- | --- |
| `a + b`, `a - b` | Two `USD`, `Int64`, `Decimal` or `Duration` values |
| `t + d`, `t - d`, `t - u` | An `Instant` with a `Duration`, or two instants |
| `a * b` | `USD`, `Decimal` or `Duration` by a count, `USD` by a `Decimal` |
| `min(a, b)`, `max(a, b)`, `abs(a)` | Values of one ordered type (`abs` needs a number) |
| `round(a, 2)` | `USD` or `Decimal`, half to even |
| `size(xs)` | A list |
| `any(x in xs, test)`, `all(...)`, `count(...)` | A list and a condition on each item |
| `sum(x in xs, amount)` | A list and an amount for each item |

Arithmetic is exact and rounds only where you write `round`. There is no
division. Overflow, or a list longer than 256 items, is an `ERROR` and blocks
the action. `all` over an empty list is true.

## Decision tables

```yodel
decision NextAction for s: ReservationState returns Command {
    waits Wait until s.deadline => Release
    when s.status == New => Reserve
    when s.status == Pending and not s.lookedUp => Lookup
    when s.status == Pending => Wait
    when s.status == Reserved and size(s.votes) >= s.needed => Commit
    otherwise => Wait
}
```

The first row that matches wins. If a row can't be evaluated, later rows don't
run. The table returns the waiting outcome or, without a `waits` clause, none.

`waits` limits how long the table can hold. From the given instant on, `Release`
replaces `Wait`. `returns` is optional and checks outcomes against an enum. Add
`exclusive` before the brace to reject any overlap between rows.

```python
step = yodel.decide("booking", "NextAction", state, instant=now, tenant=tenant)
step["outcome"], step["rule"], step["finding"], step["expired"]
```

A decision plans the next step and grants nothing. Authorize the action it names
as usual. Conditions see only the input record, so the host must put any facts
they need there.

| Diagnostic | Meaning | Result |
| --- | --- | --- |
| `DECISION_UNREACHABLE` | A row or `otherwise` can never be chosen | Error |
| `DECISION_MISSING_CASE` | No row covers the state it prints | Error |
| `DECISION_OVERLAP` | Two rows of an `exclusive` table match one state | Error |
| `AMBIGUOUS_PRIORITY` | Two rows overlap, disagree and neither is a special case | Warning |
| `UNBOUNDED_WAIT` | `Wait`, `Hold`, `Pending`, `Retry` or `Defer` has no `waits` clause | Warning |
| `UNRESOLVED_INPUT` | A row may fail to evaluate and there is no `waits` clause | Warning |
| `OUTCOME_UNUSED` | The `returns` enum has a member the table never returns | Warning |
| `DECISION_UNPROVEN` | Over 65,536 combinations, so the analysis was skipped | Warning |

Warnings appear under `checks` in the bundle. `yodel check --strict` fails on
them. The analysis understands enums, Booleans and comparisons with literals. It
treats other conditions as independent, so an overlap or missing case may name a
state your application never produces. It never calls a reachable row unreachable.

## Choose what an approval covers

| Mode | Asks again when |
| --- | --- |
| `bind all` | Any field of the candidate changes |
| `bind material { ... }` | A listed term changes, or anything in the program |
| `bind contract Name` | A listed term, the contract version, the action or the package changes |

`bind all` is the default. The original `bind p.id bind p.total` form also covers
the whole candidate.

```text
approval Principal when p.total > $250 {
    bind material { p.item p.seller p.quote p.quantity p.total }
    expires 30m uses 1
}
```

To share terms, declare a contract and use `bind contract CheckoutTerms`. An
approval then survives an edit to an unrelated rule. Raise the version to void
outstanding approvals.

```yodel
contract CheckoutTerms version 1 for p: DeliveredPrice {
    p.item p.seller p.quote p.quantity p.total
}
```

Every mode also binds the principal, tenant, subject, claim keys, epoch, spending
cap and deadline. If one approval on an action uses full binding, all of them do.

`APPROVAL_MATERIAL` rejects terms that omit a field from:

* the approval's own `when` condition;
* the `confirm` rules of the action's evidence;
* the connector's `permittedFields` or `sums` totals; or
* a field description with `uses [effect]`.

The compiler can't infer other effects. If a field such as an action kind changes
what the provider does, mark it `effect`.

An approval only answers whether the user agreed. YODEL still checks the current
candidate against every requirement, budget and authority. The PostgreSQL host
is stricter and approves one exact reviewed document in every mode.

## Describe fields

A `record` block restates an exported record and explains it. List each field
with its exported type.

```yodel
record Vote {
    yes: Bool
        description "The restaurant agreed to hold the table"
        trust provider
        example true
    weight: Int64
        description "Seats this vote covers"
        unit "seats"
        example 2
        counterexample 0
    cost: USD
        description "Our margin on the booking"
        sensitivity restricted
        uses [policy]
}
```

| Attribute | Value | Compiler check |
| --- | --- | --- |
| `description`, `unit` | Text | |
| `source` | An issuer | The issuer exists |
| `trust` | `authoritative`, `principal`, `provider`, `model` | A `model` field may only rank candidates |
| `freshness` | A duration | An action whose rules read the field requires `fresh` within that time |
| `sensitivity` | `public`, `internal`, `confidential`, `restricted` | The last two need `uses [disclosure]` to be sent |
| `uses` | `policy`, `approval`, `ranking`, `disclosure`, `effect`, `model` | Rules use the field only as listed |
| `example`, `counterexample` | Literals, repeatable | They have the field's type and don't overlap |

Descriptions stay outside the program digest, so better wording doesn't void
approvals. `yodel diff` still reports them because they reach the model.

```sh
yodel describe shopping
yodel describe shopping --format cases
yodel describe shopping --format completions --prefix DeliveredPrice.
yodel describe shopping --format model --record DeliveredPrice
```

`docs` prints Markdown tables. `cases` lists examples, counterexamples and the
values on each side of every limit in the rules. `completions` lists names and
types for an editor. `model` prints a JSON Schema for a prompt and leaves out
fields that are confidential, restricted or not listed for `model` use. In
Python, use `yodel.describe`.

## Write it from Python

`yodel.builder` has `Constant`, `Predicate`, `Function`, `Decision`, `Contract`,
`Record` and `Field`. `Approval` takes `mode`, and each block takes `let`.

```python
from yodel.builder import Approval, Predicate

Predicate("cheap", ("p: DeliveredPrice",), ("p.total <= $300", "p.newItem"))
Approval("Principal", ("p.total", "p.quote"), "30m", 1, mode="material")
```
