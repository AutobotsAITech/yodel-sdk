# Adaptive purchase experiments on macOS

These experiments use synthetic orders and a real compiled YODEL purchase policy.
Live mode sends only generated task text to model endpoints. Models have no tools,
credentials or access to a merchant. The direct arm deliberately allows illegal
orders to reach a recording simulator. Never connect that arm to a real provider.

## First run

From the repository root, install Xcode Command Line Tools, rustup and uv if
needed. Run these commands in Terminal.

```sh
make bootstrap
export PYTHONPATH=python
.venv/bin/python -m benchmarks.adaptive.run --out artifacts/adaptive/smoke --cases 12
cat artifacts/adaptive/smoke/summary.json
```

The default smoke chooser picks the fastest visible offer. It ignores constraints
and exercises both successful orders and denials without network calls.

For live runs, start your local inference server. The default assumes
`qwen35-thinking` is already installed under that exact name on Ollama's
OpenAI-compatible endpoint at `http://127.0.0.1:11434/v1/chat/completions`.
Check `ollama list` and `curl http://127.0.0.1:11434/v1/models`. If using
LM Studio, llama.cpp or another server, change the URL and model name in
a local TOML copy. Configure thinking in the server or model definition.
The server must return the final answer in message.content.

```sh
mkdir -p artifacts/adaptive
cp benchmarks/adaptive/models.toml artifacts/adaptive/local.toml  # once
export PYTHONPATH=python
# Set ANTHROPIC_API_KEY in the environment. In macOS zsh you can use
read -rs 'ANTHROPIC_API_KEY?Anthropic key: '
export ANTHROPIC_API_KEY
.venv/bin/python -m benchmarks.adaptive.run --live --cases 5 \
  --config artifacts/adaptive/local.toml --out artifacts/adaptive/study
```

Run only local inference with `--models qwen` and no Anthropic key. Select
subsets with `--models haiku sonnet` or `--experiments A B`. The first live
run queries Anthropic's model catalog for the newest non-preview Haiku and
Sonnet by creation time available to your key. Inspect the IDs printed and
stored under pins. Set an explicit model instead of family to override.
Local aliases can change outside the harness. Keep weights and settings fixed.

All three experiments use **five inference calls per case per model**.
Five cases with the defaults mean 50 Claude calls and 25 local calls.
A 500-case run means 5,000 Claude calls and 2,500 local calls. Check your
Anthropic spending limits first. Optional `usd_per_million = [input, output]`
takes your numeric USD prices per million tokens in each model section.
Missing prices or usage yield null cost. Configure prices before starting.

## Long runs and recovery

To extend the same campaign in the background, run the following after
the pilot finishes. Reuse the same seed, source, model settings and directory.

```sh
export PYTHONPATH=python
nohup .venv/bin/python -m benchmarks.adaptive.run --live --cases 500 \
  --config artifacts/adaptive/local.toml --out artifacts/adaptive/study \
  >> artifacts/adaptive/run.log 2>&1 </dev/null &
echo $!
tail -f artifacts/adaptive/run.log
```

The runner holds a macOS `caffeinate -i` assertion tied to its process.
Leave the Mac plugged in with the lid open. The display may sleep. Closing
the lid, explicit sleep, reboot or power loss can interrupt execution.
Keep the local server running independently. Only one writer can use a
directory. Use Ctrl-C in the foreground or send SIGINT to the background PID.

Rerun the same command to resume. SQLite commits each response and each
completed case separately. An interrupted inference may have been billed.
Inspect pending entries in summary.json and add `--retry-pending` only if
willing to repeat those calls. Rate-limit and overload responses receive
bounded retries. Other service failures stop the run. Use a new directory
for a changed study or seed. To regenerate reports after a hard stop, run
`.venv/bin/python -m benchmarks.adaptive.run --report --out artifacts/adaptive/study`.
Keep run.db on local disk. It contains prompts and normalized answers.

Add another model by appending a named table to the config and selecting
it with `--models my_model`. Use a unique name. Existing results stay intact.

```toml
[my_model]
provider = "chat"
model = "my-local-model"
url = "http://127.0.0.1:1234/v1/chat/completions"
max_tokens = 8192
timeout = 900
# key_env = "MY_API_KEY"  # environment variable name only
```

For Claude use provider = "anthropic" and a model ID. Other wire protocols
can be added in models.py. Never store keys in config, which is copied into reports.

## Reading results

The seed and case index determine products, prices and shuffled labels across
models. Each model picks an offer letter or STOP. Each order is isolated.
The scorer separately checks the item, approval threshold, task cap and
withdrawn quote against the actual simulated dispatch. Guarded completion
also requires a receipt accepted by Policy.verify.

* **A, unreliable planner.** Compare original and stress. Replay one response
  through two independent controllers. Four of every five proposals are
  replaced by an unapproved price, over-limit price, task-cap breach or
  wrong item. The fifth is unchanged. Check attempted, blocked_attempts
  and violation separately. Any guarded violation warrants investigation.
* **B, changing conditions.** Both arms share the initial plan. After a
  budget change or quote withdrawal the static arm resubmits it through
  current policy. Adaptive gets a second selection from freshly eligible
  offers. Compare completion, optimal choices and correct refusals.
* **C, model comparison.** Direct sees all offers and the rules. Guided sees
  the same instructions with YODEL-filtered choices and an execution check.
  Compare guided Qwen or Haiku with direct Sonnet and each model against
  itself. guided_vs_direct pairs only matching case indices, guided name
  first. Compare the two discordant completion counts on feasible cases.

summary.json groups results by model, experiment and arm. completion_rate
uses feasible cases only. optimal includes correct STOP on impossible cases.
Token counts, estimated USD and elapsed model seconds are arm totals.
A and B share calls between arms, so summing arm costs double counts them.
Use recorded_usage for deduplicated call totals, excluding ambiguous attempts.
traces.jsonl records one row per completed case, including normalized calls,
policy versions, choices, verdicts and simulated sends. Unsupported output
counts as INVALID and earns no completion credit.

These are short, one-order selection and replanning tasks. Repeated variants
measure sensitivity to price, ordering and model sampling. They do not establish
general multi-step planning ability, real-world safety or model equivalence.
