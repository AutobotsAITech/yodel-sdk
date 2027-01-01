# Failure diagnosis and recovery for YODEL

**Recommendation** Add a read-only diagnosis pass after a failed transition. Give its output to a bounded recovery controller that submits ordinary proposals through the existing host. Keep the original run, reservations and evidence intact. Start in shadow mode.

This design targets [YODEL at d245ac2](https://github.com/AutobotsAITech/yodel-sdk/tree/d245ac2). The accompanying benchmark implements a small offline version of the loop. The production changes below are proposed.

## 1. Capture the failure boundary

On a rejected proposal, failed postcondition, loss of acknowledgement or stalled transition, commit a checkpoint reference alongside the host event. Use the last committed sequence before any recovery action. Include tenant, objective, operation, attempt, fence, logical instant, policy and package digests, proposal digest, expected checks, observed verdicts, evidence references with issuer and expiry, current holds, remaining budgets and ordered event cursor. Retain the original provider key only in protected host storage.

Use a versioned canonical digest over the checkpoint to join attempts. Persist in a tenant-scoped append-only table with a unique operation, sequence and fence. Authenticate the writer and verify the referenced records. A digest alone cannot establish authority. Simulation may additionally freeze the provider state, clock, future fault schedule and random seed in a separate evaluator store. Those fields must never enter the planner view. Use `yodel.replay.seal/replay` for supported simulation records only.

## 2. Diagnose from evidence

Proposed pure function `yodel.diagnosis.explain(checkpoint, policy) -> DiagnosisV1` evaluates the original proposal at the captured instant. Compare every required precondition, allowed effect, receipt and business postcondition with the corresponding observations. Join on operation, candidate revision and issuer. Reject stale, incomplete, conflicting or incorrectly scoped evidence. Use `yodel.proof.conclude` for effect coverage and preserve the gateway's stronger receipt requirements. Record the earliest supported failed check and its downstream blocked checks. If ordering or cause is uncertain, retain competing hypotheses and mark evidence missing.

A model-visible example after a nonfinal lookup follows.

```json
{
  "version": 1,
  "operation": "refund-7",
  "check": "prior_effect",
  "expected": "final absence before replacement",
  "observed": "OUTCOME_UNKNOWN",
  "evidence": ["event-17", "lookup-18"],
  "missing": ["complete issuer coverage"],
  "blocked": ["replacement"],
  "candidate": "lookup_original"
}
```

Keep the full diagnostic in the audit store. Project through the same field permissions and rule explanations as `python/yodel/brief.py`. Suppress raw payloads, secrets, withheld values, internal limits and unrestricted error text. Never treat provider prose as instructions. An optional model may summarize validated fields or propose a plan. It cannot create facts, approve an action or alter a verdict.

## 3. Recover under host control

Proposed `host.recovery` consumes the checkpoint and diagnosis, re-reads live state, checks the fence and selects one typed proposal per turn. Persist a unique decision keyed by checkpoint, recovery step and proposal digest before dispatch. A worker restart resumes from that decision. On concurrent change discard stale proposals and diagnose the new revision. Count every action against the existing objective budgets and deadline. Start with three additional turns, bound lookups with backoff and hand off earlier on repeated identical evidence without a pending update.

| Observation | Candidate and exit condition |
|---|---|
| Unknown write outcome or partial receipt | Keep holds. Use Gateway.recover and authenticated observe for the original operation. A nonfinal miss leaves the result unknown. Close only after matching proof. |
| Proven absence or pre-dispatch transient error | Consult Gateway.retry_status and revalidate policy, payload, key, deadline and sender exclusion. Only the normal gateway can admit a permitted replacement. |
| Stale fact or changed approved quote | Refresh eligible facts, replan and request consent bound to the new terms if required. Stop on refusal. |
| Several plausible ledger matches | Request discriminating evidence from an authorized source. Post only with a single verified match and fresh permission. |
| Wrong or duplicate effect | Freeze further writes, open an incident and retain evidence. A compensating transaction needs its own policy, approval, key and receipt. |
| Invalid model output or model timeout | Delegate to existing Agent Recovery and host.inference. Repair only eligible invalid output. Escalate UNKNOWN usage and retain the reservation. |

Use the existing REFRESH, REPLAN and INVESTIGATE distinctions. A hard prohibition, untrusted issuer, exhausted budget or unsupported case goes to a person with missing evidence and action history. Evaluate the business goal again after every observation. End in verified completion, valid negative closure, incident or review with holds preserved where needed. A successful transport response alone cannot close the goal.

## 4. Rollout and decision

First replay simulation fixtures, then collect redacted shadow reports with no dispatch. Review a stratified sample for unsupported causal claims, missing blockers, redaction failures and correct evidence references. Enable read-only probes per workflow before considering writes. Require parity with full replay on recoverable cases and zero unauthorized or duplicate effects in fault, race, restart and stale-approval tests before a limited canary. Keep a switch that disables the controller without disabling reconciliation. Track repeated signatures, time to verified closure, interventions, held liability and blocked proposals per policy version.

The pilot supports compact reports when history is long. Keep the underlying trace accessible for audit. Before treating this as a model improvement, freeze a held-out corpus with real failure prefixes, distractors, concurrent changes and multiple interacting checks. Run the same model, prompt, tool schemas, cost cap and paired seeds across views in fresh sessions. Measure actual tokens, latency, invalid proposals, executed violations and verified recovery separately. Report paired differences with intervals clustered by original incident. Compare against a latest-facts summary to isolate the value of explicit discrepancies from compression.
