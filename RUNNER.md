# Runner: high-level spec

*Design agreed on 22 December 2026. See the [hosted pilot](HOSTED.md) for deployment. See
[Where it stands](#where-it-stands).*

## Where it stands

`python/yodel/runner.py` and `runs.py` hold the runner and the in-memory store.
`tests/test_runner.py` ends the process at every save and around every call, and races
eight workers on one run and on one claim. Nothing was sent twice.

| Step | State |
| --- | --- |
| 1. Runner, in-memory store and refund example | Done. The example is `benchmarks/safety_mutations/runner_arm` |
| 2. Mutation study | Done. [Results](benchmarks/safety_mutations/README.md#with-the-runner) |
| 3. Rehearsal kit | Done. `python/yodel/rehearsal.py` |
| 4. Concierge | Done. Its `run.py` is gone |
| 5. PostgreSQL store | Implemented in `python/yodel/postgres.py` |
| 6. Guide and template | [Hosted pilot](HOSTED.md) and `yodel init orders --template runner` |

### The stop rule

The runner alone left 7 of its 15 targeted mistakes able to do harm. They are in how an
application passes on an answer, looks something up, calls the provider or tells the
customer, and no order of steps can prevent them. So the rule was split:

* **Workflow mistakes** have to be impossible or harmless with the runner. They are.
* **Mistakes in the application's methods** have to fail a rehearsal. All from the first list
  do. From a second list, written without knowing the kit, 15 of 20 did on the first try.

### Rehearse an application

A `Stage` puts the application's real code in front of a scripted provider and scripted
people. `rehearse` plays up to 24 scenes on it, such as a lost reply, a no, a yes that was taken
back or facts that change just before sending.

```python
class RefundStage(yodel.Stage):
    def start(self, key, ask): ...        # take on an ordinary request
    def turn(self): ...                   # one round of the application's own loop
    def provider(self, play): ...         # what the provider does with the next request
    def received(self): ...               # what the provider got
    def person(self, question, yes): ...  # somebody answers
    def told(self, key): ...              # whether the customer heard that it worked
    ...                                   # and repeat, restart, withdraw, facts, model

yodel.rehearse(RefundStage, skip={"foreign": "There is one tenant"}).check()
```

A scene that can't happen to an application has to be skipped by name, with a reason that the
report shows. An application that refuses everything fails. So does a stage that ignores its
script. There are two examples: `runner_arm/stage.py` in the study, and `Errands` in
`tests/test_concierge.py`.

A rehearsal doesn't check the policy's limits. `yodel test` and `yodel diff` do that. It also
can't show that a stage behaves like the real provider.

### What differs from the design below

| Change | Why |
| --- | --- |
| `start` also needs `by`, and `action` if a policy has several | The policy judges who asks, and an approval covers it |
| `reconsider(run)` | The request can change, or a customer can want another offer |
| `choose(request, passing)`, optional | A model or a customer can prefer one of the proposals that passed |
| `preview` and `plan=` | `Plan` has to judge its steps before any of them runs |
| `release(run)` | An airline can cancel a booking that was made. Its claim has to end |
| `trace` may also return `Refused` or `Final(receipt)` | A provider can know that nothing will happen, or that a wrong receipt won't change |
| `send` may return `None` for a lost reply | An exception for something so ordinary fills the log |
| A fifth status, `SETTLED` | A person accepts a receipt that the policy doesn't. `DONE` keeps its meaning |
| Asks the provider before believing that nothing happened | A lost reply is easily taken for a refusal |

A policy with a budget the runner can't count, such as `contacts`, is refused.

## Delegating a request

`by` identifies the principal. Omit `actor` for direct work. For delegated
work authenticate both identities, supply `actor` to `start` or `preview`,
and configure a trusted callback on the runner.

```python
def grants(principal, actor, subject, action):
    return directory.current_grants(principal, actor, subject, action)

runner = Runner(policy, application, grants=grants)
run = runner.start(request, "refund-12", by="ana", actor="desk")
```

The callback returns an ordered list of one to eight current grants. A
single grant for the refund example has the following shape.

```python
dict(
    grantor="ana", grantee="desk", subject=request["line"],
    tenant=request["line"]["tenant"], actions=["refunds.IssueRefund"],
    expires="2027-04-01T00:00:00.000Z", revoked=False,
)
```

Every grant must cover the action, subject and tenant. The chain starts at the
principal and ends at the actor. A later link may narrow actions or shorten
expiry. Cycles, expired or revoked grants and unknown fields are refused.
The evaluator binds delegated approvals to the chain and the specific action,
even when a grant covers several actions. Store the identities and fetch the
grants again on each check. Never accept grant data from the assistant.

The runner checks authority before lookup and rechecks it before committing
the operation for dispatch. A committed operation may already have reached
the provider. Reconcile it even if authority later expires. Custom adapters
must enforce revocation at their own dispatch boundary.

## Sending only permitted fields

A trusted `Application` may need the full proposal locally for pricing or
receipt checks. Send only `order.payload` as proposal data and use
`order.operation` for idempotency. Never serialize the entire order.
`Question.proposal` includes only fields marked `reviewer`. The trusted
`describe` callback still receives the original proposal. Its text must
explain material terms without revealing private data to that reviewer.

## Purpose

`yodel.Runner` carries one request from proposal to proven outcome. The policy decides, the
application talks to the outside world, and the runner does everything in between.

Without it, each application writes that middle part. The concierge's `run.py` was 430 lines,
mostly unrelated to travel or shopping. In the [mutation study](benchmarks/safety_mutations/README.md),
all 12 mistakes that YODEL missed after an edit were in code like this.

**Goal:** an application author can't cause a duplicate, unapproved or falsely reported write
by getting the workflow wrong, because they don't write the workflow.

## Who does what

| Part | Owns |
| --- | --- |
| Policy | Limits, approvals, freshness, claims and what counts as proof |
| Runner | Order of steps, saving, claims, approval records, sending, tracing, recovery and the final status |
| Application | Looking up facts, proposing, wording, delivering questions and calling the provider |

## What an application writes

```python
class Refunds(yodel.Application):
    def look(self, fact, key): ...           # ask the system of record about one key
    def propose(self, request, facts): ...   # list proposals. A model may write them
    def describe(self, proposal): ...        # words for the person who approves
    def ask(self, question): ...             # deliver the question. Don't wait for an answer
    def send(self, order): ...               # Accepted or Refused. Anything else counts as lost
    def trace(self, operation): ...          # a receipt, or NotSeen

runner = yodel.Runner(policy, Refunds(), store)

run = runner.start(request, key="ticket-481")   # the same key returns the same run
runner.work()                                   # advance every run that is due
runner.answer(question, yes=True, by="dana", at=given_at)
runner.revoke(question, by="dana")
runner.settle(run, receipt, by="dana")          # a person closes a handed-over run
```

`look` gets a key and never the model's proposal. `send` gets a frozen order with the exact
terms that were checked. No method lets the application skip a check, choose an operation ID
or mark a run as done.

Applications can't override, add or reorder steps. A workflow that doesn't fit keeps its own
host for now.

## Life of a run

1. **Look** up the facts the policy names.
2. **Choose** the best proposal the policy accepts. The runner rejects malformed
   proposals individually and ranks the rest together. A shared source fault
   blocks the whole batch.
3. **Review** it, and **ask** if an approval is due. The run is saved while it waits.
4. **Refresh:** look everything up again and evaluate again. If the facts or terms changed,
   go back to step 1.
5. **Commit:** save the claim, operation ID, exact terms and "sending" in one transaction.
6. **Send** once.
7. **Prove** the result from a receipt, or **trace** the operation if the reply was lost.

These are the steps of `LookAskAct version 1`, run through `Flow`.

Tracing stops at the workflow's `verificationReads` limit, usually 5. If the outcome is still
unknown, the run is always handed over to a person. It is never sent again, and it never
closes because time has passed.

| Status | Meaning |
| --- | --- |
| `WAITING` | For an answer, a receipt or the next trace |
| `DONE` | The policy accepted the receipt. Nothing else produces this status |
| `STOPPED` | Nothing was sent, or the provider definitely refused |
| `HANDED_OVER` | The outcome is unknown. A person has to settle it, and the claim stays held |

## What it guarantees

| Guarantee | How | Mistakes it targets |
| --- | --- | --- |
| At most one send per run | Step 5 is saved before step 6. A run found in "sending" is only ever traced | M25, M26, M28, M29 |
| One request per claim | Checked and taken in one transaction, whichever worker asks | M23 |
| An unknown outcome blocks new work | Only a receipt, a definite refusal or a person can close it. Age never does | M16, M30, M31 |
| Only a current yes counts | The runner stores who answered, when, for which terms, and any withdrawal | M12, M13, M19 |
| Nothing goes out on old facts | Refresh always looks and always evaluates | M21, M22 |
| What was checked is what is sent | `send` receives the saved terms | M32 |
| Success means proof | An "accepted" reply only moves the run to step 7 | M27 |

The IDs refer to the mutation study. These are design targets until the study is rerun.

## What it can't guarantee

* **Honest adapters.** `look` can still return the wrong record or put the wrong tenant on it
  (M01). Keeping the proposal out of `look` makes believing the model's figures harder (M20),
  not impossible.
* **Exactly one effect.** That also needs a provider that treats a repeated operation ID as the
  same request and can say what happened to it. Without that, more runs end `HANDED_OVER`.
* **An instant withdrawal.** A yes withdrawn after step 5 is too late. An application also has to
  call `revoke` when it learns of one.
* **Good rules.** A wrong limit in the policy is enforced faithfully.

## What it reuses

| Existing part | Role | Change |
| --- | --- | --- |
| `Policy`, `Flow`, `Journal` | Decide, check each step and reuse earlier results | None expected |
| PostgreSQL gateway | Claims, single sender, recovery and audit | Separate it from the built-in sandbox examples, so that it accepts an application's own policy and provider |
| `Agent` and its attempts | Model calls inside `propose` | None. They keep their own budget |
| `Plan` | Several writes | Each step becomes a run. `Plan` decides which is next |
| Temporal | Wakes runs on time | Optional. `runner.work()` is enough without it |

`Store` is an interface with two versions: in memory for tests, and PostgreSQL. Both pass the
same tests. The PostgreSQL version is built from the gateway, not written again.

## Not in the first version

* Live providers. v0.1 stays sandbox-only
* Workflows other than `LookAskAct`, so accounting stays as it is
* Consent that lasts for several uses
* Budgets shared between policies

## How we'll know it works

1. **Mutation study:** give both versions a runner of equal quality, or say plainly that only
   YODEL has one. Rebuild the YODEL version on this one and rerun all 32 mistakes. Every
   mistake in the table above should be impossible to write in application code, refused, or
   harmless.
2. **New mistakes:** someone who hasn't seen this spec writes a second list for the
   application's six methods.
3. **Crashes:** kill the process before and after every save and send. No run sends twice.
4. **Races:** many workers on the same run and the same claim. One sends.
5. **Concierge:** port it. Its tests still pass and `run.py` is gone.

## Order of work

1. `Application`, `Runner` and the in-memory store, with the refund example from the study
2. Rerun the mutation study. **Stop and rethink if the targeted mistakes aren't gone**
3. The rehearsal kit, for mistakes in the application's own methods
4. Port the concierge, which tests whether the six methods are enough
5. The PostgreSQL store, built from the gateway, with the crash and race tests
6. Guide, template and `yodel init --template runner`

## Decisions

| Decision | Why | What it costs |
| --- | --- | --- |
| Build the PostgreSQL store from the existing gateway | Its recovery code has already been through 200 random kills | Splitting out the sandbox examples is the largest risk in this plan. The crash tests have to pass again afterwards |
| Applications can't override a step | An override would bring back the mistakes this removes | Workflows that don't fit, such as accounting, stay on their own code |
| A person settles every outcome that tracing can't | It matches the rule for model calls, where an unknown outcome is never retried | More manual work if a provider's lookups are poor |
