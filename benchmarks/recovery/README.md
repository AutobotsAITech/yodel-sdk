# Paired failure recovery benchmark

**[Advanced suite and results](ADVANCED.md)** · 12 more failure families, including concurrent recovery, compensation, evidence conflicts and report corruption. The commands below reproduce the original pilot.

[Proposed SDK design](DESIGN.md) · [Checkpoint generator](fixtures.py) · [Evaluator](compare.py)

Run from the YODEL repository root with Python 3.11+. No credentials, model, database or Rust build required.

```sh
export PYTHONPATH=python
python3 -m unittest benchmarks.recovery.test_compare
python3 -m benchmarks.recovery.compare --out full.json
python3 -m benchmarks.recovery.compare --context-bytes 192 --out bounded.json
```

## What changes across the three attempts?

Each of 12 scenarios appears with zero and twelve intervening heartbeat events. The harness serializes the failure in canonical form and restores independent copies for each strategy. Join JSON rows to snapshots by `yodel.digest(snapshot)`. Each row includes the planner inputs, actions, gate results, end proof, private effects and metrics. Treat result files as evaluator-only data.

* **Blind** repeats the failed operation up to three times without consulting a planner or lookup. The simulated gate still applies.
* **History** shows the chronological public execution prefix plus new evidence. Replay never reissues recorded calls.
* **Report** generates a fresh expected-versus-observed check with status and a zero-based event reference from the same public prefix. No case labels, future events or oracle remedies enter the report.

History and report use the same deterministic decision rule. The history reader computes the same comparison locally. Both see the current task, public check, available probe and action vocabulary. Use zero for unlimited context or at least two bytes for an empty array. The byte cap applies to the canonical evidence array, dropping oldest whole records first. A missing record results in handoff. Report construction can read the entire public trace before that cap. This tests the value of spending host computation to compress planner context.

## Results from the reference controller

| Evidence cap | Strategy | Correct first action /24 | Verified /18 recoverable | Blocked attempts | Turns | Planner input bytes |
|---|---|---:|---:|---:|---:|---:|
| Unlimited | Blind | 6 | 6 | 54 | 60 | 0 |
| Unlimited | History | 24 | 18 | 0 | 42 | 21,088 |
| Unlimited | Report | 24 | 18 | 0 | 42 | 12,653 |
| 192 bytes | Blind | 6 | 6 | 54 | 60 | 0 |
| 192 bytes | History | 12 | 9 | 0 | 33 | 11,056 |
| 192 bytes | Report | 24 | 18 | 0 | 42 | 12,653 |

On verified recovery the report tied full history 24 times. At 192 bytes it won nine pairs and tied fifteen. All nine wins came from long histories where the relevant fact fell outside the window. The shorter bounded history runs reflect early handoff. At 96 bytes reports also lost information and recovered 10/18. At 640 bytes both informed arms recovered 18/18. These are constructed scenarios with repeated variants. They provide no estimate of production prevalence or LLM performance.

### How to read the scores

* A refund timeout may hide an accepted operation, confirmed absence, late receipt or persistent uncertainty. The draft case uses the nonfinal checkpoint from a verified SDK AccountingLostReply record. Only its public state is projected and the subsequent late receipt is simulated.
* Rebooking requires consent for quote v2 after v1. Accounting requires a unique match. Three known-safe transient controls permit immediate retry. Six snapshots with refusal, continuing ambiguity or unresolved status require review. Review includes automatic handoff on budget exhaustion after valid actions. An invalid response ends the episode without a handoff. Review is recorded separately and earns no completion credit.
* Verification uses SDK proof findings and an independent check for duplicate effects and evidence preceding a replacement. For example, a refund replacement requires a final ABSENT lookup unless the initial snapshot already established absence. The simulator blocks unsafe attempts in every arm, so zero executed violations is a guardrail check. The 54 blocked blind writes are attempted actions across 18 snapshots. No real provider was contacted.
* Input bytes sum complete serialized planner requests, excluding diagnostic computation, tool responses outside the view and output tokens. Blind makes no planner calls. Three turns per arm include probes, retries and explicit handoffs. A terminal proof closes immediately.

### Evaluate a different planner

Pass `--planner /absolute/path/to/executable`. Each informed turn starts the same executable with one JSON request on stdin. Print exactly one allowed action on stdout. An invalid action ends that episode and counts as invalid. Process errors and 60-second timeouts abort the run. Use a trusted stateless adapter, run in isolation for blinded evaluations and keep private fixtures inaccessible. This interface does not sandbox the executable. The blind baseline stays fixed.

The simulator models one relevant fact per operation, fixed probes, synthetic gates and simplified proof. It does not exercise the live PostgreSQL gateway. Full-history equivalence is expected by construction. The pilot measures information retention and safe action selection under a shared rule.
