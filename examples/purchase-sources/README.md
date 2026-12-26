# Take a price from either of two catalogs

This is the [first policy](../purchase/README.md) with the blocks that language 2.1
adds. The owner can move two limits without editing a rule, and a second catalog can
confirm a price when the first one can't.

```sh
yodel check examples/purchase-sources
yodel test examples/purchase-sources
yodel test examples/purchase-sources --scenario "Above the threshold"
```

| File | What it holds |
| --- | --- |
| `module.yodel` | The rules, with two parameters and one requirement |
| `scenarios.test` | What should happen, in the policy's own notation |
| `cases.json` | Only the starting situation that the scenarios change |
| `exports.json` | The same as before, with `BackupCatalog` as another issuer of offers |

## Move a limit

Add this to `yodel.toml`. Amounts and counts are strings and durations are strings of
milliseconds.

```toml
[parameters]
ApprovalThreshold = "125"
QuoteLifetime = "600000"
```

`yodel diff` between a copy with these lines and one without shows the threshold as
looser and the lifetime as tighter, with the rules that each one affects. The digest
changes too, so a yes given before the change no longer counts. "Above the threshold"
now fails, because $100.01 is under the new threshold. Give a project with its own
values its own scenarios.

## See what is still needed

| First catalog | Second catalog | Verdict | What to do |
| --- | --- | --- | --- |
| Current | Missing or old | `ALLOW` | Nothing |
| Old | Current | `ALLOW` | Nothing |
| Missing | Old | `NEEDS_EVIDENCE` | Refresh either one |
| Another price | Missing | `NEEDS_EVIDENCE` | Propose again, or refresh the second |
| Current | From an issuer the policy doesn't name | `BLOCKED` | Investigate the second |

The last row is on purpose. A source that can't be trusted stops the order even when
the other one is fine.

## Mistakes the compiler catches

Each row changes one part of `module.yodel`.

| Replace | With | Refusal |
| --- | --- | --- |
| `= $100 within` | `= $400 within` | `PARAM_RANGE` |
| `= $100 within` | `= 15m within` | `PARAM_TYPE` |
| `= $100 within` | `= QuoteLifetime within` | `PARAM_LITERAL` |
| `ApprovalThreshold: USD` | `ApprovalThreshold: Offer` | `PARAM_SCALAR` |
| `expires 30m` | `expires QuoteLifetime` | `PARAM_POSITION` |
| `fresh 5m` | `fresh Soon` | `REQUIREMENT_AGE` |
| `need Backup(p.intent)` | `need Backup(p.item)` | `REQUIREMENT_KEY` |
| `need Backup(p.intent) fresh 5m` | `satisfy CurrentQuote(p)` | `REQUIREMENT_CYCLE` |
| `need Backup(p.intent) fresh 5m` | `need Current(p.intent) fresh QuoteLifetime` | `REQUIREMENT_DUPLICATE` |
| `need Backup(p.intent) fresh 5m` | ` ` | `REQUIREMENT_EMPTY` |
| `satisfy CurrentQuote(p)` | `satisfy CurrentQuote(e)` | `REQUIREMENT_BINDER` |

## Move from 2.0

Compare the two examples to see a migration as a reviewer would.

```sh
yodel diff examples/purchase examples/purchase-sources
```

It lists the inline check as removed, the requirement and the backup source as new,
and the change of version. Changing the version alone gives the program another digest,
so collect approvals again.
