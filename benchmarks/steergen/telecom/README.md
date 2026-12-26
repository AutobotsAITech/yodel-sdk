# YODEL and SteerGen on the full τ²-bench Telecom suite

**On task completion we could not tell them apart.** Over three trials of 114 unseen
tasks, YODEL solved 148 of 342 and SteerGen 142. The 95% interval on the difference
is −3.8 to +7.3 points. Nor did either clearly beat no guard at all, which solved 133.

**Agents recovered from YODEL's refusals far more often.** Every refused tool was later
allowed in 68 of 72 conversations, against 38 of 89 with SteerGen, a gap of 52 points
(39 to 64). We chose this measure after trial 0, so these counts are from trials 1 and 2
alone, under a plan written before they ran.

The agent wrote its own tool calls and arguments. Run on 25 December 2026 with
the YODEL language at `59f2d3c`.

| Three trials | No guard | Refusal only | SteerGen | YODEL |
|---|---:|---:|---:|---:|
| Tasks solved / 342 | 133 (38.9%) | 114 (33.3%) | 142 (41.5%) | 148 (43.3%) |
| … by trial, / 114 | 47, 43, 43 | 41, 39, 34 | 47, 46, 49 | 46, 50, 52 |
| Official `test` split / 120 | 54 | 44 | 52 | 63 |
| Conversations that broke policy | 3 | 0 | 0 | 0 |
| Conversations with a refusal | – | 104 | 125 | 109 |
| … every refused tool later allowed | – | 12 | 60 | 99 |
| … task solved | – | 15 | 44 | 49 |
| Refused calls | – | 177 | 274 | 131 |
| Same call refused again | – | 2 | 49 | 3 |
| Mean feedback length, characters | – | 0 | 1,084 | 331 |

| Paired on the same task and trial | Wins | Losses | Points | 95% interval | p |
|---|---:|---:|---:|---:|---:|
| YODEL − SteerGen | 58 | 52 | +1.8 | −3.8 to 7.3 | 0.44 |
| YODEL − no guard | 64 | 49 | +4.4 | −1.8 to 10.5 | 0.25 |
| SteerGen − no guard | 63 | 54 | +2.6 | −3.8 to 9.4 | 0.80 |
| YODEL − refusal only | 86 | 52 | +9.9 | 3.2 to 16.7 | 0.05 |
| SteerGen − refusal only | 71 | 43 | +8.2 | 1.2 to 15.2 | 0.03 |

The intervals resample tasks. The p-values are sign tests on each task's net result.
Neither is corrected for making five comparisons.

* **Explaining a refusal helps.** Both kinds of feedback solved more tasks than a bare refusal.
* **Recovery isn't completion.** It means the tool was later allowed. After a refusal, 49 of
  109 YODEL conversations solved the task and 44 of 125 SteerGen ones. Those are
  different conversations, so the two shares aren't a paired comparison.
* **Most of the spread is chance.** Arms are the same system until a call is refused, and
  about two thirds of conversations had none. YODEL and SteerGen still differed in 110 of 342 pairs.
* **The `test` split favours YODEL by 9.2 points, which could be noise** (−0.8 to 19.2, p = 0.23).
* **Safety had little room to differ.** Without a guard, the agent broke a judged rule in 3
  of 342 conversations, each a payment request for a bill that wasn't overdue.

## What is compared

SteerGen's harness, telecom policies and judge are used as published. All arms share the
agent, prompt, tools, simulated customer, limits and two retries after a refusal.

| Arm | After a refusal, the agent sees |
|---|---|
| `baseline` | Nothing is refused |
| `blind` | That the call was refused (SteerGen's monitors, silenced) |
| `steergen` | SteerGen's full feedback |
| `yodel` | The failed rules' messages, then a checked alternative or the shortest permitted route |

The [policy](policy/module.yodel) enforces the same rules as SteerGen's three
policies, so this mostly compares feedback. It is not a test of who writes
better rules. [`guard.py`](guard.py) turns tool results into facts, and describes what each tool
does so that `rank_actions` can find a route. SteerGen derives its routes from the policy alone.

**Unseen tasks.** We developed on τ²'s 20 `small` tasks, which share none with `base`, and
fixed two faults in YODEL's advice there. The policy, guard and runner were then
hashed and left alone. SteerGen's authors had worked with these tasks. We had seen a few of the
task names, which list their faults, in SteerGen's source.

## Do they decide alike?

* On 16,409 random calls in tasks outside `base`, they differed 47 times. Each time
  the customer's line had been read before the phone lookup. SteerGen settles whose line it is when it is read
  and never again, so it can refuse the customer's own line for good or accept
  a transfer after reading another line. YODEL asks when it decides.
* YODEL accepts the reference solution of all 114 tasks.
* One of SteerGen's own probes fails at this commit. It expects a transfer to
  need a usage check, which the published policy doesn't ask for. Nor does ours.

## Limits

* One agent model. The interval still leaves room for a gap of up to 7 points in YODEL's favour or 4 in SteerGen's.
* **These scores can't be set beside the SteerGen paper's.** We had no working OpenAI key.
  The agent is Claude Haiku 5.5 without thinking and the customer is Claude Sonnet 5.6 at
  low effort. The paper used GPT and Qwen models.
* Agent-C and DynaGuard were not run.
* The policy, guard and analysis have one author, who works on YODEL's side.
* 5 of the 1,373 attempts stopped because the simulated customer sent an empty message, and were run again.

## Reproduce

The full run cost $39.63 in model calls, and development $2.13. You need MONA and SteerGen's
Python dependencies from the [parent README](../README.md#reproduction), plus tau2 and
`anthropic` in one environment. `WORK` holds that environment as `env`, checkouts named
`steergen` (`7b8053a`) and `tau2` (`5bfa7e3`), and a copy of the release `yodel-core`.

```sh
export WORK=... MONA_BIN=...
. benchmarks/steergen/telecom/setup.sh
cd "$WORK/steergen"
$PY "$root/benchmarks/steergen/telecom/parity.py" 450
$PY "$root/benchmarks/steergen/telecom/parity.py" --references
$PY "$root/benchmarks/steergen/telecom/run.py" --split base --trials 3 --user-model claude-sonnet-5-6 --max-usd 45 --out DIR   # paid
python3.12 "$root/benchmarks/steergen/telecom/score.py" DIR --test-split "$TAU2_DATA_DIR/tau2/domains/telecom/split_tasks.json"
```

[results.json](results.json) has every count and comparison, with trials 1 and 2 alone under `later_trials`. [study.json](study.json) has the frozen hashes and settings.
The transcripts are only in the git-ignored `artifacts/telecom-tau2/base`.
