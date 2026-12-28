# YODEL policy language 2.1

A policy defines which actions an assistant may take, when it needs consent
and what evidence establishes success. Start with the purchase tutorial or
jump to a reference section.

* **Learn** · [First purchase](#start-with-a-single-item) · [Full policy](#the-parts-of-a-policy) · [Execution model](#execution-model)
* **Write** · [Syntax](#syntax-and-scope) · [Types](#values) · [Expressions](#operations) · [Missing values](#values-that-may-be-missing) · [Parameters](#compile-time-parameters) · [Grammar](#grammar-reference)
* **Constrain actions** · [Ranking](#candidate-ranking) · [Budgets](#budgets) · [Claims](#claims-and-concurrency) · [Facts](#facts) · [Approvals](#choose-what-an-approval-covers) · [Evidence](#evidence) · [Field permissions](#describe-fields)
* **Evaluate** · [Snapshot](#evaluation-snapshot) · [Time](#time-boundaries) · [Boolean logic](#boolean-findings) · [Verdicts](#decision-structure-and-verdicts) · [Decision tables](#decision-tables)
* **Orchestrate** · [Workflows](#standard-workflows) · [Graphs](#workflow-graphs) · [Plans](#plans-and-compensation) · [SDK guide](SDK.md)
* **Verify** · [Tests](#test-what-a-policy-decides) · [Diagnostics](#errors-and-warnings) · [Graph verification](#verify-a-graph) · [Migration](#move-from-language-20)

The bundled providers simulate external operations. The [SDK guide](SDK.md)
covers host integration and deployment.

## Start with a single item

From a built checkout, run these commands in the repository root. With the
installed CLI, use `yodel` in place of `./yodel` throughout.

```sh
./yodel init orders --template simple
./yodel check orders --strict
./yodel review orders
./yodel test orders
./yodel expand orders
```

The project contains [this short policy](examples/purchase/simple.yodel),
[connector and type definitions](examples/purchase/exports.json), a lock
and [eight test cases](examples/purchase/cases.json).

```text
language 2.1
import purchase.core

goal BuyItem for request: Request {
    use SingleItemPurchase version 1 {
        item request.item
        maximum $300
        ask Buyer above $100
        prefer delivery within 3d
    }
}
```

Version 1 accepts these four clauses in order in a standalone goal. Supply
a field of the request, literal USD limits with the approval threshold between
zero and the cap, a declared buyer role and a positive duration. The goal checks
the order total and cumulative spend against the same maximum. It requires a
matching item, a single unit, one write, a matching current quote, one-use approval
above the threshold and an accepted receipt at the quoted price. The purchase
manifest must cover the write, count the total, provide the required guarantees
and permit exactly item and quantity. An incompatible connector fails compilation.

`yodel review orders` shows the resulting rules and links to numbered case
expectations where available. Those expectations are inputs to `yodel test`.
Its fixture helper can synthesize matching quotes. Also test an independent stale,
contradictory or wrong-issuer quote. The receipt in this template omits quantity.

`yodel expand orders` prints the ordinary declarations with the same semantics,
including the 15-minute quote age, 30-minute approval and 24-hour duplicate claim.
Line numbers marked `expanded` refer to that output. To add exceptions, save
the output separately, review it and replace the module with that file.
The compiler rejects extra declarations mixed into the shorthand.

The [test fixture](examples/purchase/cases.json) starts with a current quote, clear history and unused
budgets. Each row below changes only the indicated input.

| Change | Expected verdict | Why |
| --- | --- | --- |
| Total is `$100` | `ALLOW` | Approval applies strictly above the threshold |
| Total is `$100.01` | `NEEDS_APPROVAL` | The buyer must agree |
| Same total with the buyer's valid approval | `ALLOW` | The other checks still pass |
| Total is `$300.01`, even with approval | `DENY` | The proposal fails the hard cap |
| Quote is exactly 15 minutes old | `NEEDS_EVIDENCE` | The freshness window has ended |
| One write already used | `BUDGET_EXHAUSTED` | The next write would exceed the budget |

## The parts of a policy

Use `yodel init orders --template purchase` in a fresh directory to start
with the [full module](examples/purchase/module.yodel). It uses `t` for
the request that the short form calls `request`.

```text
language 2.1
import purchase.core

// What the assistant may do on its own, and what counts as done.
goal BuyItem for t: Request {
    subject t.subject
    require history.clear // nothing from an earlier attempt is unresolved
    budget { writes: 1 spend: $300 }
    allow PlaceOrder as p {
        require p.intent == t.subject
        require p.item == t.item
        require p.quantity == 1
        require p.total <= $300
        prefer p.delivery <= 3d
    }
}

action PlaceOrder for p: Offer {
    require p == Current(p.intent)
    approval Buyer when p.total > $100 { expires 30m }
    acquire Once(p.intent)
    confirm Placed
}

// What the shop says now. A stale or missing answer blocks the order.
fact Current for intent: Purchase returns Offer from Catalog fresh 15m

// Stops a second order for the same request.
claim Once(intent: Purchase) { suppress 24h }

// What the shop's receipt has to show.
evidence Placed for p: Offer observes e: Order {
    issuer Shop
    require e matches p on intent, item
    require e.accepted and e.charged == p.total
}
```

| Block | What it decides |
| --- | --- |
| `goal` | The actions allowed, and the rules and limits for them |
| `action` | What it takes to act, who has to agree and which evidence proves it |
| `fact` | A record the host looks up, who vouches for it, how to find the row and how old it may be |
| `claim` | Which operations conflict and how long the host suppresses repeats |
| `evidence` | What a receipt from one issuer has to show |
| `plan` | Several actions agreed to with one answer, and what undoes each |
| `decision` | Choose a named outcome from ordered conditions without authorizing it |
| `const`, `param`, `function` | Define reusable values, project settings and expressions |
| `contract` | Specify the terms that an approval binds |
| `record` | Describe exported fields and restrict their use |
| `strategy` | The [standard workflow](#standard-workflows) or graph a goal runs on. Leave it out if you only need decisions |

| Clause | Goes in | Meaning |
| --- | --- | --- |
| `require X` | `goal`, `allow`, `action`, `evidence` | Refuse unless `X` is true. In a `goal` it covers every action |
| `require X when Y` | The same places | Require `X` when `Y` holds |
| `prefer X` | `allow` | Rank proposals that satisfy `X` first |
| `budget { ... }` | `goal`, `allow` | Stop when usage plus this action would pass a limit |
| `approval Role when X { ... }` | `action` | Ask this role. Several roles must all say yes |
| `approval none because "..."` | `action` | Nobody has to agree, and why |
| `mention name: "..." when X` | `approval` | [Tell whoever is asked](#conditional-approval-disclosures) about X |
| `acquire Claim(...)` | `action` | Hold a claim before acting |
| `confirm Name` | `action` | The evidence that proves it was done |
| `confirm X` | `goal` | What else has to hold before the goal is done. Most goals need nothing here |

A goal refuses any action it doesn't allow. To make sure that nobody allows one by mistake,
list it under `excluded` in `exports.json`. Allowing it is then an `ACTION_EXCLUDED` error,
and an agent's brief says it is off limits.

## Execution model

For the purchase above, the **request** identifies the item the buyer wants.
Each **candidate** is a proposed order. A **fact** records what the catalog
observed. A **receipt** is the shop's response. The **evidence** declaration
specifies which checks that receipt must pass.

| Stage | Who does what |
| --- | --- |
| Compile | The compiler resolves declarations against the locked package, checks types and validates policy structure. |
| Evaluate | The host authenticates the request and supplies a snapshot. The evaluator checks goal requirements, filters candidates, ranks survivors and evaluates approval conditions for the selection. |
| Ask | For `NEEDS_APPROVAL`, the host presents the terms and disclosures, records the answer, refreshes inputs and evaluates again. |
| Commit | For `ALLOW`, the host must still reserve budget, acquire claims and consume applicable approvals against current shared state. |
| Dispatch | The host sends the authorized operation through the connector. The provider determines whether the external effect occurs. |
| Verify | The host authenticates the receipt. The evaluator checks the operation, time, issuer and evidence rules. Reconcile uncertain outcomes before attempting another write. |

A decision describes one snapshot. Calling `evaluate` or `authorize` alone
does not reserve resources, send an order or establish that it succeeded.
See [Runner](RUNNER.md) for persistence and recovery.

## Language fundamentals

### Syntax and scope

Start with `language 2.1`, then one `import` matching the exported module,
then any [includes](#share-a-file). Declarations follow. The purchase
shorthand takes no includes or additional declarations. Later examples
are fragments unless they show a complete module.

* Names are case-sensitive. Start with an ASCII letter or underscore,
  then use letters, digits or underscores. Avoid reserved words and the
  compiler's `_item` prefix. Use `//` for a line comment and `/* ... */`
  for a non-nesting block comment.
* Start a goal with `subject` pointing to an entity reference. The request
  variable is visible in the goal and its `allow` blocks. Use `allow PlaceOrder`
  alone for no extra restrictions, or introduce a proposal with
  `allow PlaceOrder as p { ... }` and supply at least one clause.
* An action binds its own proposal. Its clauses can appear in any order.
  Inside an approval, put any `mention` clauses first, then an optional
  `bind`, then the required `expires`. Omit `when` to always ask.
* An evidence block binds the proposal and receipt separately. Start
  with `issuer`, then give at least one `require`.
* A conditional requirement means `(not Y) or X` for `require X when Y`.
  A [source fault](#facts) can still block evaluation. A condition
  controls whether the rule must hold, not which data the host may expose.

| Common error | Correction | Reason |
| --- | --- | --- |
| `p.total <= 300` | `p.total <= $300` | The total is USD and a bare integer is Int64 |
| `$1 <= p.total <= $300` | `p.total >= $1 and p.total <= $300` | Chained comparisons give `SYNTAX_COMPARE` |
| `p.total <= t.optionalLimit` for an optional USD field | `p.total <= (t.optionalLimit else $300)` | Supply a fallback or guard the value to avoid `UNCHECKED` |

### One goal per module

A module requires one goal. The compiler reports `GOAL` if it is missing
and `GOAL_MULTIPLE` if a second goal is present. Put another goal in its own
folder and load it as its own policy. Each keeps its own digest, approvals and
usage. Modules can [share declarations](#share-a-file). A module also imports one package of types. Share a package by listing it
under `dependencies` in `exports.json`.

<a id="what-the-compiler-fills-in"></a>

### Compiler inference and defaults

An action's effects and what its connector has to guarantee come from the manifest in
`exports.json`. Exactly one manifest has to fit.

A goal that uses a [standard workflow](#standard-workflows) doesn't have to allow the reads
the workflow makes, such as `Look`. In a declaration, write `Load` for `EntityRef<Load>`.

### Values

Use policy literals in source and canonical JSON values in snapshots.
The [primitive schemas](schemas/primitives.json) include accepted and
rejected examples. Numeric JSON strings have no leading plus, unnecessary
leading zeros, exponent or trailing fractional zeros.

| Type | Policy literal | Snapshot JSON |
| --- | --- | --- |
| `Bool` | `true` | `true` |
| `Text` | `"kettle"` | `"kettle"` |
| `Int64` | `1` | `"1"` |
| `Duration` | `15m` | `"900000"` in milliseconds |
| `Decimal` | `0.125` | `"0.125"` with up to 38 digits and 18 fractional places |
| `USD` | `$250.50` | `"250.5"` with at most two fractional places |
| `Date` | `date "2027-01-31"` | `"2027-01-31"` |
| `Instant` | `instant "2027-01-31T09:00:00Z"` | `"2027-01-31T09:00:00.000Z"` |

Duration literals use a positive integer and `ms`, `s`, `m`, `h` or `d`.
Use double quotes and JSON escapes for text. A `List<Text>` can be
written as `["kettle", "toaster"]`. An absent `Optional<Text>` is `none`
in a typed expression and `null` in JSON. The [purchase fixture](examples/purchase/cases.json)
shows an `EntityRef<Purchase>` with `id`, `type`, `tenant` and `catalog`.

USD arithmetic is exact and can pass through fractions of a cent. A USD
literal, constant or field can't hold one. Use a `Decimal` for a finer rate.

### Operations

From tightest to loosest, expressions group as follows.

1. Field access, calls and parenthesized expressions
2. Multiplication
3. Addition and subtraction
4. Optional fallback (`else`), which groups to the right
5. Comparisons, membership (`in`), `is known`, `is unknown` and `matches`
6. `not`
7. `and`
8. `or`

Write `p.total >= $1 and p.total <= $300`. Comparisons cannot be chained.
Use `p.item in ["kettle", "toaster"]` for membership. Parenthesize mixed
`and` and `or` expressions to make the grouping explicit.

| Operation | Works on |
| --- | --- |
| `a + b`, `a - b` | Two `USD`, `Int64`, `Decimal` or `Duration` values |
| `t + d`, `d + t`, `t - d` | An `Instant` and a `Duration` give an `Instant` |
| `t - u` | Two instants give a `Duration` |
| `a * b` | Two `Int64` or `Decimal` operands, `USD` with either, or `Duration` with `Int64`, in either order |
| `min(a, b)`, `max(a, b)`, `abs(a)` | Values of one ordered type (`abs` needs a number) |
| `round(a, 2)` | `USD` or `Decimal`, half to even. Places must resolve to an integer from 0 through 18 |
| `size(xs)` | A list |
| `any(x in xs, test)`, `all(...)`, `count(...)` | A list and a condition on each item |
| `sum(x in xs, amount)` | A list and an amount for each item |

Arithmetic is exact and rounds only where you write `round`. There is no
division. Overflow, or a list longer than 256 items, produces an `ERROR`
[expression finding](#boolean-findings). `all` over an empty list is true.
Use `yodel.load(path, strict_arithmetic=True)` to keep an evaluated
computation error from being masked by a decisive Boolean sibling. This
changes the compiled feature set. Ordinary optional absence stays distinct.
Print `yodel.review.truth_table()` after importing `yodel.review` for
the underlying six-value algebra before applying faults.

## Values that may be missing

An `Optional` value has to be checked before a rule can use it:

```text
require listed: d.total >= post.price when post.price is known
require wanted: t.broker is unknown or t.broker == post.broker
```

The check has to come first in the same rule: in `when`, on the left of `and` or `or`, or as the
subject of a `match`. Without one, `post.price` is an `UNCHECKED` error. Otherwise
`risk != Blocked` would pass when nobody knows the risk. Two values that may both be missing can
be compared, and are equal if both are.

`else` gives another value instead:

```text
require near: post.deadhead <= t.maxDeadhead else limits.maxDeadhead else 200.0
```

A function can use its parameters unchecked, and each rule that calls it is held to this.

## Match every case

```text
match s.status {
    New or Pending => $0,
    Reserved => s.price
}
```

Each explicit pattern must be unique. For an enum or `Bool`, list every
value or use `otherwise` for the remaining values. The compiler rejects
an unreachable fallback. Omit the fallback when adding an enum member
should force a review. A reachable fallback will also handle new members.
Other subject types require `otherwise`. Where the type is known, write `New` for
`Status.New`.

The subject can be a comparison, as in
`match t.revision >= 7 { true => $450, false => $300 }`.

<a id="name-conditions-and-values"></a>

## Constants, functions and local bindings

```yodel
const HardLimit = $300

function eligible(p: DeliveredPrice) {
    p.newItem and p.approved and p.inStock and p.quantity == 1
}

function goods(p: DeliveredPrice) returns USD { p.price * p.quantity }

function withinBudget(p: DeliveredPrice) {
    let delivered = goods(p) + p.tax + p.shipping
    delivered <= HardLimit
}
```

A function returns `Bool` unless you declare another type. It sees only its
parameters and constants, so pass in anything else it needs. Functions can call
each other but not themselves.

Use `let` in a goal, `allow`, action, evidence, function or decision block. The name lasts until the block ends, can't shadow
another name and must be used.

```text
allow Checkout as p {
    let current = Current(p.intent)
    require eligible(p)
    require p.id == current.id
    require p.version == current.version
}
```

The compiler expands names in place. Moving a condition into a function leaves
the digest unchanged, so `yodel diff` reports nothing to review. After an edit to
a function, `diff` lists every rule that uses it.

<a id="let-the-project-set-a-value"></a>

## Compile-time parameters

A parameter is a constant that a project may change, within bounds that the policy
sets.

```text
param ApprovalThreshold = $100 within [$0 .. $300]
param QuoteLifetime = 15m within [1m .. 30m]
```

The default gives the type: `Bool`, `Text`, `Int64`, `Decimal`, `USD` or `Duration`.
`within` is optional, includes both ends and works for types that have an order. The default and
the bounds are written out, not worked out.

Set a value in `yodel.toml`. Leave one out to use its default.

```toml
[parameters]
ApprovalThreshold = "125"
QuoteLifetime = "600000"
```

Amounts and counts are strings, durations are strings of milliseconds, and a Bool is
`true` or `false`. The value is settled when the policy is compiled. A request, a
model or the environment can't change it.

Use parameters for limits such as `expires`, `elapsed`, `suppress` and
the age of a fact.

Every value and bound is part of the digest, used or not. `yodel diff` shows the old and
new value, where each came from and the rules it affects. Setting a value to its own
default changes only where it came from.

<a id="say-it-once"></a>

## Reusing declarations and rules

A shorter form means exactly what it stands for. It gives the same program and digest as
writing it out in the same order, so either form can replace the other. `yodel fmt` wraps lines
over 100 characters.

### Rules that actions share

List several actions, then give each a block for what is its own:

```text
allow PlaceBid, BookLoad as d {
    require open: Posting(t.load).available
}
allow BookLoad as d {
    require atListed: d.total == Posting(t.load).listed
}
```

Everything said about an action has to hold, so another block can only make it stricter. Use the
same name for the proposal in each. An action has one block of its own at most.

Actions can share clauses in the same way. A shared declaration leaves out `confirm`, and each
action still needs a declaration that has it:

```text
action PlaceBid, BookLoad for d: Deal {
    approval Driver { expires 15m }
}
action PlaceBid for d: Deal { acquire Bidding(d.load) confirm BidPlaced }
```

A `let` in the goal, before the first `allow`, can be used in every block.

### Compare several fields

```text
require sameTrip: d matches Posting(t.load) on origin, destination, pickup
```

This stands for `d.origin == Posting(t.load).origin and ...`. Put it in parentheses if a comma
follows, as in a list of arguments.

### Share a file

```text
language 2.1
import deals.core
include "../common.yodel"
```

An included file can have constants, parameters, functions, facts, claims and evidence, and nothing else. They
count as the module's own, and those it doesn't use are left out. The types they name have to be in the
module's own package. The file has to be in the module's folder or the one above. Clients of
`yodel-core` pass its text under `includes`, by the name in the module.

## Action rules and enforcement

### Where to put a rule

Goal requirements apply to the whole request. The evaluator checks
`action` and `allow` requirements for each candidate before ranking.

* Put what this request needs in `allow`, where the request `t` has a name.
* Put what every use of the action needs in `action`.
* Put what holds for the whole goal, such as `history.clear`, in `goal`.

Rules and remaining budgets filter each candidate before ranking. With $80 left,
a $70 slower offer beats a $90 fast offer. A stale quote can exclude one option.
A source fault that requires investigation blocks the batch. The first differing
`prefer` wins, followed by the package's `outcomes` order and a deterministic
comparison of the proposal. A host chooser may pick another passing option.
Make a binding condition a `require`.

Verify only the proposal that was authorized. Verification checks the terms again
without charging the completed operation twice. Quote age at dispatch and an age
required by the receipt evidence are separate checks.

### Candidate ranking

Suppose the purchase goal gives delivery time priority over price.

```text
allow PlaceOrder as p {
    require p.intent == t.subject
    require p.item == t.item
    require p.quantity == 1
    require p.total <= $300
    prefer p.delivery <= 1d
    prefer p.total <= $100
}
```

With current quotes, unused budgets and no prior approval, all three
candidates satisfy the requirements.

| Candidate | Total | Delivery | Preferences in order | Rank |
| --- | --- | --- | --- | --- |
| A | $150 | 1 day | true, false | 1 |
| B | $90 | 2 days | false, true | 2 |
| C | $200 | 3 days | false, false | 3 |

The evaluator selects A and returns `NEEDS_APPROVAL`. It checks approval
after ranking, so B receives no automatic advantage for being below the
threshold. Reverse the preferences to rank B first. If the host chooses B
independently, submit B alone for fresh authorization.

### Budgets

| Meter | Counts |
| --- | --- |
| `writes`, `reads`, `steps`, `interruptions`, `disclosures`, `contacts`, `tokens` | A number |
| `elapsed` | Time since the start, as in `24h`. Usage calls it `elapsedSeconds` |
| `spend`, `liability`, `inferenceCost` | Money |

Counters add the action's cost from the manifest. `spend` and `liability` add an amount from the proposal,
so the manifest names the field, as in `"amounts": {"spend": "total"}`. Every applicable limit must hold. The evaluator checks
`usage + cost <= limit` before ranking. A missing meter produces
`USAGE_UNKNOWN`. Initialize usage once and carry it forward across attempts.

Use nonnegative literals or names for limits. Write `elapsed: 30m` in a
policy and `"elapsedSeconds": "1800"` in usage. The duration must resolve
to whole seconds. The `inferenceCost` limit is USD, while its usage accepts
a Decimal so that sub-cent costs accumulate.

### Claims and concurrency

`claim Once(intent: Purchase) { suppress 24h }` defines a suppression
window. `acquire Once(p.intent)` adds a claim key to the decision. The
[engine](src/engine.rs) derives it from the qualified claim name, tenant
and evaluated arguments. Two quotes for the same purchase share that key
even when their prices differ. A different purchase has a different key.

Two workers might each see zero usage and receive `ALLOW` for a $200 order
against a $300 budget. To enforce the policy across workers, the host must:

1. Recheck shared usage, approval availability and claim conflicts at commit.
2. Atomically reserve the cost, acquire the claims, consume the approvals and
   persist the operation ID and exact terms before sending. If the state
   changed, abort the reservation and evaluate again.
3. Keep the durable record across restarts. If the reply is lost, retain
   the claim and look up the original operation. A timeout alone cannot
   establish that the provider did nothing.
4. Settle reservations against the confirmed outcome. Enforce the suppression
   window for completed work and release claims only when the host's
   recovery rules permit it.

A claim coordinates workers that share a store. Provider idempotency handles
repeated delivery of the same operation. Check the connector's guarantees
before retrying. Even distinct claims can compete for one budget.

### Facts

Say how old a fact may be where you declare it:

```text
fact Current for intent: Purchase returns Offer from Catalog fresh 15m
    because "The price is out of date."
```

A row from this issuer must be younger than 15 minutes to count as current.
At 15 minutes or later, the reason is `Current.fresh` with the code `STALE`. A fact that no rule
reads isn't checked.

`require p == Current(p.intent)` also holds the proposal to that row, so a changed price
stops the order.

Use `fresh` in a rule that needs a younger fact, or needs an age only sometimes:

```text
require fresh(Profile(t.traveler), 1d) when o.international
```

It can ask for less than the fact's own age, but not for more. If the fact returns the
proposal's own type, `fresh` also needs the proposal to equal the row.

What the host observed is one object that speaks for every subject, or a list of
separate observations. `policy.fact(name, rows, at=...)` builds one.

| Part | Meaning |
| --- | --- |
| `issuer`, `observed`, `rows` | Who answered, when, and what they said. Required |
| `subject` | The one key this look was about. No rows then means it has none |
| `recorded` | When the host learned it, if later. It must be by the snapshot's `cutoff` |
| `validUntil` | When the issuer's answer lapses. It applies even without `fresh`. If looks tie, the earliest holds |
| `version` | The issuer's version. The highest wins, then the latest look |
| `evidence` | A digest or reference to what the issuer sent. It is reported, not checked |

For a given key the [evaluator](src/engine.rs) selects observations in this order.

1. Keep observations for this subject or for all subjects. An empty set
   gives `MISSING`. An untrusted snapshot with a matching observation
   gives `UNTRUSTED`.
2. Keep only observations from the declared issuer. A mixed list can still
   supply a valid answer. If none match the issuer, the result is `ISSUER`.
3. Apply the [time checks](#time-boundaries). If none qualify, the result
   is `FUTURE`. Choose the highest version, then the latest observation,
   then the earliest expiry. Conflicting rows at the winning version, or
   at the winning instant for unversioned observations, give `CONFLICTED`.

The host authenticates observations before supplying them. A **faulty source**
(`ISSUER`, `UNTRUSTED` or `CONFLICTED`) blocks a requirement even if
another branch would satisfy it.

`policy.evaluate` reports the facts relevant to the selected candidate.
If all are refused, it aggregates the worst reported states across candidates.
An unnecessary branch of `or` can drop non-faulty observations from the
report. Treat `facts` as recovery guidance, not a complete access log.

| `status` | `action` | Meaning |
| --- | --- | --- |
| `CURRENT` | | It can be used |
| `STALE`, `MISSING`, `FUTURE` | `REFRESH` | Look it up again |
| `NO_ROW` | `REPLAN` | It is current, but doesn't match the proposal |
| `ISSUER`, `UNTRUSTED`, `CONFLICTED` | `INVESTIGATE` | Looking again may not help |

`yodel.facts.refreshes(result)` lists only what to look up again, and
`yodel.facts.explain(result)` puts it in words:

```text
NEEDS_EVIDENCE

LedgerState INV-1
    Age 1m 13s. Valid for 1m.

Packet INV-1
    Age 2m. Valid for 5m.

Required action
    Refresh LedgerState INV-1.
```

### Read a field from a fact

`Current(p.intent).version` reads the current row whose key equals the argument.
When several rows match and the fact returns the proposal type, the evaluator
filters by the candidate's `id`. Identical remaining rows count as one.
No row gives `UNKNOWN` in the expression. Conflicting rows or an untrusted
source [block the decision](#facts), even in an alternative branch.

If the fact [says how old it may be](#facts), reading a field checks that too.

<a id="accept-evidence-from-more-than-one-source"></a>

## Accept a fact from more than one source

Join the sources with `or`. Name the requirement to give it a stable ID.

```text
require quoted: fresh(Current(p.intent), QuoteLifetime) or fresh(Backup(p.intent), 5m)
```

Assume both facts return the proposal type. A current source must contain
the proposed row. The table isolates this one rule.

| Current | Backup | Result | Recovery |
| --- | --- | --- | --- |
| CURRENT | STALE | Pass | None |
| STALE | CURRENT | Pass | None |
| STALE | MISSING | Unresolved | Refresh both |
| STALE | NO_ROW | Unresolved | Refresh Current or replan |
| NO_ROW | NO_ROW | Unresolved | Replan |
| CURRENT | CONFLICTED | Blocked | Investigate Backup |
| CURRENT | ISSUER | Blocked | Investigate Backup |

[`refreshes(result)`](python/yodel/facts.py) lists only entries marked
`REFRESH`. A valid observation with no matching row calls for `REPLAN`.
When either source satisfies the rule, the other source's missing or stale
answer alone does not trigger a refresh.

See the [purchase example with two catalogs](examples/purchase-sources/README.md).

## Boolean findings

A requirement must resolve to true. False gives `DENY`, unknown or stale
gives `NEEDS_EVIDENCE`, and a remaining conflict or error gives `BLOCKED`,
subject to [verdict precedence](#decision-structure-and-verdicts).

Both operands of `and` and `or` are evaluated. The table gives **and / or**
for each pair of expression findings. F means false, T true, U unknown,
S stale, C conflicted and E error. `not` exchanges T and F and preserves
the other four.

| Left / right | F | T | U | S | C | E |
| --- | --- | --- | --- | --- | --- | --- |
| F | F / F | F / T | F / U | F / S | F / C | F / E |
| T | F / T | T / T | U / T | S / T | C / T | E / T |
| U | F / U | U / T | U / U | S / S | C / C | E / E |
| S | F / S | S / T | S / S | S / S | C / C | E / E |
| C | F / C | C / T | C / C | C / C | C / C | E / E |
| E | F / E | E / T | E / E | E / E | E / E | E / E |

**Source faults override this table.** For example, `true or X` resolves
to true if X is an ordinary arithmetic error, but a conflicting observation
read by X still blocks the requirement. An exhausted evaluation step limit
also blocks the decision. An optional field containing `none` is a value
that can be tested explicitly. A missing observation leaves the expression
unresolved.

From a built checkout, compare the table with the core's `truth` operation.

```sh
echo '{"op":"truth"}' | target/release/yodel-core
```

## Decision tables

```yodel
decision NextAction for s: ReservationState returns Command {
    when s.status == New => Reserve
    when s.status == Pending and not s.lookedUp => Lookup
    when s.status == Pending and s.lookedUp and s.waited >= 1h => Release
    when s.status == Pending => Wait
    when s.status == Reserved and size(s.votes) >= s.needed => Commit
    otherwise => Wait
}
```

By default the first matching row wins. Add `unique` before the opening
brace to require disjoint explicit rows, even if they return the same outcome.
The compiler rejects an overlap or an analysis above the enumeration limit.
A unique table checks all explicit rows at runtime. The fallback does not count.
For an ordinary table, the first row that matches wins. If a row can't be evaluated, later rows don't
run and the table returns nothing. Give a table that waits a row that ends the wait, as
`s.waited >= 1h` does here. `returns` is optional and checks outcomes against an enum.

```python
step = yodel.decide("booking", "NextAction", state, instant=now, tenant=tenant)
step["outcome"], step["rule"], step["finding"]
```

A decision plans the next step and grants nothing. Authorize the action it names
as usual. Conditions see only the input record, so the host must put any facts
they need there.

| Diagnostic | Meaning | Result |
| --- | --- | --- |
| `DECISION_UNREACHABLE` | A row or `otherwise` can never be chosen | Error |
| `DECISION_MISSING_CASE` | No row covers the state it prints | Error |
| `AMBIGUOUS_PRIORITY` | Two rows overlap, disagree and neither is a special case | Warning |
| `UNRESOLVED_INPUT` | A row may fail to evaluate, and then no row is chosen | Warning |
| `OUTCOME_UNUSED` | The `returns` enum has a member the table never returns | Warning |
| `DECISION_UNPROVEN` | Over 65,536 combinations, so the analysis was skipped | Warning |

Warnings appear under `checks` in the bundle. `yodel check --strict` fails on
them. The analysis understands enums, Booleans and comparisons with literals. It
treats other conditions as independent, so an overlap or missing case may name a
state your application never produces. It never calls a reachable row unreachable.

## Independent approval and deployment limits

For a named approval, require a number of distinct people (1–256) and
optionally exclude the principal and effective actor. An exclusion alone
requires one identified reviewer. The host must authenticate canonical
person IDs and check current role membership. Each rule counts separately.

```text
approval large: Accountant when p.amount > $10000 {
    quorum 2 distinct people
    exclude principal, actor
    expires 24h
}
```

An independent deployment owner can also require extra conditions before
ranking. A restriction file is supplied separately at compilation. Every
write needs coverage when using this profile.

```text
restrict Org for PlaceOrder as x: Offer {
    require cap: x.total <= $150
}
```

See [policy controls](POLICY_CONTROLS.md) for activation, review, host
responsibilities, rolling budgets and independent receipts.

## Choose what an approval covers

By default an approval covers the whole proposal and compiled program.
Changing either requires a new approval if the action still needs one. Keep it that way unless you have a reason to leave a field out.

To cover less, name the terms in a contract:

```yodel
contract CheckoutTerms version 1 for p: DeliveredPrice {
    p.id p.version p.item p.seller p.quote p.quantity p.total
}
```

```text
approval Principal when p.total > $250 { bind CheckoutTerms expires 30m }
```

A contract binds the listed values, contract identity and version, compiled
action and package, claim keys, tenant, subject and any explicit operation
ID. An unrelated rule change can leave the approval valid. Raise the
contract version to invalidate outstanding approvals.

Both forms bind the principal, epoch, spending cap and deadline. The
[fingerprint](src/engine.rs) also incorporates the delegation chain when
supplied and the applicable [mentions](#conditional-approval-disclosures).
An approval must match the role and fingerprint, have been issued by
the cutoff, and be neither revoked nor used. It expires at the stated age.
A decline from a required role takes precedence even after terms change
while the host still supplies that decline.

| Change since approval | Default binding | All approvals use contracts |
| --- | --- | --- |
| A listed term changes | Invalid | Invalid |
| Only an unlisted, non-material proposal field changes | Invalid | May remain valid |
| An unrelated compiled rule changes | Invalid | May remain valid |
| The action, principal, epoch, deadline or applicable mentions change | Invalid | Invalid |
| The approval expires, is revoked or has been used | Invalid | Invalid |

For the purchase example, after an authenticated yes, create the record with
`policy.approval(result, "Buyer", at=now)` using the reviewed `evaluate`
result. Include it in a fresh snapshot and authorize again. The host
must persist consumption so that a one-use approval cannot be reused.

Approvals on one action share their terms. A change to a term that either lists
voids both, so list each term once. If one approval has no contract, all of them cover
everything.

`APPROVAL_MATERIAL` rejects terms that omit a field from:

* the `when` condition of any approval on the action;
* the rules of the action's evidence, except the arguments of its claim;
* the connector's `permittedFields` or `sums` totals; or
* a field description with `uses [effect]`.

The compiler can't infer other effects. If a field such as an action kind changes
what the provider does, mark it `effect`.

An approval only answers whether the user agreed. YODEL still checks the current
candidate against every requirement and budget. The PostgreSQL host
is stricter and always approves one exact reviewed document.

<a id="tell-the-person-who-approves"></a>

### Conditional approval disclosures

Some things don't rule an action out, but the person who agrees to it should know:

```text
approval Driver {
    mention lowPrice: "That's below what this lane usually pays." when d.total < Usual(d.load).low
    expires 15m
}
```

If the condition holds, `policy.evaluate` lists it under `mentions` and `policy.mentions(result)`
returns the words. `Runner` adds them to its question. Other hosts have to show them. A case in
`cases.json` can list the names it expects, as in `"mentions": ["lowPrice"]`.

A yes covers what was mentioned with it. If something else applies by the time the action runs, it
asks again. A plan's review doesn't show what an undo would mention, so an undo that mentions
something to the role that agreed to the plan asks again too. A missing input can yield
`NEEDS_EVIDENCE`. A faulty source yields `BLOCKED`. The words themselves stay outside the digest,
like `because`.

## Evidence

Every rule of the evidence that an action confirms has to hold. To ask for more than one
block, write `confirm Placed` and `confirm Charged`. They read the same receipt, so they
share an issuer.

For `policy.verify(snapshot)`, keep only the authorized proposal in
`candidates`. Supply the typed `receipt`, its `issuer` and `observed` time.
The receipt's `operation` must match the operation from `evaluate`. The
host must authenticate the receipt, set `trusted` and include the receipt
digest in `evidence`. The candidate digests from `policy.snapshot` alone
are insufficient.

The [core verifier](src/engine.rs) requires an observation no later than
`cutoff` or `instant`, strictly before `deadline` and less than five minutes
old. This window is independent of the quote's `fresh 15m`. Missing or
unusable proof yields `PROOF_REQUIRED`, or `DEFICIENCY` when `closed` is
true. An unproven write may already have happened. Reconcile its outcome
before considering another attempt.

## Describe fields

A `record` block explains the fields of an exported record. Describe only the
fields you need to. You may restate a type, as in `yes: Bool`, and the compiler
checks it. Restate it for a field named after an attribute, such as `unit`.

```yodel
record Vote {
    yes
        description "The restaurant agreed to hold the table"
        example true
    weight
        description "Seats this vote covers"
        unit "seats"
        example 2
        counterexample 0
    cost
        description "Our margin on the booking"
        uses [policy]
}
```

| Attribute | Value | Compiler check |
| --- | --- | --- |
| `description`, `unit` | Text | |
| `unchecked` | Text that says why no rule reads the field | [A rule would do as well](#resolving-static-analysis-warnings), and none does |
| `uses` | `policy`, `approval`, `ranking`, `disclosure`, `effect`, `model`, `reviewer`, `log`, `export` | A list restricts each use. A field with a list must include `disclosure` to go to a provider. |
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
types for an editor. `model` prints a JSON Schema for a prompt. A field is
hidden unless its `uses` explicitly includes `model`. This applies at every
level, including inside optional records and lists. The brief follows the
same rule. `reviewer`, `log` and `export` each grant separate access.
`approval` allows a field to affect the approval decision and binding.
Only `reviewer` includes it in the structured question sent for review.

A connector grants access to top-level fields via its locked `permittedFields`.
A local `uses` list can further restrict that grant. Every nested child needs
explicit `disclosure`. A provider cannot receive a field solely because it has
`uses [disclosure]`. The connector must allow it too.

<a id="what-the-host-supplies"></a>

## Evaluation snapshot

Pass one snapshot per action with one or more candidates. The Python
[`policy.snapshot`](python/yodel/policy.py) helper takes `now`, sets both `instant` and
`cutoff` to it, derives `subject` from the request, defaults `epoch` to
`"1"` and computes candidate digests. See the [working example](examples/purchase/README.md#ask-for-a-decision).
A field the evaluator doesn't know is an error, so a misspelling can't switch a
check off.

| Field | Contents |
| --- | --- |
| `request`, `subject`, `tenant`, `principal` | What was asked, about what, and for whom |
| `actor`, `delegation` | Optional authenticated delegate and ordered grants from the principal. See [delegation](RUNNER.md#delegating-a-request) |
| `candidates` | The proposals to choose from |
| `action` | The full name of the action, required if the module declares several |
| `facts` | For each fact, its `issuer`, when it was `observed` and its `rows` |
| `usage` | How much of each budget is spent. `spend` and `liability` are `USD`, `inferenceCost` is a `Decimal` and the rest are `Int64` |
| `approvals` | Every answer so far: `role`, `issued`, `fingerprint`, `declined`, `revoked`, `used` |
| `history` | What the host knows about earlier attempts |
| `instant`, `cutoff`, `deadline`, `epoch` | Now, the latest evidence to consider, when to stop and the request's revision |
| `trusted` | The host, not the model, looked these values up |
| `evidence` | Digests of what was considered |
| `spendCap` | Optional principal limit on the proposed amount, separate from cumulative usage |
| `receipt`, `issuer`, `observed`, `closed` | [Verification inputs](#evidence) and whether the proof window has closed |
| `coverage`, `remaining`, `stepLimit` | Host checks for intent coverage, remaining tenant resources and evaluation steps |

The [snapshot validator](python/yodel/snapshot.py) also accepts host flags.
`missingPolicy`, `conflict`, `paused`, `guardMissing` and `incomplete` block
the decision. `prohibited` and `unentitled` deny it. `ambiguous` requests
clarification and `exhausted` signals budget exhaustion. Derive these
values from host state. Never let a model assert its own authority or trust.

### Time boundaries

| Check | Boundary |
| --- | --- |
| Fact observation | `observed <= instant`. Both `observed` and `recorded` must be at or before `cutoff`. Missing `recorded` defaults to `observed`. |
| Freshness at authorization | `instant - observed < fresh`. Equality is stale. |
| Issuer expiry | At authorization, `instant >= validUntil` makes the observation stale even without an age limit. |
| Approval | `issued <= cutoff` and `0 <= instant - issued < expires`. |
| Dispatch authorization | `instant < deadline`. At the deadline the request is expired. |
| Receipt | Observed by the cutoff and current instant, strictly before the deadline and less than five minutes old. Verification can occur after the deadline. |
| Elapsed budget | The host supplies cumulative whole seconds. Usage plus cost may equal the limit. |

Keep the facts that supported dispatch. During verification the engine
skips the dispatch-time age and issuer-expiry checks while rechecking
proposal requirements. Age checks apply again inside receipt evidence.

<a id="read-a-decision"></a>

## Decision structure and verdicts

`policy.authorize(snapshot)` returns the decision directly.
`policy.evaluate(snapshot)` returns it under `result["decision"]` along with
the selected proposal, operation, fingerprint and other evaluation details.
Use `policy.assess(snapshot)` for an advisory comparison of candidates.

**Only an authorization verdict of `ALLOW` permits dispatch.** A proposal
can be selected while approval is pending or a goal requirement fails.
When a decision has several reasons, the first applicable verdict in this
table wins. Inspect all reasons before deciding how to recover.

| Verdict | Meaning | What to do |
| --- | --- | --- |
| `BLOCKED` | A source, guard or evaluation failed | Stop and investigate |
| `DENY` | A requirement failed, authority is absent or a person declined | Stop or change the request |
| `NEEDS_CLARIFICATION` | The request is ambiguous or lacks a subject | Ask the user |
| `NEEDS_EVIDENCE` | A required input, usage reading or proof is missing or stale | Inspect the fact status and reasons |
| `NEEDS_APPROVAL` | A required answer is missing or expired | Show the selected proposal and applicable mentions |
| `BUDGET_EXHAUSTED` | A limit would be exceeded | Stop |
| `ALLOW` | All applicable checks passed | Enforce claims and consume approvals before dispatch, then verify the receipt |

`reasons` pairs each rule with a code. The rule is named after its place in the
file. `orders.BuyItem.allow.1.require.2` is the second requirement of the first
`allow` in `BuyItem`. [Give a rule a name](#name-rules-and-explain-them) if you refer
to it elsewhere, because its place changes when you add another above it.

## Name rules and explain them

A name and a reason are both optional, and either works alone:

```text
allow PlaceOrder as p {
    require withinLimit: p.total <= $300 because "It costs more than you said to spend."
}
```

| Part | Effect |
| --- | --- |
| `withinLimit:` | The rule's ID is `orders.BuyItem.PlaceOrder.withinLimit`, wherever it stands |
| `because "..."` | What to tell a customer. It follows any `when` and precedes the body of an `approval` |

Both work on `require`, `prefer`, `confirm` and `approval`, as
in `approval large: Buyer when p.total > $100 because "It costs a lot." { ... }`. Inside
an `allow`, the ID has the action's name. Anywhere else it has the block's.

```python
for reason in policy.reasons(decision):
    print(reason["rule"], reason["code"], reason["because"])
```

The words are in the bundle under `messages`, outside the program, so better words don't
void an approval. `yodel diff` lists them under Wording, and they need a review because
customers read them. A name is part of the program. Adding or changing one changes the
digest, so do it while few approvals are open.

Once one rule has `because`, `yodel check --strict` asks for a name and words on every
other `require` that can refuse an action.

## Agent recovery

### Help an agent recover from a refusal

Use `policy.feedback` to get the verdict, the policy author's messages and
the names of alternatives that pass now. The host supplies a label and a
snapshot with one candidate for each alternative.

```python
decision = policy.authorize(requested)
if decision["verdict"] == "DENY":
    hint = policy.feedback(
        decision,
        alternatives=[("standard delivery", standard), ("pickup", pickup)],
    )
    print(hint["messages"], hint["alternatives"])
```

Only include labels, wording and choices the recipient may see. Build
the snapshots from the same trusted facts as the original proposal.
The helper checks alternatives only for `DENY`. A proposal that still
needs approval or evidence stays off the list. Messages come from failed
requirements and required approvals. A rule without wording contributes
no message.

The list says what passes this check. It makes no prediction about later
steps. Check the selected proposal again with current facts before dispatch.

### Discover prerequisites and rank permitted actions

`policy.rank_actions` searches for a short sequence of allowed actions
ending in one of the requested operations. For example, a support agent
may need to enable roaming and add data before transferring a call. The
host describes what the tools do. The policy determines which steps are
required and in what order they can run.

```python
def proposals(state):
    # The application builds one ordinary authorization snapshot per tool.
    return {name: make_snapshot(name, state) for name in ("enable", "refuel", "transfer")}

def project(state, name):
    if name == "enable":
        return {**state, "roaming": True}
    if name == "refuel":
        return {**state, "over_limit": False}
    return None

result = policy.rank_actions(
    {"roaming": False, "over_limit": True},
    goals=["transfer"],
    proposals=proposals,
    project=project,
    max_steps=3,
)
```

With both repairs permitted and both conditions required for transfer,
`recommended` is `"enable"` and `prerequisites` is `["enable", "refuel"]`.
The first entry of `ranked` is
`{"action": "enable", "steps": 3, "path": ["enable", "refuel", "transfer"]}`.
The reverse order is equally short. Ties between first actions use their
labels. The prerequisites describe one route. Other routes may require
different actions.

* Pass a JSON object containing everything that affects later choices,
  including remaining budgets and consumed permissions. Equivalent states
  are explored once. Keep both callbacks deterministic and free of external
  effects. Labels must identify the exact proposals and be safe to show.
* The evaluator checks each single-candidate snapshot. Only `ALLOW` enters
  a path. Return `None` from `project` when an action's result is unknown,
  for example a stock lookup. Never assume a person will approve.
* `max_steps` includes the final action and defaults to 4. `max_states`
  includes the starting state and defaults to 128. `truncated` reports
  states skipped at the state cap. `states`, `checks` and `unknown` count
  visited states, authorizations and unknown projections.
* Actions without a known route within the bounds come last with
  `steps=None` and an empty path. If no route was found, `recommended`
  is `None`. A forecast cannot prove a task impossible or a provider
  outcome successful. Reauthorize before dispatch and rerank after
  observing each real result.

See the [working example](benchmarks/steergen/rank_recovery.py) for a
complete host adapter and its [evaluation](benchmarks/steergen/experiment3/ranked/README.md).

## Standard workflows

Most agents take the same steps, so a policy can name a workflow and say only what
goes in it:

```text
strategy Steps for BuyThings {
    use LookAskAct version 1 {
        choose with Chooser
        limit { replans: 2 }
    }
}
```

It looks up every fact and may take every action the goal allows. To use fewer, list them,
as in `look Carts, Wallet` or `act PlaceOrder`. If the workflow needs nothing else, leave out
the braces.

| Workflow | Its steps | It takes |
| --- | --- | --- |
| `LookAskAct version 1` | Look facts up, choose, review, ask if an approval is due, look again, act and prove. It traces a lost reply before it does anything else | `look`, `act` and `choose with`, which names an agent. Without `choose`, the host chooses |
| `SearchReviewSubmit version 1` | Search, review, always ask, submit and prove. It doesn't look facts up again before it submits | `submit`, for some of the actions |

`LookAskAct` reads with `Look` and `Lookup`, and `SearchReviewSubmit` with `Search` and
`Lookup`. Export those under `readActions`. The compiler appends any missing
read permissions to the goal and preserves explicit `allow` blocks. The fact `Carts`
is kept in the state field `carts`.

`limit` overrides workflow bounds. The defaults for `LookAskAct` are

| Limit | Default |
| --- | --- |
| `steps` | 64, or the goal's budget if that is less |
| `elapsedSeconds` | The goal's budget, which has to set it |
| `verificationReads` | 5 |
| `approvals`, `replans` | 4 |
| `clarifications` | 1 |

`SearchReviewSubmit` has `reviewToSearch`, usually 1, and `verificationReads`, usually 3.

The compiler writes out the graph, its state, and the harness and records of each step.
Nothing about them belongs in `exports.json`. The graph then gets every check below, and
`yodel verify` follows its paths. `yodel check --full` prints it under `graphs`. A host
runs it with `Flow` like any other graph.

A published version never changes. A better workflow gets a new number, so upgrading
YODEL doesn't move your runs or approvals to other steps. `yodel diff` shows a change to
each clause.

A module can use one standard workflow. If none fits, export a graph of your own.

### Move from a graph of your own

Remove the graph, its harnesses, its state and its result records from `exports.json`,
then run `yodel lock`. An agent stays under `harnesses`, by its own name, with `agent`,
`input` and `spec`. `Package.staff` writes that. The package and program digests change,
so earlier approvals no longer count and `Flow` refuses saved runs with
`MIGRATION_REQUIRED`. Let open runs finish first.

## Workflow graphs

A `strategy` can also name a graph from `exports.json`, as in
`strategy Steps for BuyThings { graph Errands }`. Each node is a step, and each result
of a step has an edge to the next one. Names are yours to choose. The checks use
only what a node declares:

```json
{
  "ExtractInvoice": {
    "role": "compute",
    "requires": ["packet"],
    "edges": {"extracted": "Match", "ambiguous": "Clarify"},
    "results": {"extracted": {"provides": ["extraction"]}}
  }
}
```

The other fields (`harness`, `agent`, `tools`, `input`, `output`) are left out here.

| Role | What it does | Its results can mean |
| --- | --- | --- |
| `compute` | Reads, extracts or matches | `existing`, `restart` |
| `review` | Checks a proposal | `cleared`, `due`, `restart` |
| `approval` | Asks a person | `granted`, `restart` |
| `refresh` | Looks the facts up again just before a write | `existing`, `restart` |
| `effect` | Writes. Every result has to say what it means | `sent`, `unknown`, `closed` |
| `verification` | Looks for proof | `proven`, `closed` |
| `reconciliation` | Works out what happened to a request | `closed` |
| `clarification` | Asks the user | `restart` |
| `wait` | Pauses until an event | `wake`, `probe`, `restart` |

`due` means reviewed but still needs an approval, and `cleared` means it doesn't.
`closed` means no request is outstanding. `existing` means an earlier request
already had this effect. `probe` is a wake that brings a newer observation. A
result with no `means` only moves to the next step.

The compiler follows every path and refuses a graph in which one

* writes without a review, without an approval that is due, or after what was
  reviewed has changed
* writes without a `refresh` step directly before it, if the graph has one
* starts with a write
* writes again when a request may have been sent
* ends at `stop` while a request is outstanding
* reaches a node before something has set what it `requires`

A run ends at `stop`, `report` or `reconcile`, so no node can have those names. A
request is outstanding from a `sent` or `unknown` result until a `proven` or
`closed` one. Until then, a run can only end at `reconcile`, which hands the
request over to be settled later. A `wait` can't end such a run either. It has to
wake first.

A role has to be true. A node is an `effect` exactly when one of its tools writes,
and an agent can't approve, write or verify.

`requires` and `provides` name `Optional` fields of the workflow state. A result
that `provides` a field has to set it every time. `invalidates` clears fields, and
a `restart` clears them all. Clearing a field that a `review` node requires voids
the review, and so does setting it, except in a `refresh`. Before it commits a result, the host calls the same
check, so a step that sets too little is refused then too. So is one that sets a
reviewed field without listing it in `provides`.

<a id="redo-only-what-a-change-affects"></a>

### Dependency-based workflow recovery

A graph can say which fields hold looked-up facts:

```json
{
  "facts": { "packet": "Packet", "index": "LedgerState" }
}
```

Everything else is worked out from those through `requires` and `provides`, so the
compiler makes sure it can be traced. A step with a tool provides facts only, a step
without one provides none, and nothing is worked out from itself. A `refresh` result
that leads to a write has to provide at least one fact.

`yodel.journal.Journal` keeps each result with the digests of what its step read.

| Call | Use it to |
| --- | --- |
| `inputs(node)` | Get what the step may read. Give it nothing else, or a change could go unnoticed |
| `record(node, tag, patch)` | Keep a committed result. Leave out when a fact was seen, so that only its content counts |
| `changed(seen)` | List the facts that came back different |
| `plan(seen)` | See which results to redo, in order, and whether consent stands |
| `reuse(node)` | Get the result to commit again, if everything behind it is the same |

After a change, restart the graph and commit what `reuse` returns instead of running
the step. Every step still passes the transition check. A result that comes out the
same stops the change there, so steps after it are reused too. Reviews, lookups and
writes always run.

An approval is reused when the new proposal has the same `fingerprint`, which means
the same terms. So a changed fact doesn't ask again by itself, and other terms always
do. Pass the current one to `reuse`, or no approval is reused. The evaluator still
refuses an approval that has expired, been used or been revoked.

`yodel.flow.Flow` does this for a host. `commit` checks each step, records it and
works out `changed` from what a refresh saw. `reuse` commits an earlier result again
if it still holds. A result that the step's edge `invalidates` doesn't, nor does
anything worked out from it. A run saved by another program or graph is refused with
`MIGRATION_REQUIRED`.

A `refresh` result has to carry `changed`, even if it is empty. If a fact behind the
review changed, the transition check refuses the write. Any other step that sets or
clears a fact or result behind the review undoes the review. Once a request may have
been sent, or an earlier one turns out to exist, `plan` redoes nothing. It answers
`RECONCILE` until the request is proven or closed, and `SETTLED` after that.

`yodel.journal.explain(plan)` says what happened:

```text
Packet changed from version 3 to 4.
Redo extraction: packet → extraction
Check disposition: packet → extraction → disposition
approval: It stands if the new proposal has the same terms.
Keep index
```

<a id="do-several-things-or-none"></a>

## Plans and compensation

A plan coordinates separate writes under one review. It can compensate
for a failed step, but it cannot guarantee atomic execution across providers.
List each action, how to undo it and what the plan may cost.

```text
plan WholeTrip for t: Request {
    step out: BookFlight undo CancelFlight
    step back: BookFlight undo CancelFlight
    step stay: BookStay undo CancelStay
    budget { spend: t.limit }
    approval Traveler { expires 30m }
    undo within t.undoLimit
}
```

| Clause | Meaning |
| --- | --- |
| `step name: Action undo Other` | Both are actions of this module that write and that the goal allows. Only the last step can leave out `undo` |
| `budget` | A limit on `spend` or `liability` for all the steps together |
| `approval Role { expires ... }` | Who agrees to the plan. One yes covers each step on the terms that were shown |
| `undo within` | What undoing may cost in all before it asks again. Without it, every undo asks |

An undo costs what its manifest names under `liability`, as in
`"amounts": {"liability": "fee"}`. Its action needs an `approval` from the same role
without a `when`, which the plan's yes stands in for. `PLAN_UNASKED` refuses one that
could go ahead without asking, because the limit wouldn't hold.

The plan's yes never replaces a rule. Every step is evaluated again before it is sent,
and one whose terms have changed asks by itself. Other roles are still asked.

### Carry out a plan

```python
from yodel.plan import Plan, sets

plan = Plan(policy, "WholeTrip", saved)
picks = next(sets(offers, price, limit))     # a full set that fits, or StopIteration
shown = plan.review(snapshots, losses)       # one snapshot for each step
# After consent, supply refreshed snapshots and check the new decision.
agreement = plan.agree(refreshed_snapshots, losses, at=now)
if agreement["decision"]["verdict"] == "ALLOW":
    print(plan.next())  # Inspect the next phase and step without executing it.
```

| Call | Use it to |
| --- | --- |
| `sets(options, cost, limit)` | Choose something for every step before buying anything for one |
| `review(snapshots, losses)` | Judge the steps together. Each counts what those before it will spend. Execution orders reversible steps by increasing estimated loss, with any step lacking an undo last |
| `agree(...)` | Take a yes. The verdict is `ALLOW` only if the plan still has the terms that were shown |
| `approvals(step)` | Get what the yes says about a step, for its snapshots |
| `record(step, status)` | Say that a step is `STARTED`, then `DONE`, `FAILED` or `UNKNOWN`. An undo is `UNDOING`, then `UNDONE`, `KEPT` or `UNSURE` |
| `undo(step, snapshot)` | See whether the yes covers an undo at this cost |
| `stop()` | Start nothing new and undo what was done |

Calling `next()` does not advance the plan. Record and persist each
transition before asking again. For example, record `STARTED` before
a write and `UNKNOWN` if its reply is lost. A subsequent `settle` means
look up that operation and record its outcome. If `agree` returns a
different verdict, resolve it and present the updated review.

Run each step and each undo as its own workflow. If one fails, `next` goes back through
what was done. While an outcome is unknown it answers `settle` and nothing else, because
undoing the rest could be a mistake. `plan.result` stays `OPEN` before consent and while work remains. It ends as
`DONE`, `UNDONE` or `PARTLY` if something couldn't be taken back.

An undo is a new request that can be refused, lost or cost money. Persist
`plan.state` after each transition so recovery can resume from the recorded step.

The PostgreSQL gateway records one answer for several reviewed operations with
`approve_plan`. It approves all of them or none. Other clients of `yodel-core` call the
`plan` and `planUndo` operations.

## Test what a policy decides

Put `scenarios.test` beside the module. Each test starts from a situation, changes
some of it and says what should happen. `yodel test` runs these after `cases.json`,
which still works by itself.

```text
test "Above the threshold" for BuyItem {
    given fixture("base") with { candidates[0].total = $100.01 }
    expect NEEDS_APPROVAL
    expect approval Buyer
}

test "The buyer can approve it" for BuyItem {
    given fixture("base") with { candidates[0].total = $100.01 }
    approve Buyer
    expect ALLOW
}
```

`fixture("base")` is `base` in `cases.json`. Any other name, such as
`fixture("returning")`, is `fixtures/returning.json`, which holds one such situation.

`with` sets fields that are already there. Write each value as the policy would: `$100`,
`3`, `15m`, `true`, `"text"` or `instant "2027-01-04T18:00:00.000Z"`. A value of another
type is a mistake, not a conversion. Unless the fixture has its own `facts`, they agree
with the changed proposals, so change a fact to say that the world differs.

`approve` records a yes to exactly what was decided, then decides again. The first
`expect` is the verdict. These can follow it:

| Expectation | Holds when |
| --- | --- |
| `expect rule PlaceOrder.require.1 failed` | That rule is among the reasons |
| `expect approval Buyer` | That role still has to say yes |
| `expect fact Current is STALE` | The fact has that [status](#facts) |
| `expect refresh Current` | Looking it up again is still a way forward |

A failure gives the line, the title and what happened instead. `yodel test --scenario
"Above the threshold"` runs the one with exactly that title. Changing a scenario leaves the
policy's digest as it was.

### Reviewing a policy change

1. Check the exported types, issuers, permitted fields and costs before
   adding rules. Keep credentials and external calls in the host.
2. Expand shorthand before adding exceptions. Use stable names for rules
   referenced in tests or recovery logic.
3. Test just below, at and above each threshold. Include missing, stale,
   conflicting and wrong-issuer observations independently of the proposal.
4. Check that approval cannot bypass a requirement. Simulate concurrent
   dispatch, lost replies and restarts in host integration tests.
5. Run the following from the project directory with the installed CLI.
   For a strategy, also [verify the graph](#verify-a-graph).

```sh
yodel fmt --check
yodel check --strict
yodel test
```

## Verify a graph

`yodel verify` explores reachable graph states up to a bound. Check each
property's verdict before relying on it. A partial search can return
`BOUNDED` even when no counterexample was found. The command also works
on graphs the compiler refuses.

```sh
yodel verify accounting.ap
```

| Verdict | Meaning |
| --- | --- |
| `COUNTEREXAMPLE` | This path breaks the property. The command exits with an error |
| `BOUNDED` | Nothing was found before the limit it names. Raise it with `--states` |
| `RUNTIME_CHECK` | The graph alone allows it. The guard it names has to stop it |
| `EXTERNAL` | It depends on the provider |
| `NOT_CHECKED` | Nothing is known, because the policy can't express it yet |
| `PROVEN` | It holds on every path |

Privacy and delegation are runtime checks. The graph cannot prove what a
custom adapter sends or who authenticated the actor. A host must verify
the controls for its deployed version. See [activation](SDK.md#activation).

A proof assumes that each result means what the graph says, and that the host commits
each one through the transition check.

Compiling lowers a graph's `steps` bound to the policy's `steps` budget if that is
less. Give the transition check the compiled graph, not the one in `exports.json`, so
that it enforces both. It refuses a write that leaves too few steps to settle it, and
the compiler refuses a graph in which that is true of every write.

A `fresh` requirement counts only if the action can't pass without it. `fresh(x, 4h) or
p.urgent` doesn't.

A `RUNTIME_CHECK` is not a bug. For example, nothing in a graph says when a review may
answer `ready`, so the report shows the smallest problem that could cause:

```text
approval: CreateDraftBill has Accountant's approval when p.amount > 10000
  Guard: The evaluator answers NEEDS_APPROVAL
  Rule: accounting.ap.CreateDraftBill.approval.1
  CE-12660e8759: load.ok → extract.extracted → match.vacantMatch → review.ready → refresh.draft
  With p.amount = 10000.01
```

Each path is the shortest one. If the last step can go somewhere that passes every
check, the report names it. Compiler errors about a graph show the same path, and
`CompileError.diagnostics` has it under `counterexample`.

`yodel verify --save` keeps each counterexample in `counterexamples/`. Then
`yodel test --counterexample` follows the saved paths again. It fails while one is
still unsafe, and passes once it is refused or leads elsewhere. If a step was renamed
or removed, the test fails as obsolete, because it no longer checks anything. In a
project with `cases.json` or `scenarios.test`, `yodel test` runs them all.

## Errors and warnings

The compiler reports each mistake with its place and, where it can, a fix.

```text
module.yodel:16:19: FIELD itm of Offer in orders.BuyItem.allow.1.require.2
    require p.itm == t.item
              ^
  Offer has no field itm. Did you mean item?
```

In Python, `CompileError.diagnostics` has the same details as data, with `line`,
`column` and `hint`.

Warnings mark rules that compile but may not say what you meant. They appear
under `checks`, and `yodel check --strict` fails on them. The SDK also applies
this gate on activation and to reference projects when building its wheel.

A sealed package can keep explanations in [review.json](packages/accounting.ap/review.json)
to preserve the exact policy source for cross-version replay. The SDK requires
the same `sourceDigest` as the sealed outcome. The file accepts only
`unchecked` field reasons and `unasked` reasons for writes without approvals.
The compiler checks these answers for relevance. They cannot grant field
permissions or change the program. They are part of the activation bundle.

| Warning | Meaning |
| --- | --- |
| `NEVER_ALLOWED` | No proposal can meet these requirements together |
| `APPROVAL_NEVER_ASKED` | The requirements already refuse everything that needs this approval |
| `NOT_FRESH` | A write never checks the age of what it relies on |
| `UNUSED` | Nothing uses this declaration |
| `UNEXPLAINED` | Another rule has `because`, and this one that can refuse doesn't |
| `UNNAMED` | Another rule has `because`, and this one's ID depends on its place |
| `MIXED_LOGIC` | A rule mixes `and` with `or` without parentheses |
| `UNREAD` | No rule reads a field, and [no reason is given](#resolving-static-analysis-warnings) |
| `UNASKED` | A write asks nobody, and no reason is given |
| `STALE_ANSWER` | A field says why no rule reads it, but none needs to say |

[Decision tables](#decision-tables) have checks of their own.

<a id="answer-what-the-compiler-asks"></a>

### Resolving static analysis warnings

A forgotten rule leaves nothing to check, but it often leaves a trace. If no rule reads
`delivered`, the refund window may be missing. So `yodel check --strict` asks two things
that only you can answer. Add the rule, or say why there is none.

**What is each field for?** This covers the request, what a write proposes, each fact and
each receipt. A reason goes in the field's [description](#describe-fields):

```text
record Cart {
    seller unchecked "The shops choose which sellers to offer. The rules check the rating."
}
```

| Record | A field counts as read if |
| --- | --- |
| Request | Any rule, plan or budget uses it, even just to look up a fact |
| Proposal | The goal or the action checks or prefers it, or an approval depends on it. Both sides of the connector's `sums` count too, and so does an `amounts` field that a budget or a plan limits |
| Fact | A rule uses that field of the row |
| Receipt | The evidence uses it |

* Looking up a fact by a proposal's field doesn't check the field.
* Comparing a proposal with its receipt counts only if a rule such as `p == Current(p.intent)`
  always holds the proposal to a row that was looked up, and never for the key that finds the row, even if the whole
  proposal is compared. Otherwise the comparison comes too late to stop the write.
* A rule that uses a whole record reads all of it, and so does a host function that
  depends on the fact's issuer. Another issuer of the same record is still asked about.
* `id` and `operation` are never asked about in a proposal, nor `operation` in a receipt.
  The key that finds a fact isn't either, nor any field of a fact that is itself a proposal.

**Does a person have to agree?** A write needs an `approval`, or a reason in its place:

```text
approval none because "Adding to your own calendar is easy to undo."
```

Both reasons stay outside the program digest, so they don't void approvals. `yodel diff`
shows them for review. An answer says that somebody thought about it, not that they were
right. The compiler can't tell that a $5,000 limit should have been $500.

<a id="write-it-from-python"></a>

## Python builder

[`yodel.builder`](python/yodel/builder.py) renders policy declarations. `Action` needs only what the manifest
can't supply. `approval` takes one `Approval` or several. There are also
`Constant`, `Param`, `Function`, `Decision`, `Contract`, `Record`, `Field`, `Plan`, `Step` and
`Workflow`, which writes a strategy that uses a standard workflow.
`rule(test, name, because)` writes a named rule. `Approval` covers the whole candidate
unless you pass `contract`. `Goal`, `Allow`, `Action`, `Evidence`, `Function`
and `Decision` accept `let`. `Field(unchecked=...)`
and `Action(unasked=...)` hold the [reasons](#resolving-static-analysis-warnings).

```python
from yodel.builder import Approval, Function

Function("cheap", ("p: DeliveredPrice",), "p.total <= $300 and p.newItem")
Approval("Principal", "30m", when="p.total > $250", contract="CheckoutTerms")
```

## Grammar reference

This compact EBNF describes the ordinary policy declarations. Quoted
tokens are literal, brackets mark optional parts, braces mark repetition
and a vertical bar separates alternatives. See [expressions](#operations)
for precedence, [values](#values) for literals and the
[parser](src/syntax.rs) for the full grammar. The standalone
[purchase template](#start-with-a-single-item) expands before parsing.

```ebnf
module      = [ "language" "2.1" ] "import" ref { "include" string } { declaration } ;
declaration = goal | action | fact | claim | evidence | contract | function
            | constant | parameter | record | decision | strategy | plan ;
ref         = name { "." name } ;
binder      = name ":" type ;
names       = ref { "," ref } ;
binders     = binder { "," binder } ;
label       = name ":" ;
reason      = "because" string ;
guard       = "when" expr ;
local       = "let" name "=" expr ;
requirement = "require" [ label ] expr [ guard ] [ reason ] ;
preference  = "prefer" [ label ] expr [ reason ] ;
budget      = "budget" "{" meter ":" limit { meter ":" limit } "}" ;
allow       = "allow" names [ "as" name "{" filter { filter } "}" ] ;
filter      = local | requirement | preference | budget ;
goal        = "goal" name "for" binder "{" "subject" ref
              { local | requirement | budget | allow
              | "confirm" [ label ] expr [ guard ] [ reason ] } "}" ;
action      = "action" names "for" binder "{"
              { local | requirement | approval | "acquire" expr
              | "confirm" [ label ] ref [ reason ] } "}" ;
approval    = "approval" ( "none" reason | [ label ] ref [ guard ] [ reason ]
              "{" { mention } [ "bind" ref ] [ "quorum" positive "distinct" "people" ]
              [ "exclude" identity { "," identity } ] "expires" duration "}" ) ;
identity    = "principal" | "actor" ;
restriction = "restrict" name "for" name "as" binder "{"
              restricted { restricted } "}" ;
restricted  = "require" label expr [ reason ] ;
mention     = "mention" label string guard ;
fact        = "fact" name "for" binder "returns" type "from" ref
              [ "fresh" duration [ reason ] ] ;
claim       = "claim" name "(" binders ")" "{" "suppress" duration "}" ;
evidence    = "evidence" name "for" binder "observes" binder
              "{" "issuer" ref { local | requirement } "}" ;
contract    = "contract" name "version" positive "for" binder "{" ref { ref } "}" ;
constant    = "const" name "=" expr ;
parameter   = "param" name "=" scalar [ "within" "[" scalar ".." scalar "]" ] ;
function    = "function" name "(" binders ")" [ "returns" type ]
              "{" { local } expr "}" ;
record      = "record" name "{" field { field } "}" ;
decision    = "decision" name "for" binder [ "returns" ref ] [ "unique" ]
              "{" { local } row { local | row } [ "otherwise" "=>" name ] "}" ;
row         = "when" expr "=>" name ;
strategy    = "strategy" name "for" ref "{" ( "graph" ref | workflow ) "}" ;
workflow    = "use" name "version" positive [ "{" clause { clause } "}" ] ;
plan        = "plan" name "for" binder "{" { step | budget
            | "approval" ref "{" "expires" duration "}" | "undo" "within" limit } "}" ;
step        = "step" name ":" ref [ "undo" ref ] ;
```

Here `name` is an identifier, `positive` a positive integer, `string` quoted
text and `scalar` a [parameter literal](#compile-time-parameters).
Use the declared [types](#values), [expressions](#operations),
[budget meters and limits](#budgets), [field attributes](#describe-fields)
and [workflow clauses](#standard-workflows). A duration can be a literal
or a supported duration name. The compiler imposes additional constraints,
including exactly one goal, a proof for each individual action, no
`confirm` in shared actions and at least one requirement per evidence block.

The parser reserves the following identifiers and the `_item` prefix.

```text
language import goal for subject allow as require prefer approval when
strategy graph fact returns from evidence observes issuer budget confirm
action acquire bind expires claim suppress List Optional EntityRef true false
date instant none or and not in history context function const param let match
decision otherwise
```

## Versions

Start a file with `language 2.1` to say what it was written for. The compiler refuses any
other version. A file without the line is read as 2.1.

The evaluator refuses a compiled program from another version, and any clause it
doesn't know. Compile again after an upgrade. A new digest voids approvals unless
they [bind a contract](#choose-what-an-approval-covers).

`exports.json` has its own version, such as `1.0` or `2.3.1`. Only `module`,
`version` and `records` are required. After you change the file, run `yodel lock`.

## Move from language 2.0

`yodel fmt` only wraps lines and checks that the parsed policy is unchanged.
`yodel fmt --check` checks layout without writing. Run `yodel migrate` to
preview the changes to a legacy policy, its exports and lock. Run
`yodel migrate --apply` to write them. If a choice needs human review, the
command stops with `MIGRATE`. Keep the previous revision and replay cases
against both versions before moving traffic. Pin `language 2.1` in release files.

| Before | Now |
| --- | --- |
| `policy Limits { invariant X budget { ... } }` and `apply Limits` | `require X` and `budget { ... }` in the goal |
| `prohibit Name` | Leave it out, because a goal refuses what it doesn't allow. List it under `excluded` in `exports.json` to keep it that way |
| `track`, `authority` | Nothing read them. Set `unentitled` in the snapshot for somebody who may not act |
| `effect`, `execution`, `requires`, `connector`, `binding` | The manifest says it |
| `action A for p: Offer observes e: Order { ... confirm Placed(p, e) }` | `action A for p: Offer { ... confirm Placed }` |
| `confirm X` in `evidence` | `require X` |
| `bind all`, `uses 1` | Leave them out |
| `bind material { ... }`, `bind contract Name` | `bind Name`, with a `contract` |
| `requirement`, `satisfy`, `need`, `either` | [`fresh(...) or fresh(...)`](#accept-a-fact-from-more-than-one-source) |
| `present(x)`, `known(x)`, `value(x)` | [`x is known`, `x else ...`](#values-that-may-be-missing) |
| `verified(x)`, `complete(x)` | Authenticate observations in the host. Untrusted fact reads block and untrusted receipts cannot prove success |
| `waits` and `exclusive` in a `decision` | A row of its own |
| `source`, `trust` and `freshness` of a field | The fact says who vouches for it and how old it may be |
| `param Limit: USD = $100` | `param Limit = $100` |

These also change what a policy decides:

* A [faulty source](#facts) gives `BLOCKED`. Before, a wrong issuer gave `NEEDS_EVIDENCE`.
* An action's rules are judged for every proposal, not only the favourite. A proposal that
  fails one is passed over.
* If no proposal passes, `selected` is null.

Three things to do by hand:

* The IDs of moved rules change, as in `BuyItem.require.1` for `Limits.invariant.1`. Update
  `cases.json` and anything else that names one.
* Every digest changes, so finish open runs first and collect approvals again.
* Replace old `.test` files that inject faults with Python tests.

Compare the two versions of a policy with your `cases.json` before you deploy.
