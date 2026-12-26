# Take a price from either of two catalogs

This is the [first policy](../purchase/README.md) with two parameters and a second source.
The owner can move two limits without editing a rule, and a second catalog can confirm a
price when the first one can't.

```sh
yodel check examples/purchase-sources
yodel test examples/purchase-sources
yodel test examples/purchase-sources --scenario "Above the threshold"
```

| File | What it holds |
| --- | --- |
| `module.yodel` | The rules, with two parameters and an `or` over two sources |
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
| `param QuoteLifetime = 15m` | `param QuoteLifetime = none` | `PARAM_LITERAL` |
| `Backup(p.intent)` | `Backup(p.item)` | `TYPE` |
| `, 5m)` | `, Soon)` | `NAME_UNKNOWN` |

## Compare it with the first example

```sh
yodel diff examples/purchase examples/purchase-sources
```

It lists the two parameters, the second source and the rule that accepts either one. The
digest changes with any of them, so collect approvals again.
