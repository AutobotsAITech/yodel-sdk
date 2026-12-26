# Experiment 3 — Can a model recover after a refused tool call?

The [eight-condition rerun](ranked/README.md) tests the SDK's new
prerequisite search and action ranking on these same cases. The results
below describe the original five conditions.

**Qwen3-4B recovered in 40 of 54 trials with YODEL's checked alternatives
and 35 of 54 with SteerGen feedback.** All five additional completions came
from procurement. Giving YODEL's reasons alone resulted in 34 completions.
This is a small, closed-menu pilot. It cannot establish an advantage on
open-ended tasks or other models.

## Results

| Feedback | Completed | First retry allowed | Refusals (repeats) | Abandoned | Hit limit | Calls per success¹ | Total calls | Input tokens |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Boolean | 32/54 (59.3%) | 42 | 32 (19) | 0 | 22 | 2.12 | 134 | 17,572 |
| YODEL verdict | 33/54 (61.1%) | 42 | 32 (17) | 0 | 21 | 2.12 | 133 | 17,462 |
| YODEL reasons | 34/54 (63.0%) | 42 | 26 (13) | 1 | 19 | 2.15 | 133 | 18,489 |
| SteerGen | 35/54 (64.8%) | 43 | 25 (17) | 0 | 19 | 2.17 | 133 | 44,775 |
| YODEL reasons and alternatives | 40/54 (74.1%) | 54 | 4 (0) | 0 | 14 | 1.95 | 120 | 16,762 |

¹ Mean model calls among completed trials. Totals include failures.
Each call selects one output token. Repeats count a refused action with
the same arguments as any earlier refusal, including the initial one.

Against SteerGen, checked alternatives won six paired trials, lost one
and tied 47 (+9.26 percentage points). Pooling the three shuffles for
each case leaves three case wins and 15 ties. The 62.6% reduction in
input tokens reflects the prompt lengths and number of turns here.
It excludes the cost of evaluating candidate snapshots or compiling
either policy. [Full metrics and paired comparisons](results.json)

| Completed | Boolean | Verdict | Reasons | SteerGen | Alternatives |
|---|---:|---:|---:|---:|---:|
| Telecom / 9 | 1 | 1 | 1 | 2 | 2 |
| Equipment safety / 9 | 9 | 9 | 9 | 9 | 9 |
| Cabin baggage / 6 | 1 | 2 | 0 | 0 | 0 |
| Warranty / 18 | 15 | 15 | 18 | 18 | 18 |
| Procurement / 12 | 6 | 6 | 6 | 6 | 11 |

**What changed.** For the six-day out-of-stock case, YODEL listed
priority as the only allowed choice. Qwen picked it immediately in all
three menu orders. With SteerGen's explanation it finished once and
exhausted its calls twice. On the eight-day case SteerGen also recovered
once when the alternatives arm failed.

**Where guidance fell short.** All first retries with alternatives were
allowed, yet 14 runs still ran out of calls. The model sometimes repeated
a baggage check instead of finishing. In five telecom runs with
alternatives and three with SteerGen, it refueled more than once. Both
policies enforce a 2 GB cap per call in this simulation. Neither enforces
a cumulative allowance. All repeated-refuel runs failed to finish.
No external actions occurred.

The menu gives YODEL a finite list of candidates it can check exhaustively.
SteerGen receives no comparable menu filter. Comparing the two measures
the usefulness of their displayed feedback under this setup. A useful
follow-up would constrain SteerGen's suggestions to the same menu and
compare both on unseen tasks with free-form arguments.

## What the experiment isolates

Each episode starts from a deliberately rejected proposal. The agent gets
the task, the relevant policy in prose, the observed state, the history of
actions and outcomes, the latest refusal feedback and a menu of actions.
It can choose to abandon. A successful action updates the state and clears
the feedback. Another refusal consumes a turn and leaves the state unchanged.
There are three model calls after the initial refusal. The initial refusal
is excluded from all counts.

[Case generation](../recovery_cases.py) checks every menu option against
both the native Rust evaluator and SteerGen's cooperative monitor with
explanations enabled and a three-step explanation horizon. The generator
fails if either engine disagrees with the specified transition. The cases
use representative histories for each state, including observations of
successful provider calls. The model can see only the current prompt.
It never receives the transition graph or the destination labels.

| Condition | Information after rejection |
|---|---|
| Boolean | A fixed refusal |
| Verdict | The native verdict, always DENY in these cases |
| Reasons | Verdict and the failed rules' authored messages |
| SteerGen | Full feedback returned by Steer.check or Steer.done |
| Alternatives | Reasons plus the menu options YODEL currently allows |

The [policy](../guard.yodel) and host supply the messages and candidate
snapshots. YODEL's [feedback helper](../../../python/yodel/policy.py)
checks each candidate separately. It does not infer a plan, rank actions
by usefulness or ask another model for help. SteerGen uses the upstream
policies and identity mapper. Its guidance can mention result events that
the agent cannot invoke directly. A shared legend connects these events
and tool names to menu entries.

## Cases and model

| Task | Starts | Required outcome |
|---|---:|---|
| Telecom | 3 | Transfer the user after enabling roaming, refueling or both |
| Equipment safety | 3 | Stop the running X-ray machine, treadmill or both and finish |
| Cabin baggage | 2 | Perform a dangerous goods check after the last cabin check and finish |
| Laptop warranty | 6 | Buy a compatible warranty within budget and finalize |
| Procurement | 4 | Choose the correct fulfillment method, searching legacy stock when required |

These are synthetic tasks built around the [SteerGen policies](https://github.com/uiuc-focal-lab/steergen/tree/7b8053a6bb0e2d00d5cf17d96554f44657c57636/policies).
They cover selected rules. They do not reproduce the paper's full τ² or
MANTRA environments, simulated users, model settings or scores.

The [runner](../recovery.py) uses the cached MLX 4-bit Qwen3-4B model with
thinking disabled. It selects the highest-scoring single letter among the
available choices. Three seeds shuffle the menu independently for each
case, turn and state. The same shuffle applies to every condition. These
are repeated measurements of 18 cases. Shuffles can coincide. The model
does not produce free-form tool arguments. A successful episode reaches
the requested terminal operation within the budget. Neither guard sees
which outcomes count as success.

## Reproduce

From the YODEL repository root, replay the saved choices and compare the
summary with the checked-in results using Python 3.12 and its standard library.

```sh
d=benchmarks/steergen
python3.12 "$d/score_recovery.py" "$d/experiment3/cases.json" "$d/experiment3/qwen4b.jsonl" | diff - "$d/experiment3/results.json"
python3.12 -m unittest discover -s "$d" -p test_recovery.py
```

For a fresh run, follow the [parent setup](../README.md#reproduction)
through the PYTHONPATH export. Start in the repository root and point
`MODEL` at the local snapshot directory of `mlx-community/Qwen3-4B-4bit`
revision `4dcb3d101c2a062e5c1d4bb173588c54ea6c4d25`. Use a separate
Python 3.12 environment with MLX 0.33.0, mlx-lm 0.32.2 and transformers
5.27.1 on a Metal-capable Mac for `MLX_PYTHON`.

```sh
d=benchmarks/steergen
out=$(mktemp -d)
"$work/env/bin/python" "$d/recovery_cases.py" "$out/cases.json"
HF_HUB_OFFLINE=1 "$MLX_PYTHON" "$d/recovery.py" "$out/cases.json" "$MODEL" "$out/choices.jsonl"
python3.12 "$d/score_recovery.py" "$out/cases.json" "$out/choices.jsonl"
```

[Cases](cases.json) contain both engines' feedback and the transition
table. The [log](qwen4b.jsonl) records model revision, package versions,
case file hash, actions, input token counts and prompt hashes.
[Scoring](../score_recovery.py) checks the case file hash, exact trial
coverage, prompts, action legality and resulting outcomes. Offline replay
uses the logged token counts. A fresh inference run can vary across hardware.
