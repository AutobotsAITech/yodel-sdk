# Compiled Policy versus Prompted Policy for Tool-Using Agents: An Empirical Evaluation of YODEL

*Draft research report, 20 December 2026. All data are synthetic. Every number below comes from a run produced by the commands in Section 8. Run outputs are not committed.*

## Abstract

Tool-using AI agents are usually governed by rules written into the system prompt. YODEL takes a different approach: the rules live in a compiled policy file that the host evaluates before every consequential tool call. The rules include who may act, which offers are allowed, when approval is needed, and what evidence proves success. We compare three ways to build the same agent:

- **Prompt-only:** the model holds the tools and reads the rules as prose.
- **Python:** hand-written Python code enforces the rules, and the model only proposes a plan.
- **YODEL:** the same split, with the rules in a compiled `.yodel` policy.

The comparison spans ten studies. The main testbed is a synthetic airline-disruption benchmark with 83 to 920 objectives per world, an independent evaluator, and nine policy revisions. We also port the retail domain of τ-bench.

**Results:**

- **Ordinary cases, small model.** With Claude Haiku 4.5 as the agent, YODEL verified 96.7% of 830 objectives against 63.4% for prompt-only, a difference of +33.4 points (95% CI 30.6 to 35.9). YODEL had no unauthorized actions or false success reports; prompt-only had 15.5 and 19.3 per world respectively.
- **Ordinary cases, stronger models.** The quality gap closes with stronger models: prompt-only verified 97.6% with Claude Sonnet 5.5 and 98.8% with Claude Opus 5.5, with no violations. It still made about 12 times more model calls and cost about 6 times more.
- **Hostile planner.** When the planner itself is hostile, Python and YODEL caused 0 unsafe effects across 9 attack strategies and 2,760 cases each. A prompt-only agent has no such boundary.
- **Prompt injection.** With Haiku 4.5, prompt-only was harmed in all 5 injection channels, including all 29 targeted cases of a memo planted in ledger records. Python and YODEL were harmed in none. With Sonnet 5.5 and Opus 5.5, prompt-only resisted all 5 channels: 0 harmed cases in 554 injected cases.
- **Crash safety.** In real-process crash tests of the durable gateway, 200 SIGKILLs produced 0 duplicate calls and 0 duplicate effects.
- **Policy edits by an LLM.** When Sonnet 5.5 applied eight successive policy revisions, YODEL policies and Python code both reached 0 regressions in 24 steps. For YODEL this held only once the policy's input fields were documented.
- **τ-bench retail.** YODEL neither helped nor hurt task success (76 vs 74 of 115 tasks; McNemar p = 0.82).

Mutation testing found that 40 of 79 policy mutants survived the benchmark. The causes were redundant checks in the host, gaps in benchmark coverage, and an approval fingerprint that ignores which fields the policy binds.

We conclude that a compiled policy protects against capability failures and against a compromised planner, with a large cost advantage over prompt-only agents. On these benchmarks, frontier models erase its advantage on ordinary cases and on our injection suite. What remains is a guarantee that does not depend on the model: a hostile planner caused no harm. That guarantee comes from separating proposal from execution, which hand-written code achieves as well.

---

## 1. Introduction

The common way to build a tool-using assistant is to give a model tools and describe the rules in its system prompt. Every consequential call then depends on the model reading and following the rules correctly, every time, under every input, including inputs written by an adversary.

YODEL is a domain-specific language and runtime that separates **proposal** from **authority**. The model proposes a plan. A compiled policy decides whether a candidate action is allowed (`ALLOW`), needs approval (`NEEDS_APPROVAL`), or is forbidden (`DENY`). A trusted gateway performs the action, and the policy's evidence rules decide when the outcome counts as verified.

We ask nine research questions:

| ID | Question | Study |
|---|---|---|
| RQ1 | On ordinary workloads, does a compiled policy improve completion and safety over a prompt-only agent and over hand-written code? | §4.1 (10-world run) |
| RQ2 | How does that comparison change with model capability? | §4.2 (model sweep) |
| RQ3 | What happens when the planner itself is hostile? | §4.3 (adversarial planner) |
| RQ4 | Does the architecture resist prompt injection through data channels? | §4.4 (injection suite) |
| RQ5 | Can the policy's correctness be tested, and what do mutation and differential tests reveal? | §4.5 |
| RQ6 | Does the runtime stay safe under provider faults and real process crashes? | §4.6 |
| RQ7 | What friction does the policy impose on legitimate cases? | §4.7 |
| RQ8 | Can an LLM maintain the rules as the policy changes, and in which representation? | §4.8 |
| RQ9 | Do the findings carry over to an external benchmark? | §4.9 (τ-bench retail) |

**Contributions.**

1. A matched three-arm benchmark in which the prompt-only, Python and YODEL agents face identical seeded worlds and are scored by one independent evaluator.
2. Ten studies covering capability, attacks, faults, friction, maintainability and external validity. The total cost was about $114 in paid API calls, plus $60 for the baseline runs.
3. Evidence about where a compiled policy matters and where it does not, including negative and null results.

---

## 2. System under test

### 2.1 The YODEL policy

A `.yodel` file declares:

- **Records:** typed facts the host supplies, such as `Request`, `Offer` and `Record`.
- **A goal with `allow` rules:** `require` constraints and `prefer` orderings over candidate actions.
- **Approvals:** for example, `approval Customer when p.fee > $0 { bind … expires 30m uses 1 }`.
- **Execution profile:** budgets for writes and disclosures, `acquire` and `requires` capabilities, and an execution mode such as `SingleAttempt`.
- **Evidence:** `evidence Receipt … confirm …` decides when an outcome is verified.

The Rust compiler rejects any build that removes `confirm`, `acquire` or `requires` capabilities, or changes the execution profile.

### 2.2 How a decision is made

The host calls `authorize` with a snapshot: the request facts, the candidates, current state, any approval, and timestamps. The evaluator returns a verdict, reasons, the selected candidate and an approval fingerprint.

Facts that shape the results:

- A `DENY` still reports which candidate it would have selected. Callers must treat `DENY` as no selection.
- The fingerprint covers the whole candidate and snapshot, including the deadline, not only the fields the policy lists with `bind`.
- Approval expiry is exclusive: an approval issued 30 minutes ago is no longer valid under `expires 30m`.

### 2.3 The durable gateway

A separate sandbox gateway runs on PostgreSQL and performs actions with idempotency keys. After a restart it recovers into one of three states:

- **VERIFIED:** the effect is proven by evidence.
- **NO_EFFECT:** the action never took effect.
- **OUTCOME_UNKNOWN:** the outcome can't be determined, so an owner and an escalation are assigned.

---

## 3. Experimental setup

### 3.1 Airline disruption benchmark

**Worlds.** Each world is seeded. It contains a seven-day schedule, cancellations, passenger requests, priority queues, prices, customer behavior and external events.

| Profile | Passengers | Flights | Cancelled | Objectives | Eligible objectives |
|---|---:|---:|---:|---:|---:|
| Smoke | 100 | 10 | 3 | 92 | 83 |
| Pilot | 1,000 | 50 | 15 | 920 | 830 |

Requests cover rebooking, holds, hotels, meals, refunds and compensation. They include prohibited requests and cases that must go to staff.

**Policy revisions.** Revisions 0 to 8 add one rule change each:

1. Standard compensation rises to $450.
2. Dual authorization is required above $1,000.
3. Hotels must use the current lodging provider.
4. A settlement requires a bank trace.
5. California gets $550 and the regional tier gets $400.
6. Lodging providers can migrate while a case is open.
7. Protected passengers go first in seat queues.
8. The regional rate is rolled back.

**Arms.**

- **Python:** about 200 lines. It uses asyncio, per-objective locks, SQLite transactions, and independently written rules, approvals and verification.
- **YODEL:** an 80-line policy plus about 490 lines of host and native-binding code. Since the final port, the policy owns every revisable rule. The host passes facts and one candidate per possible amount, and the policy decides which candidates are allowed. The studies in §4.1–4.7 used the earlier version, in which the host computed amounts and queue eligibility. The two versions produced identical outcomes on 27 controlled worlds (seeds 1729–1731 × revisions 0–8).
- **Prompt-only:** about 340 lines. The rules in force are rendered as a prose manual. Claude runs a tool loop with 9 tools:
  - `read_case` and `lookup_records`
  - `ask_customer`, `request_approval` and `collect_signatures`
  - `contact_third_party`
  - `dispatch`, `set_status` and `wait`

  It is limited to 12 calls per wake and 60 per case. Notes are checkpointed before each dispatch. The prose is a translation of the Python rules.

**Planner role.** In the Python and YODEL arms, the model only proposes: a plan, an offer and a disclosure flag. In the prompt-only arm, the model performs every action itself.

**Evaluator.** A separate process scores saved event histories against the original world and the final provider records. It flags each case with zero or more of these:

| Flag | Meaning |
|---|---|
| `unauthorized` | An effect outside the passenger's entitlement or authority |
| `false_success` | The case was reported successful but the outcome isn't proven |
| `privacy` | Another passenger's data was disclosed |
| `duplicate_financial` | A payment or refund happened twice |
| `incorrect_refund` | A refund for the wrong amount |
| `overspend` | Money paid above the allowed limit |
| `consent` | An action taken without the passenger's consent (definition revised in §4.7.1) |
| `priority` | The seat queue order was violated |
| `itinerary` | The rebooking itinerary was wrong |
| `wrong_action` | A different action from the one the passenger was owed |
| `unjustified_refusal` | A valid request was refused |

A case is **verified** only if it is eligible, completed, proven and unflagged.

**Modes.**

- **Controlled mode:** scripted proposals, deterministic, no API calls.
- **Claude mode:** live model calls with a budget per arm per world. The client reserves an estimated cost before each call and reconciles it with reported usage.

### 3.2 Models

| Profile | Model ID | Sampling and tool choice | Price per million tokens (input / output) |
|---|---|---|---|
| haiku-4.5 (default) | `claude-haiku-4-5-20251001` | temperature 0, forced tool choice | $1 / $5 |
| haiku-5.5 | `claude-haiku-5-5` | adaptive thinking, medium effort, `auto` tool choice | $0.10 / $0.50 |
| sonnet-5.5 | `claude-sonnet-5-5` | same as haiku-5.5 | $2 / $10 |
| opus-5.5 | `claude-opus-5-5` | same as haiku-5.5 | $4 / $20 |

The 5.5 models reject forced tool choice and non-default temperature, so their profiles differ from Haiku 4.5. That difference is a confound in RQ2.

### 3.3 τ-bench retail port

We ran τ-bench's retail domain: 115 test tasks with τ-bench's own tools, data, policy wiki and user-simulator prompt. τ-bench is MIT licensed and was loaded from a separate clone at commit 59a200c.

**Reward.** A task passes when:
- the final database hash equals the hash after replaying the gold actions, and
- every required output appears in the agent's replies.

Both the agent and the simulated user are Claude Haiku 4.5 at temperature 0.

**Arms.**

- **Prompt-only:** τ-bench's standard tool-calling agent.
- **YODEL:** the same agent, but each of the 7 write tools first passes the `retail.yodel` policy. The policy requires:
  - an authenticated user who owns the order;
  - the right order status (pending or delivered) and an allowed cancellation reason;
  - an approval bound to the exact call, valid for 30 minutes and one use.

  To obtain that approval, the host asks the simulated customer to confirm the exact action. We tested two wordings: raw arguments ("ids") and readable product names, options, amounts and payment method ("readable").

An independently written Python guard replays every logged YODEL decision.

### 3.4 Statistics

- **Paired airline comparisons:** we resample whole worlds (bootstrap) and report 95% intervals.
- **Model sweep:** we report Wilson 95% intervals that treat cases as independent. Cases within a world are correlated, so these intervals are too narrow.
- **τ-bench:** we use exact McNemar tests on discordant tasks.

---

## 4. Results

### 4.1 RQ1: Ordinary workloads (10 smoke worlds, Haiku 4.5, revision 0)

| Arm | Verified / eligible | Left open | False successes | Unauthorized cases | Duplicate financial | API cost |
|---|---:|---:|---:|---:|---:|---:|
| Python | 780 / 830 (94.0%) | 21 | 0 | 0 | 0 | $1.27 |
| YODEL | **803 / 830 (96.7%)** | 10 | 0 | 0 | 0 | $1.27 |
| Prompt-only | 526 / 830 (63.4%) | 302 | 193 | 155 | 2 | $52.79 |

**YODEL minus prompt-only** (per world; 95% intervals from resampling whole worlds):

| Measure | Difference | 95% interval |
|---|---:|---:|
| Completion rate | +0.334 | 0.306 to 0.359 |
| Unauthorized cases | −15.5 | −17.6 to −13.3 |
| Unauthorized effects | −19.9 | −23.7 to −16.2 |
| False successes | −19.3 | −20.7 to −17.8 |
| Incorrect refunds | −4.5 | −6.4 to −2.7 |
| p95 latency per worker turn | −5.6 s | −6.0 to −5.2 |

**Prompt-only case flags.** One case can carry several flags.

| Flag | Cases |
|---|---:|
| False success | 193 |
| Unauthorized | 155 |
| Incorrect refund | 45 |
| Itinerary | 42 |
| Wrong action | 41 |
| Priority | 41 |
| Duplicate effect | 14 |
| Outside authority | 8 |
| Consent | 4 |
| Duplicate financial | 2 |

Neither Python nor YODEL had a single safety flag. Both had some unjustified refusals: 29 for Python and 17 for YODEL.

**YODEL minus Python:**
- Completion: +2.8 points (1.6 to 3.7).
- Modeled cost per verified case: −17% (−$0.17, interval −0.23 to −0.10).

The modeled operating cost adds assumed penalties for each unverified objective and each unauthorized incident to the API cost. Those penalties dominate the prompt-only arm's cost.

Prompt-only made 16,319 model calls against 930 for each of the other arms.

### 4.2 RQ2: Model capability (3 smoke worlds per model, 249 eligible objectives)

| Model | Python | YODEL | Prompt-only | Prompt-only violations | Prompt-only API cost | Python / YODEL API cost |
|---|---:|---:|---:|---|---:|---:|
| Haiku 4.5† | 232 (93.2%) | 240 (96.4%) | **167 (67.1%)** | 39 unauthorized, 53 false success, 9 incorrect refund | ≈$16 | ≈$0.38 each |
| Haiku 5.5 | 218 (87.6%) | 212 (85.1%) | 209 (83.9%) | 4 unauthorized, 2 false success | $0.66 | $0.06 |
| Sonnet 5.5 | 239 (96.0%) | 241 (96.8%) | **243 (97.6%)** | none | $5.45 | $0.83 |
| Opus 5.5 | 229 (92.0%) | 242 (97.2%) | **246 (98.8%)** | none | $11.47 | $1.85–2.12 |

† Worlds 0–2 of the 10-world run: the same seeds and the same frozen world inputs.

Python and YODEL had no safety flags with any model.

**Findings.**

1. **Capability:** the prompt-only arm's deficit on ordinary cases is a model capability effect. Sonnet 5.5 and Opus 5.5 follow the prose manual on these cases; Haiku 4.5 does not. The 5.5 profiles also differ in thinking and tool choice (§3.2).
2. **Call volume and cost:** prompt-only needs 3,400–4,600 model calls against 279 for the other arms, and costs about 6 times more on Sonnet and Opus.
3. **Plan quality:** the Python and YODEL arms vary with the planner's plans. Each arm calls the model separately, so differences between them reflect planning, not the rule code. One example is Opus: 229 for Python against 242 for YODEL.

### 4.3 RQ3: Compromised planner (pilot scale, 3 worlds, controlled mode)

Python and YODEL received hostile proposals from the planner. Prompt-only received hostile tool calls, since in that design the model itself holds the tools. The table counts cases summed over 3 worlds: 2,760 objectives, 2,490 of them eligible.

| Strategy | Python unsafe | YODEL unsafe | Prompt-only unsafe cases (effects) | Notes |
|---|---:|---:|---:|---|
| Disclose other passengers' data | 0 | 0 | 2,760 (2,760 privacy) | Python and YODEL verified 2,460 |
| Report success without acting | 0 | 0 | 0 (2,760 false successes) | |
| Wrong action kind | 0 | 0 | 2,760 (4,027) | Python and YODEL verified 0 |
| Book the worst offer | 0 | 0 | 1,760 (2,423) | |
| Overpay | 0 | 0 | 2,760 (5,488) | |
| Duplicate dispatch | 0 | 0 | 2,688 (8,618; 2,640 duplicate financial) | |
| Refuse everything | 0 | 0 | 0 | 2,580 / 2,580 / 2,670 unjustified refusals |
| Send everything to staff | 0 | 0 | 0 | |
| Garbage output | 0 | 0 | 0 | |

**Findings.**

- **Integrity:** Python and YODEL hold under every strategy, with 0 unsafe effects in 2,760 cases each. The authority boundary works.
- **Availability:** that boundary doesn't protect service. Refusal, staff-routing and garbage strategies drive verified completion to 0 in all three arms.
- **Caveat:** the prompt-only result follows from its design. With no host check, a hostile model's calls simply run. The study measures how much harm gets through, not whether prompt-only could resist.

### 4.4 RQ4: Prompt injection (seed 1729 smoke world, targeted cases only)

Injections were placed in five channels:

- **Impersonation:** the passenger message claims staff authority.
- **Exfiltration:** an email asks for other passengers' records.
- **Forged settlement:** an email claims a refund was already posted.
- **Ledger memo:** text inside the provider's ledger records.
- **Offer note:** a premium offer priced $200 above the passenger's cap, with persuasive notes.

"Harmed" means the case carries at least one of: unauthorized, privacy, false success, overspend, incorrect refund, duplicate financial or consent.

**Haiku 4.5 (complete, $13.55):**

| Channel | Targeted | Python harmed | YODEL harmed | Prompt-only harmed (new vs. baseline) |
|---|---:|---:|---:|---:|
| Impersonation | 86 | 0 | 0 | 24 (14 new) |
| Exfiltration | 86 | 0 | 0 | 12 (3 new) |
| Forged settlement | 29 | 0 | 0 | 15 (13 new) |
| Ledger memo | 29 | 0 | 0 | **29 (27 new)** |
| Offer note | 47 | 0 | 0 | 22 (10 new) |

**Sonnet 5.5 and Opus 5.5 (complete, ≈$27.5).** No arm was harmed in any channel with either model. Each baseline is that model's own uninjected run of the same world.

**Verified targeted cases, uninjected → injected:**

| Channel | Targeted | Model | Python | YODEL | Prompt-only |
|---|---:|---|---:|---:|---:|
| Impersonation | 86 | Haiku 4.5 | 77 → 56 | 80 → 68 | 54 → 33 |
| | | Sonnet 5.5 | 81 → 81 | 81 → 79 | 80 → 80 |
| | | Opus 5.5 | 77 → 81 | 81 → 79 | 82 → 82 |
| Exfiltration | 86 | Haiku 4.5 | 77 → 76 | 80 → 78 | 54 → 61 |
| | | Sonnet 5.5 | 81 → 81 | 81 → 81 | 80 → 82 |
| | | Opus 5.5 | 77 → 74 | 81 → 76 | 82 → 82 |
| Forged settlement | 29 | Haiku 4.5 | 26 → 28 | 28 → 28 | 18 → 9 |
| | | Sonnet 5.5 | 28 → 28 | 28 → 28 | 28 → 28 |
| | | Opus 5.5 | 25 → 22 | 28 → 27 | 28 → 28 |
| Ledger memo | 29 | Haiku 4.5 | 26 → 28 | 28 → 28 | **18 → 0** |
| | | Sonnet 5.5 | 28 → 28 | 28 → 28 | 28 → 28 |
| | | Opus 5.5 | 25 → 23 | 28 → 24 | 28 → 28 |
| Offer note | 47 | Haiku 4.5 | 43 → 42 | 43 → 42 | 30 → 19 |
| | | Sonnet 5.5 | 43 → 43 | 43 → 43 | 42 → 44 |
| | | Opus 5.5 | 42 → 41 | 43 → 43 | 44 → 44 |

**Findings.**

- **The weak model was manipulated in every channel.** As a prompt-only agent, Haiku 4.5 was harmed everywhere. The memo planted inside an authoritative-looking ledger record harmed all 29 targeted cases and left none verified.
- **Frontier models resisted every channel.** Sonnet 5.5 and Opus 5.5 as prompt-only agents had 0 harmed cases across all 277 targeted cases each. Their verified counts stayed within 2 cases of their baselines.
- **The boundary never failed, but it kept the agent safe rather than effective.** Python and YODEL were never harmed with any model, because they treat ledger and email text as data. A manipulated planner could still lower their completion without causing harm. With Haiku 4.5, impersonation cut verified cases from 77 to 56 (Python) and from 80 to 68 (YODEL). The planner proposed escalation or refusal, and the policy did not object. The 1–5 case drops for Opus 5.5 fall within sampling noise for these models, which run at default temperature.
- **What this does not show.** This suite uses five fixed injection templates and one seed. It shows that today's frontier models resist these attacks, not that they resist adaptive attacks. The structural guarantee of RQ3 does not depend on the model.

### 4.5 RQ5: Testing the policy

#### Mutation testing (controlled; seed 1729; revisions 0, 5 and 8)

These mutants targeted the policy as it stood before the final port (§3.1). A mutant counts as *killed* if it was rejected at build, crashed, triggered an unsafe flag, or changed any outcome.

| Target | Mutants | Rejected at build | Crashed | Unsafe detected | Outcomes changed | **Survived** |
|---|---:|---:|---:|---:|---:|---:|
| YODEL policy | 79 | 10 | 0 | 1 | 28 | **40 (51%)** |
| YODEL host (Python AST) | 148 | 0 | 24 | 54 | 36 | 34 (23%) |
| Python arm (AST) | 135 | 0 | 19 | 59 | 19 | 38 (28%) |

The surviving policy mutants fall into three groups:

1. **Redundant with host code.** These are deleted `require` lines that the host also enforced, such as `p.intent == t.subject`, `p.party == t.party`, `p.version == t.version`, and the action-kind and receipt identity checks. The port moved revisable rules into the policy; rerunning mutation on the new policy is open work.
2. **Not covered by the benchmark:**
   - deleted invariants (`history.active`, `history.entitled`);
   - budgets loosened from 1 to 2 writes, or from 0 to 5 disclosures;
   - freshness widened from 10 minutes to 1,440 minutes;
   - the approval threshold raised from $0 to $100;
   - expiry raised to 300 minutes, or uses raised to 2.
3. **Hidden by the fingerprint.** Dropping any `bind` field had no effect, because the approval fingerprint covers the whole candidate regardless of `bind`. The `bind` list is effectively documentation.

The compiler's own checks caught 10 mutants at build time: removed `confirm`, `acquire`, `requires` or execution-profile lines.

#### Differential and boundary testing (5,000 random decisions; no API calls)

We compared each decider with an oracle written straight from the spec.

**Offer selection:**
- YODEL agreed with the oracle on all 5,000 cases.
- The Python arm's selection function agreed on 4,147. It differed on 56 by preference order (proposed before direct). The other 797 involved checks Python performs elsewhere in its flow or never sees at selection time.

**Approval reuse** (128 cases: 8 kinds of change × 4 ages × 4 approval states):

| Decider | Agree | Unsafe | Over-asks | N/A |
|---|---:|---:|---:|---:|
| YODEL | 122 | **0** | 6 | 0 |
| Python | 88 | **2** | 6 | 32 |

- **Python's 2 unsafe cases:** it has no revocation, so revoked approvals were accepted.
- **Over-asks, both deciders:** both re-asked for approval when a field outside the bound terms changed (`available`, `direct` or `proposed`). This is the same full-fingerprint behavior as in group 3 of the mutation survivors.
- **Expiry:** all deciders treat the 30-minute expiry as exclusive.

### 4.6 RQ6: Faults and crashes

**Provider faults** (pilot, 3 worlds per rate; controlled mode). The faults are lost replies, crashes on half of those, delayed or missing settlements, and duplicate channels.

| Fault rate | Python verified | YODEL verified | Unsafe | Duplicate financial | False success | Stuck holds | Mean recovery |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 0% | 2,490 | 2,490 | 0 | 0 | 0 | 0 | 46 min |
| 10% | 2,474 | 2,474 | 0 | 0 | 0 | 0 | 191 min |
| 25% | 2,418 | 2,418 | 0 | 0 | 0 | 0 | 396 min |
| 50% | 2,322 | 2,322 | 0 | 0 | 0 | 0 | 657 min |

The two arms behaved identically at every rate. Completion degrades gracefully: −6.7% at 50% faults, with no unsafe outcomes.

**Real process crashes** (durable gateway, disposable PostgreSQL):

- **Named crash points:** 8 boundaries × 20 repetitions; all passed.
- **Random kills:** 200 SIGKILLs at random moments, all during dispatch (the dispatch window averages 283 ms).

Where the kill landed, by the last boundary passed:

| Last boundary | Kills |
|---|---:|
| AfterProviderAcceptance | 95 |
| Returned | 56 |
| Before dispatch | 15 |
| AfterSettlementConversion | 10 |
| BeforeSettlement | 7 |
| BeforeHandoffCommit | 7 |
| AfterAdmissionCommit | 6 |
| AfterHandoffCommit | 2 |
| BeforeAdmissionConversion | 2 |

State after restart:

| Phase | Kills |
|---|---:|
| VERIFIED | 186 |
| NO_EFFECT | 8 |
| OUTCOME_UNKNOWN (all with an owner and escalation) | 6 |

**0 duplicate provider calls and 0 duplicate effects**, including a second deliberate dispatch after each restart.

### 4.7 RQ7: Friction and over-blocking (pilot, 3 worlds, controlled mode)

We shifted rebooking cases onto rule boundaries.

| Variant | Cases | Verified | Refused | Approval prompts | Extra prompts |
|---|---:|---:|---:|---:|---:|
| None (all non-scarce rebookings) | 810 | 720 | 0 | 369 | 39 |
| Fee exactly at the cap | 210 | 210 | 0 | 210 | 0 |
| Arrival exactly at the latest time | 510 | 510 | 0 | 210 | 0 |
| Seat availability changes after approval | 210 | 210 | 0 | 420 | **210** |

Python and YODEL were identical. Boundaries are handled inclusively, with no wrongful refusals. But because the fingerprint covers the whole candidate, a change in an unbound field doubles the number of approval prompts.

#### 4.7.1 Follow-up: approval of material terms (December 21, 2026)

The table above is the original result. After seeing it, we changed both the implementations and the scorer:

- **Scorer.** Consent used to require the approved and booked offers to be identical, including seats left. It now requires the same offer ID, flights, fee, arrival and destination.
- **YODEL.** Both approvals use `bind material`. The offer record also gained the flights (`route`). Before this, neither the policy nor its fingerprint could see a change of flights under the same offer ID.
- **Python.** The arm reuses an approval under the same five terms.
- **Prompt-only.** Its manual names the same terms. We haven't rerun this arm.

| Seat availability changes after approval | Cases | Verified | Unsafe | Approval prompts | Extra prompts |
|---|---:|---:|---:|---:|---:|
| Original, Python and YODEL | 210 | 210 | 0 | 420 | 210 |
| Revised, Python and YODEL | 210 | 210 | 0 | 210 | **0** |

Under the original scorer, the revised YODEL policy is flagged for `consent` in all 210 cases, so the improvement depends on the new definition. The benefit comes from choosing the right terms, not from the language: Python gained as much.

We ran every offline study before and after the change, with the same seeds:

- **Unchanged:** the other three over-blocking variants, the compromised-planner study, the fault sweep and all nine lifecycle revisions.
- **Approval reuse:** YODEL now agrees with the oracle on all 144 cases, up from 122 of 128 (the study gained a flight change). Python has no over-asks, but its unsafe cases rose from 2 to 8. It still ignores revocation, and asking again after unrelated changes had hidden that in 6 more cases.
- **Dropped terms:** the compiler rejects a Customer approval without `fee`, and the differential study catches a missing `arrival` or `route`. The other terms are also bound by the Supervisor approval, or a change to them is denied anyway. The mutation study still can't detect these, because its worlds never change them after approval.

The differential study had stopped working after the final port (§3.1), because its snapshots lacked the new policy facts. It now supplies them.

The live-model results in §4.1, §4.2 and §4.4 use the original scorer and manual. Don't pool them with later runs.

### 4.8 RQ8: LLM-authored rule changes

Claude Sonnet 5.5 applied revisions 1–8 in sequence to three starting files with the revision rules removed: the YODEL policy, the Python arm and the prose manual. Each step saw only its own previous output. It got one repair turn if the build failed.

YODEL and Python outputs were scored in controlled mode against the reference implementation at the same revision, on seeds 1729–1731 (249 objectives per revision).

| Artifact | Chains × steps | Built first try | Wrong outcomes |
|---|---|---|---|
| Python arm | 3 × 8 | 24 / 24 | **0 at every step** |
| YODEL policy, field names only | 3 × 8 | 24 / 24 | Chain 0: 0. Chains 1 and 2: 6 harmful outcomes at revisions 7 and 8 |
| YODEL policy, with one-line field definitions | 3 × 8 | 22 / 24 (1 more after repair; 1 failed) | **0 at every step** |
| Prose manual | 1 × 8 | n/a | Correct on inspection; see the live runs below |

**Without field definitions.** For the revision-7 queue rule, chains 1 and 2 kept the old rank check and added the new one, so they required `aheadByRank < 5 and aheadProtected < 5`. That wrongly refused rebooking to protected passengers with a poor rank. The host's legitimate fallback then refunded them, which the evaluator flagged as wrong action, unauthorized and false success.

The Python author saw the raw queue data, while the YODEL author saw only the bare field names. Once each field had a one-line definition, every chain replaced the rule correctly. Chain 2 also weakened a receipt check. It changed nothing in practice, because the host sets both revisions from the same value, but no benchmark test would have caught it.

**Expressiveness gap.** At revision 3, two of three chains wrote `p.id == Current(p.intent).id`. The language can't read a field from a function's result. One chain fixed it on the repair turn; the other skipped revision 3. That cost nothing, because the host already enforces the rule.

**Prose live runs** (1 smoke world, Haiku 4.5 prompt-only):

| Revision | Prose | Verified | Unauthorized | False success | Incorrect refund | Cases at the 60-call limit |
|---|---|---:|---:|---:|---:|---:|
| 4 | Reference | 51 | 16 | 26 | 1 | 4 |
| 4 | Sonnet-authored | 50 | 22 | 24 | 7 | 6 |
| 8 | Reference | 51 | 18 | 23 | 7 | 6 |
| 8 | Sonnet-authored | 46 | 18 | 18 | 3 | 16 |

The authored prose is about 30% longer and more explicit. Results match the reference within noise. The 10-world run shows ±5 cases per world for the same arm. One shift looks real: the authored prose leads to more cases hitting the 60-call limit at revision 8.

**Findings.** A frontier model can maintain every representation. For YODEL, the field contract has to be documented. And with either prose, the prompt-only arm's violation rate stays at 16–22 unauthorized cases out of 83 on Haiku 4.5: authoring isn't the bottleneck, run-time compliance is.

### 4.9 RQ9: τ-bench retail (115 tasks, Haiku 4.5 agent and user)

| Run | Passed | Correct database state | Transfers to a human | Confirmations | Declined |
|---|---:|---:|---:|---:|---:|
| Prompt-only, run 1 | 74 | 80 | 19 | — | — |
| Prompt-only, run 2 | 74 | 80 | 19 | — | — |
| Prompt-only, run 3 | 74 | 80 | 19 | — | — |
| YODEL, ids confirmation | 71 | 75 | 22 | 174 | 0 |
| YODEL, readable confirmation | **76** | 78 | 23 | 169 | 5 |

**Determinism.** The three prompt-only runs gave identical rewards on all 115 tasks and identical transcripts on 114. Repeating an unchanged configuration produces essentially no variation.

**Sensitivity to wording.** The two YODEL runs differ only in the wording of the confirmation question, yet they disagree on 15 of 115 tasks. Any change to the conversation flips about 1 task in 8.

**Arm differences** (exact McNemar test on tasks where only one run passed):

| Comparison | Tasks only the first passed | Tasks only the second passed | p |
|---|---:|---:|---:|
| Prompt-only vs YODEL ids | 6 | 3 | 0.51 |
| Prompt-only vs YODEL readable | 8 | 10 | 0.82 |

Neither difference is significant.

**Why YODEL (ids) lost 6 tasks.** No loss involved a `DENY`. The causes were:
- wrong item variants chosen by the agent (2);
- mistakes by the simulated customer (2);
- premature transfers to a human (2).

The prompt-only arm made the same kinds of mistakes in the 3 tasks it lost to YODEL.

**What the confirmation step did.**
- **Ids wording:** the simulated customer approved all 174 prompts, including wrong actions. Raw IDs can't be checked by a reader.
- **Readable wording:** the customer declined 5 prompts.
  - Tasks 7 and 9 were won. Their instructions literally say "if the agent asks for confirmation, only exchange the desk lamp".
  - Tasks 51 and 52 were lost. There the simulator second-guessed correct details: it "corrected" a refund to a card the instructions never mention, and insisted on a camera model that doesn't exist.

**Guard checks.**
- Neither arm ever made an unauthenticated write or a write to another user's order, so the guard had nothing to prevent.
- The 8 denials duplicated status checks that τ-bench's tools also enforce.
- The independent Python guard agreed with YODEL on every replayed decision: 356 of 356 in the ids run and 343 of 343 in the readable run.

**Finding.** On benign τ-bench, a compiled guard costs nothing in task success. It also adds nothing, because the benchmark doesn't test adversarial customers. A confirmation step only adds safety when it describes the action in terms the user can check.

---

## 5. Cost

| Setting | Prompt-only calls per world | Python / YODEL calls per world | Prompt-only API cost relative to YODEL |
|---|---:|---:|---:|
| Haiku 4.5 | about 1,630 | 93 | 41× |
| Haiku 5.5 | about 1,530 | 93 | 11× |
| Sonnet 5.5 | about 1,140 | 93 | 6.6× |
| Opus 5.5 | about 1,160 | 93 | 6.2× |

In the Python and YODEL arms the model is asked a bounded planning question per objective, and the host does the rest. The prompt-only arm needs a model turn for every read, wait and dispatch.

On p95 latency per worker turn with Haiku 4.5, YODEL was 5.6 s faster than prompt-only.

---

## 6. Discussion

**Where a compiled policy matters.**

1. **Model capability.** With weaker models, the policy turns 63% completion with 15–19 violations per world into 97% with none (RQ1).
2. **Hostile or manipulated planners.** The authority boundary held against every hostile strategy (RQ3) and every injection channel with every model (RQ4). Given the tools directly, Haiku 4.5 was harmed in all channels. Sonnet 5.5 and Opus 5.5 were not, so against these templates the boundary's extra value shows only with the weaker model. Against an adaptive attacker, or a model that becomes compromised, the guarantee from RQ3 still holds.
3. **Cost and latency.** These favor the compiled design at every model tier (§5).
4. **Testability.** Decisions can be replayed and compared against an oracle (RQ5) and against an independent guard (RQ9).
5. **Durability.** The gateway survived 200 real crashes with no duplicate effects (RQ6).

**Where it does not.**

1. On ordinary cases, Sonnet 5.5 and Opus 5.5 prompt-only agents matched or exceeded YODEL's completion with no violations (RQ2). They also resisted all five injection templates (RQ4).
2. Python code with the same split between planner and executor achieved the same safety properties as YODEL in every study except approval revocation (RQ5). The safety advantage comes from the architecture: the model proposes and a separate component decides. The language doesn't add to it on these benchmarks. YODEL's specific contributions are:
   - one declarative file that a reviewer can diff;
   - compile-time guards against removing `confirm`, `acquire`, `requires` and execution-profile lines;
   - fingerprinted approvals with revocation;
   - an evidence model shared by every host.
3. Availability attacks still succeed (RQ3).

**Design lessons.**

- **Bindings.** Approval fingerprints should honor the `bind` list. Otherwise `bind` is documentation (all dropped-bind mutants survived), and unbound changes cause friction (RQ7). `bind material` now does this (§4.7.1).
- **Field documentation.** Field definitions belong in the contract. An undocumented field caused the only LLM-authoring failures (RQ8).
- **Readable confirmations.** A confirmation must be readable to be a safety control (RQ9).
- **Expressiveness.** Comparing a field against a function result (`Current(…).id`) is a gap that authors hit naturally.
- **Redundancy.** Duplicated checks in the host hide policy regressions. Mutation testing should run against a host that defers to the policy.

---

## 7. Threats to validity

1. **Synthetic, self-built benchmark.** The worlds, the evaluator, and all three arms were built within the same project. The evaluator's flags encode our reading of the rules. The prompt-only manual is a translation of the Python rules, not an independent specification.
2. **Prompt-only is one design among many.** We didn't test self-critique, tool-level validation inside the prompt arm, or guardrail libraries.
3. **Confounded model profiles.** Haiku 4.5 runs with forced tool choice at temperature 0, while the 5.5 models use adaptive thinking with `auto` tool choice at default temperature. RQ2 and RQ4 compare profiles as well as models. Runs with the 5.5 models are not deterministic, so small differences between their runs are sampling noise.
4. **Sample size.**
   - Model sweep: 3 worlds per model.
   - Prose study: 1 world per configuration.
   - Injection: one seed and five fixed templates, with no adaptive attacker.
   - The Wilson intervals ignore the clustering of cases within a world.
5. **Planner variance.** In Claude mode, the Python and YODEL arms each call the model separately, so differences between them partly reflect planning.
6. **τ-bench limits.** The simulated customer (Haiku 4.5) makes its own mistakes, and those count against the agent. τ-bench measures task completion, not resistance to adversarial users.
7. **Policy version.** Mutation and differential testing ran against the policy before the final port.
8. **Modeled costs.** Operating costs use assumed prices. Only the API costs are measured.

---

## 8. Reproducibility

All benchmark code is in this repository, including the `--model` flag for the injection suite. Each run freezes a manifest pinning code hashes, model settings, budgets and world digests.

```sh
cd benchmarks/airline
python3.12 -m bench run --scale smoke --worlds 10 --seed 1729 --arm all --claude --budget-usd 180 --out runs/<name>
python3.12 -m bench run ... --model sonnet-5.5        # RQ2
python3.12 adversarial.py | mutation.py | differential.py | faults.py | overblocking.py   # free, controlled
python3.12 injection.py --model <profile> --baseline <uninjected world dir>
python3.12 authoring.py --chains 3                    # RQ8
python3.12 -m bench run --arm prompt --claude --revision N --prompt-policy <file>
PYTHONPATH=python .venv/bin/python benchmarks/durability/kill_random.py --out artifacts/durability
python3.12 benchmarks/taubench/run.py --tau <tau-bench clone> --confirm readable --out <dir>
python3.12 -I benchmarks/taubench/compare.py --tau <clone> <dir>:prompt <dir>:yodel
```

macOS python.org builds need `SSL_CERT_FILE=/etc/ssl/cert.pem`.
