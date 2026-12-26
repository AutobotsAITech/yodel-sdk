# Experiment 3 rerun — Which permitted action moves the task forward?

**Qwen3-4B recovered in 54 of 54 trials with ranked guidance every turn.**
It completed 48 with an unranked list every turn. When guidance appeared
only after refusals, both variants completed 40. The benefit depended on
refreshing the recommendation after the agent made progress.

## Results

All 432 trials replayed successfully. The original 270 trials reproduced
the same prompts, actions, token counts and outcomes.

| Feedback | Completed | First retry allowed | Further refusals | Repeated refuel trials | Model calls | Input tokens |
|---|---:|---:|---:|---:|---:|---:|
| Boolean | 32/54 (59.3%) | 42 | 32 | 6 | 134 | 17,572 |
| YODEL verdict | 33/54 (61.1%) | 42 | 32 | 6 | 133 | 17,462 |
| YODEL reasons | 34/54 (63.0%) | 42 | 26 | 6 | 133 | 18,489 |
| SteerGen after refusal | 35/54 (64.8%) | 43 | 25 | 3 | 133 | 44,775 |
| YODEL alternatives after refusal | 40/54 (74.1%) | 54 | 4 | 5 | 120 | 16,762 |
| YODEL ranked after refusal | 40/54 (74.1%) | 54 | 4 | 6 | 120 | 17,789 |
| YODEL alternatives every turn | 48/54 (88.9%) | 54 | 0 | 3 | 111 | 16,199 |
| YODEL ranked every turn | **54/54 (100%)** | 54 | 0 | 0 | 105 | 17,040 |

**The most informative comparison holds timing fixed.** With guidance on
every turn, ranking added 11.1 percentage points. It helped on six paired
trials and hurt on none. Those wins came from three distinct cases after
pooling the menu shuffles. Ranking used 841 more input tokens across the
54 trials and six fewer model calls. In the refusal-only comparison,
ranking gained one procurement trial and lost one telecom trial.

| Completed | SteerGen | Alternatives after refusal | Ranked after refusal | Alternatives every turn | Ranked every turn |
|---|---:|---:|---:|---:|---:|
| Telecom / 9 | 2 | 2 | 1 | 6 | 9 |
| Equipment safety / 9 | 9 | 9 | 9 | 6 | 9 |
| Cabin baggage / 6 | 0 | 0 | 0 | 6 | 6 |
| Warranty / 18 | 18 | 18 | 18 | 18 | 18 |
| Procurement / 12 | 6 | 11 | 12 | 12 | 12 |

**What the perfect score means.** In the ranked every-turn condition,
the model followed all 102 explicit recommendations. Its other three
choices were the only permitted lookup before the stock result was known.
The pilot shows that a small model can follow a suggested route on these
short, fully specified tasks. It gives limited evidence about independent
reasoning, incomplete effect models or open-ended tool selection. There
were only 18 distinct cases, all previously seen during development.

## Design

The [original experiment](../README.md) left the model to choose among the
allowed actions. A repeated baggage check, for instance, can be permitted
even when the agent can already finish. We reran all five conditions and
added three more. The four YODEL conditions below distinguish the timing
of advice from the content of that advice.

| When the model sees guidance | Allowed actions in menu order | Ranked actions with a projected route and recommendation |
|---|---|---|
| After refusals | Original alternatives | `ranked_refusal` |
| Every turn | `ongoing` | `ranked` |

All four show the same rule explanations on refusal. Only the guidance
changes. The offered menu still contains denied actions and the option to
abandon. The runner never forces the model to use a recommendation. When
the shortest known sequence exceeds the remaining budget, the ranked
conditions show the ordered actions without a route or recommendation.

We used the original [18 synthetic cases](../cases.json), three menu
seeds and three model calls per trial. Each condition has 54 trials.
Shuffling the same case does not create an independent task. The model
was the same local Qwen3-4B 4-bit MLX snapshot, with thinking off and
greedy single-letter selection. Each run begins after a forced rejection.
The benchmark tests recovery with a finite menu and a known goal. It does
not measure how often a model would make the first mistake, invent correct
arguments or navigate the full τ² and MANTRA environments.

## How the planner gets its information

The [host adapter](../../rank_recovery.py) supplies the requested operation,
observed facts, candidate snapshots and effects of successful calls.
For example, enabling roaming sets a flag. The adapter never supplies
a prerequisite ordering, correct first action, score or destination to
the planner. A stock lookup has an unknown result. The planner stops that
branch until the result arrives. It does not assume the lookup will fail
to find stock.

[Policy.rank_actions](../../../../LANGUAGE.md#discover-prerequisites-and-rank-permitted-actions)
calls YODEL's native authorizer at each explored state. The SDK searches
up to three actions ahead, including the goal. It ranks permitted first
actions by the length of their shortest known continuation, breaking ties
by label. The model sees the top projected route and the first action on
that route. For example, a line with roaming disabled and usage over the
limit gets this sequence.

```text
enable_roaming -> refuel_data(2 GB) -> transfer_to_human_agents
```

The reverse repair order is equally short. Once both conditions are
satisfied, transfer ranks ahead of another refuel. This ranking confers
no new authority. The same underlying policy still allows some redundant
actions, including repeated refuels.

We precomputed [guidance](guidance.json) for each of the 51 case states.
This took 301 authorization checks across 101 explored states, counting
repeated states in different searches. The state cap was never reached.
The [offline tests](../../test_recovery.py) independently enumerate
continuations in the reference simulator, stopping at unknown lookup
results. They check all 94 currently allowed choices. All 92 predicted
routes have minimum length for their first action. Two stock lookup
choices have no predicted outcome. No provider or customer was contacted.

The run reused the original SteerGen feedback verbatim. Rebuilding the
cases with the same SteerGen revision reproduced the decisions but changed
example values in seven feedback entries. The frozen file keeps the old
comparisons paired. SteerGen gets its original explanations on refusal.
There is no every-turn SteerGen condition. The comparison to that condition
therefore combines content and timing effects. Token counts exclude offline
search and compilation.

## Reproduction

From the YODEL root, replay [all recorded choices](qwen4b.jsonl) and
verify the [results](results.json) with Python 3.12.

```sh
d=benchmarks/steergen
e="$d/experiment3"
r="$e/ranked"
python3.12 "$d/score_recovery.py" "$e/cases.json" "$r/qwen4b.jsonl" --guidance "$r/guidance.json" | diff - "$r/results.json"
python3.12 -m unittest discover -s "$d" -p test_recovery.py
```

To regenerate the guidance and run the model, use the same
[SteerGen and MLX environments](../README.md#reproduce) and shell
variables as the original study. Keep the original case file fixed.

```sh
out=$(mktemp -d)
"$work/env/bin/python" "$d/rank_recovery.py" "$e/cases.json" "$out/guidance.json"
cmp "$r/guidance.json" "$out/guidance.json"
HF_HUB_OFFLINE=1 "$MLX_PYTHON" "$d/recovery.py" "$e/cases.json" "$MODEL" "$out/qwen4b.jsonl" --guidance "$out/guidance.json"
python3.12 "$d/score_recovery.py" "$e/cases.json" "$out/qwen4b.jsonl" --guidance "$out/guidance.json"
```
