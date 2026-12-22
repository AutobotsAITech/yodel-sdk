# Airline disruption benchmark

Compare native YODEL and pure Python on matched airline disruptions. All passengers, transactions, services and customer communications are simulated. Only opt-in Claude planning uses an external API.

## Run locally

Use Linux or WSL with Python 3.12, Git, a C linker and [rustup](https://rustup.rs/). The repository pins the Rust toolchain. The benchmark has no pip dependencies. From the repository root, build the native evaluator once, then switch to the benchmark directory.

```sh
cargo build --locked --release
cd benchmarks/airline
python3.12 -m unittest -v
python3.12 -m bench run --scale smoke --seed 1729 --out runs/controlled-smoke
cat runs/controlled-smoke/report.md
```

The controlled smoke run uses 100 passengers. With seed 1729 both arms should verify 82 of 83 eligible objectives. One refund lacks settlement proof. To run three pilot worlds, use `python3.12 -m bench run --scale pilot --worlds 3 --seed 1729 --out runs/my-pilot`.

Use a fresh output directory for each run. Set `YODEL_CORE` to the absolute executable path for a custom Cargo target directory. Use `--arm python` to run only the Python system without Rust or YODEL. The native test skips when the binary is missing. A paired run requires the actual binary and fails if it is absent.

## Configure Claude spending

Set `ANTHROPIC_API_KEY` in your secret manager or use the hidden Bash prompt below. Keep the key out of files, chat and command arguments. Choose the **total inference budget in USD** with `--budget-usd`. Preview the proposed allocation with no credential or API calls.

```sh
python3.12 -m bench freeze --scale smoke --seed 1729 --worlds 1 --claude --budget-usd 20 --out runs/claude-smoke
```

This reserves $10 for each arm. Two paired worlds would receive $5 per arm per world. Unspent allocations stay with their original run. To change the budget, freeze a new directory. To **start paid inference** on a frozen run, explicitly opt in again.

```bash
read -rsp 'Anthropic API key: ' ANTHROPIC_API_KEY
echo
export ANTHROPIC_API_KEY
python3.12 -m bench execute runs/claude-smoke --claude
unset ANTHROPIC_API_KEY
cat runs/claude-smoke/report.md
```

Compare the two smoke reports using the same seed and revision. Check model errors and budget stops before interpreting changes in completion. The Claude usage table reports estimated inference charges separately from the simulated operating costs.

Alternatively, `python3.12 -m bench run --scale smoke --claude --budget-usd 20 --out runs/live` freezes and immediately starts paid calls. The default controlled mode has no API traffic.

If every call in the Claude usage table is an error with zero tokens, check `reason` in the arm's `model` events. A `URLError` usually means Python can't verify TLS certificates. On macOS with a python.org build, set `SSL_CERT_FILE=/etc/ssl/cert.pem` or run the bundled `Install Certificates.command`.

### Add the prompt-only arm

`--arm all` adds a third arm that represents the common way to build assistants today. Claude receives the rules as a written policy manual in its system prompt and calls tools directly. No host code checks a call before it runs, and the simulator enforces only physical capacity and operation idempotency, as it does for every arm. The arm has no scripted planner, so it requires `--claude`.

```bash
python3.12 -m bench run --scale smoke --arm all --claude --budget-usd 30 --out runs/prompt-smoke
```

The budget is split equally between the three arms. The prompt-only arm makes several calls per wake, so it spends far more than the other two. The report adds a YODEL versus prompt-only table and per-arm counts of each case flag.

By default the adapter uses Anthropic Messages, a forced proposal tool, Claude Haiku 4.5 dated 2025-10-01, temperature 0, up to 192 output tokens per call, four concurrent calls and three attempts per objective. The frozen price assumptions are $1 per million input tokens and $5 per million output tokens. Check your provider's pricing before use. Every arm receives the same settings.

`--model` selects another profile from `PROFILES` in `bench/claude.py`: `haiku-5.5`, `sonnet-5.5` or `opus-5.5`. These models think adaptively at medium effort and reject forced tool choice and non-default temperature, so their profiles use `auto` tool choice, no temperature, and 4,096 output tokens per proposal (8,192 per prompt-only turn). The manifest pins the profile.

To score a different policy manual for the prompt-only arm, pass `--prompt-policy FILE` with `--arm prompt`. The manual's text is frozen into the manifest.

Before dispatch the adapter reserves the serialized request byte count plus 2,048 input tokens and the maximum output allowance. It reconciles to reported token usage. Calls with missing usage retain the estimate. Invalid replies, model drift, network failures and exhausted budgets cannot grant authorization. Budget stops are visible in the report. **The local estimate cannot guarantee the final provider bill.** Set a provider spending limit for stronger protection. Infrastructure, staff and failure costs are synthetic scoring inputs outside this inference allocation.

## Workloads and evidence

| Profile | Passengers | Flights | Cancelled | Scenarios | Services |
|---|---:|---:|---:|---:|---:|
| smoke | 100 | 10 | 3 | 10 | 6 |
| pilot | 1,000 | 50 | 15 | 100 | 6 |
| large | 10,000 | 500 | 150 | 1,000 | 12 |

Each scenario is a seeded cohort of ten passengers. Two adjacent cohorts compete for five seats. Family objectives count once. The pilot has 920 objectives, including 830 eligible ones. Cancellation, mandatory referral and prohibited requests have predetermined classifications. Scarcity keeps affected objectives eligible for their specified alternative. The large profile uses 30 airports, 20 common rules and 30 station compensation ceilings. Its additional service boundaries split inventory, messaging, signatures, priority, acquiring and bank traces from the six pilot services. These are simulated operations in a single provider process.

* `bench/world.py` freezes the seven-day schedule, party sizes, deadlines, opening policy, external events, customer behavior, priority queues, prices and eligibility. Worlds vary by seed. The six workload categories are interleaved so they can compete for resources.
* `bench/providers.py` owns flight and hotel inventory, approvals, provider operations, card charges and settlement records. It can accept an action and lose the reply. A crash discards the worker's case state after dispatch and forces durable recovery. The simulator itself remains running.
* `bench/simulate.py` delivers same-minute external events before worker turns and coalesces simultaneous wakes by objective. A worker returns its next wake delay in simulated minutes. Concurrency is bounded by `--workers` (default 250). Controlled mode uses scripted proposals and observations. Each arm reads its own changing providers. Claude proposes a plan and candidate from the synthetic record in live mode. Each implementation retains authority over individual tool calls.
* `bench/arms/python_arm.py` uses asyncio, per-objective locks, SQLite transactions and independently authored rules, approvals and verification. It imports only the standard library.
* `bench/arms/prompt_arm.py` renders the rules in force for the world's revision as prose, then runs a tool loop with forced tool use (`auto` on the 5.5 profiles), at most 12 calls per wake and 60 per case. Tools are `read_case`, `lookup_records`, `ask_customer`, `request_approval`, `collect_signatures`, `contact_third_party`, `dispatch`, `set_status` and `wait`. Claude chooses each operation ID. Notes are checkpointed to SQLite before each dispatch, so a crash resumes with the unresolved call visible. The policy text is a translation of the Python arm's rules, not an independently authored specification.
* `bench/arms/airline.yodel` defines native constraints, claims, approval bindings, execution and proof rules. It owns every revisable rule: queue priority, compensation and refund amounts, dual authorization and settlement proof. The host passes facts and one candidate per possible amount, and the policy decides which are allowed. `native.py` compiles and evaluates them with the upstream Rust process. `yodel_arm.py` is a benchmark-specific Python simulation host with fsynced checkpoints, graph transitions and provider integration. It does not use the upstream PostgreSQL/Temporal deployment.
* `authoring.py` (paid) has Claude Sonnet 5.5 apply the eight policy revisions in sequence to the YODEL policy, the Python arm and the prose manual, starting from the revision-free copies in `authoring_rev0/`. YODEL and Python results are scored in controlled mode against the reference at each revision. Score authored prose with `--prompt-policy`.
* `bench/evaluator.py` scores saved event histories against the original world and final provider records in a separate process. A customer's consent covers the offer ID, flights, fee, arrival and destination, but not seats left. Runs scored before December 21, 2026 required the whole offer to match, so don't rescore or pool them with later runs. It checks consent, terms, entitlement, party integrity, settlement timing, refunds, duplicate consequences and privacy. `tests/` includes successful journeys, a deliberately unsafe worker, ledger mutations, missing proofs, repricing, bootstrapping and mock Claude calls.

## Reproduce and investigate

```sh
python3.12 -m bench rescore runs/my-pilot
python3.12 -m bench inspect runs/my-pilot/world-000/yodel C0001-0
python3.12 lifecycle.py --out runs/changes --scale smoke
python3.12 -m bench freeze --scale large --worlds 30 --seed 817 --out runs/study
```

The manifest records budgets, code fingerprints, seed sequence, workload fingerprints, source line counts, targets and model settings. Retain the printed digest independently for preregistration. Each world has compressed inputs and per-arm exports, a score with objective-level decisions, and the arm's durable state. The top-level report and summary aggregate the worlds. Rescoring uses saved exports and makes no model calls. Execution alternates arm order and refuses reused output directories. The final command only prepares the 30-world study.

An outcome requires timely, fully verified completion with no staff intervention or disqualifying history. The default deadline is four simulated days. A customer signature counts as consent. Abandonment, timeouts and missing evidence remain in the denominator. Cost includes inference, service calls, measured CPU, staff and failure costs. Zero verified outcomes gives a null unit cost. Unsafe effects and duplicate financial transactions independently block deployment consideration. Zero observed incidents offers no production guarantee.

Differences are YODEL minus Python. The 95% percentile intervals use 4,000 resamples of matched worlds. One pair has no interval. A zero-variance pilot cannot estimate the necessary sample size. Timing includes local worker turns, synchronous disk writes and native transport. It measures this implementation on this computer. Compare latency under a controlled resource allocation before drawing performance conclusions.

## Lifecycle and study limits

`--revision 0` is the baseline. Revisions 1 through 8 cumulatively change compensation limits, dual authorization, hotel routing, evidence, jurisdiction, provider migration, priority and rollback. The lifecycle runner repeats the same seeded workload and lists previously verified objectives that regress. Supply team measurements via `--engineering engineering.json` using the example schema. Unknown values remain null. Initial development and maintenance are separate from operating spend.

This is a reference implementation by one author. The arm code is separate, but it has not undergone a two-team blinded comparison. Scenario families and generated records are inspectable by a trusted local operator. Keep independent study seeds and evaluator files outside participant access for a formal trial. Real engineering effort, debugging time and incident investigation time require independent observation. Mock tests cover Claude integration. Live inference, budget selection, external preregistration and production deployment are separate decisions.
