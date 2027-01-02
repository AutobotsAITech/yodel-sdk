# Investigating Qwen STOP decisions

Run from the SDK root with the same MLX-LM installation and Yodel core used for
the adaptive pilot. This local diagnostic runs experiment C only. Each case
gets a direct menu and a policy-filtered guided menu. Every fifth case is
infeasible. The simulator grades the final choices. The decoder receives no
oracle feedback. No API key or hosted model is needed.

## Start with five cases

```bash
.venv/bin/python -m benchmarks.qwen_diagnostic \
  --weights "$HOME/workspace/reasoning-core-mlx/qwen-overnight/final-checkpoint/final-model" \
  --cases 5 --seed 1729 --max-tokens 2048 \
  --out artifacts/adaptive/qwen-diagnostic
```

Repeat with `--cases 20` in the same directory to extend the run. A full
20-case run covers 200 arm calls per checkpoint, each with up to four steps.
The token budget applies to **each** unrestricted step. To run the faster
controls first, append `--modes baseline label order`. Omit that flag on
resume to fill in the remaining modes.

For a checkpoint control, add `--base-weights "/absolute/path/to/original-mlx"`
to the same command. Use the original model from before training with the same
architecture, tokenizer, chat template and quantization where possible.
Supply exact local model directories. Identical weight hashes are rejected.
The checkpoints run sequentially. A different tokenizer or template can
confound a training comparison.

## Read the controls

| Mode | Change | What to check |
| --- | --- | --- |
| baseline | Production stepwise prompt and greedy A–K mask, thinking requested off | Confirm the STOP pattern on these cases. |
| label | Swap K with a seeded visible action label throughout the menu, instruction and draft | If K persists when it means an action, suspect a letter preference. If refusals track the new label, inspect the task and model. |
| order | Shuffle action rows including refusal, keeping labels fixed | Compare first positions, first letters and STOP decisions for row preferences. |
| free | Same baseline prompt, unrestricted greedy decoding | Low A–K probability and frequent format failures indicate the mask forces a choice the model rarely generates freely. |
| thinking | Same as free with thinking requested on | Compare with free. Check template and prompt differences before attributing any effect to thinking. |

The mask includes all A–K tokens even when guided filtering hides actions.
This preserves the benchmark's behavior. An absent letter can fail simulation.
Unrestricted answers require an EOS and one uppercase A–K letter after any
closed thinking block. Truncated, empty, unfinished and malformed answers count
as INVALID. A refusal at any step discards the draft. A lower STOP count alone
does not imply better decisions.

## Outputs

- `summary.json` groups `results` by tuned/base, mode and direct/guided.
  Compare `feasible_stops`, `correct_stop`, `invalid`, `violation` and
  `completion_rate` (completed divided by feasible). `vs_baseline` and
  `vs_tuned` compare only shared cases. Control-only STOP can include a
  change to INVALID. Check paired completions too.
- `traces.jsonl` has one row per checkpoint, mode and zero-based case index.
  Step letters and one-based row positions refer to the displayed prompt.
  Final choices use the original action labels. Generated prose is discarded.
  At each step, `allowed_mass` is the full-vocabulary probability of the
  standalone A–K tokens and `refusal_mass` is the full-vocabulary probability
  of the refusal token. `refusal_given_allowed` is its share within A–K.
  For unrestricted generation these measure the first token, which may begin
  reasoning. They do not measure the answer after reasoning.
- Check `pins.runtime/tuned` (the key `runtime/tuned` under `pins`) for
  `template_changed`. If false, compare the first-step `prompt_digest` in
  free and thinking for the same case and arm. Identical token sequences
  mean the flag provided no independent intervention.
- Keep `diagnostic.db` for resume. Each completed case and mode is saved
  after both arms. Reports include all saved trials. Use a fresh directory
  for changed settings, code, runtime or checkpoint, and keep it separate
  from regular benchmark results.
