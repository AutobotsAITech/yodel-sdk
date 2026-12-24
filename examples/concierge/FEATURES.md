# What YODEL needs next

Notes from building the [travel, shopping and calendar assistant](README.md) on
language 2.0. The defects and missing syntax were reproduced with the compiler.
"Today" says what the example does instead, and proposed syntax is a sketch.

## Fix first

These are defects, not features.

1. **`sums` is read from one connector only.** `python/yodel/snapshot.py` takes the
   first connector in the package. When `BookStay` declared
   `"sums": {"total": ["base", "fees"]}`, a room whose total didn't add up came back
   `ALLOW`. When `BookFlight` declared it, the check ran on rooms too. Use the manifest
   of the action being judged. The example checks its totals in the policy instead.
2. **Dependencies don't share types.** The language guide says to share a package by
   listing it under `dependencies`. The lock covers it, but the compiler reads only the
   root package, so `home.core.Cash` is `TYPE_UNKNOWN`.
3. **`yodel describe` can't open a project.** It fails with `PATH_ESCAPE` on any folder
   outside `packages/`, including `examples/purchase`.
4. **One misleading error.** Using the goal's input inside an action reports
   `NAME_UNKNOWN enum`. It should say that an action can't see `t`.

## Build next

In the order I would do them.

### 1. A workflow runner in the SDK (built)

`run.py` was about 400 lines, and most of it knew nothing about travel or shopping. It
judged, asked, refreshed, held claims, sent, proved and recovered. This is where a mistake
costs the most, because `yodel verify` leaves these checks to the host.

[`yodel.Runner`](../../RUNNER.md) now does all of that, and the application supplies lookups,
options, sending and wording. `yodel.rehearse` checks those. Accounting still has its own
version, and there is no PostgreSQL store yet.

### 2. Names and customer wording on rules (built)

A rule was named by its position, so adding one line to the shopping policy broke 5 of its
9 cases, and a refusal had no words for a customer. Rules now take an optional name and
`because`. See [the guide](../../LANGUAGE.md#name-rules-and-explain-them). Rows of a
`decision` table are still named by position.

### 3. Shared types and limits across goals (declarations built)

Modules can now `include` a file of facts, constants and functions. See
[the guide](../../LANGUAGE.md#share-a-file). Types and budgets still can't be shared.

A module has one goal and one package, which keeps each policy small. An assistant
needs several, and they share a customer, a wallet and a monthly budget.

```text
import home.core
import trip.core

budget Household for p: Person { spend: $2500 per month }
```

**Today** `build.py` copies types into four packages, and the budget is a fact the host
works out. Two processes could each see enough money and both spend it. The limit needs
a reservation in the gateway, as claims have.

### 4. Workflows as source (standard ones built)

Generated graphs and their records were about 70% of each 17 to 22 KB `exports.json`,
and nobody could review them. A policy now names a
[standard workflow](../../LANGUAGE.md#standard-workflows) and what goes in it. The four
policies compile to the graph they had before, and their exports are 3 to 7 KB.

```text
strategy Steps for BuyThings {
    use LookAskAct version 1 { look Carts, Wallet  choose with Chooser  act PlaceOrder }
}
```

A workflow with other steps, such as accounting's, still needs a graph in JSON. Add a
way to write steps in a module once a second one doesn't fit.

### 5. Plans with several writes (built)

A run makes one write, so a trip was several runs, and a $700 trip could end as a one-way
ticket. A `plan` now covers them with one yes and says what undoes each. See
[the guide](../../LANGUAGE.md#do-several-things-or-none). Still missing:

* Steps that run at the same time, or that depend on what an earlier one returned
* A plan across several policies. The trip policy has its own cancel actions, although
  aftercare has one too, because a module has one goal
* A reservation of the whole plan's budget in the gateway before the first step

### 6. Consent that lasts

`uses` is always 1. People also want "always reorder coffee under $20" and "book it if
the fare drops below $400".

```text
approval Buyer { bind contract Reorder expires 180d uses 6 total $120 }
```

It needs a count and a total the gateway keeps, and one call to revoke it. Schedules
and price watches depend on this.

### 7. Local time and other currencies

A policy knows UTC and US dollars. "Between 9 and 5", "on my birthday" and "€180" all
have to be worked out by the host, where no rule checks them. Add
`localTime(instant, zone)` and `localDate(instant, zone)` with a pinned zone database,
and a money type that carries its currency.

## Smaller additions

| Add | Why |
| --- | --- |
| Every passing candidate from `evaluate` | It returns only the winner. To let a model or a person choose, the host asks once for each offer |
| The customer's answer as a tracked input | "Show me another" is neither a fact nor a result, so the graph has to drop the old choice by hand |
| Scenarios in `yodel test` | `cases.json` tests one decision. Price changes, late replies and restarts needed Python. Changing a quoted price also means editing the proposal and its fact |
| Derived facts for several actions | Leaving `facts` out of a case fails with `CLOSED_RECORD` if a module's actions take different records |
| `present(x) and value(x)` in the table checks | The guard is ignored, so a safe row still warns `UNRESOLVED_INPUT` and fails `--strict` |
| Sensitivity labels and delegation | `yodel verify` already reports both as `NOT_CHECKED`. A passport and a guest list need the first, a family account the second |

## What worked well

Keep these as they are.

* The policy caught a mistake in the host. An early version searched for the return
  flight in the wrong direction, and every offer was refused.
* `yodel verify` visited all 180 states of the workflow. The checks it left to the host
  became the test list.
* A yes survived when another purchase changed the household budget, and was asked for
  again when the price moved. `Flow` and `Journal` did that without code of their own.
