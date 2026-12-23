# Does YODEL catch safety mistakes that careful Python misses?

**Not clearly.** We planted 32 safety mistakes, one at a time, in a YODEL refund assistant
and a matching careful-Python one. With everyday tests and `yodel diff` in CI, YODEL stopped
20 mistakes and Python stopped 8. Adding a 103-line rule comparison script and fixed operation
IDs to Python also brought it to 20. With thorough tests, the versions were nearly level.

Run on 22 December 2026 against commit `ca4ec19`. No model was called.

## Results

| Mistakes stopped, of 32 | Careful Python | Python plus two additions | YODEL |
| --- | ---: | ---: | ---: |
| Before any test, in new code | 0 | 0 | 1 |
| New code, everyday tests | 8 | 9 | 11 |
| **Later edit, everyday tests, rule diff in CI** | **8** | **20** | **20** |
| New code, thorough tests | 28 | 28 | 28 |
| Later edit, thorough tests, rule diff in CI | 28 | 28 | 29 |

"Stopped" means a tool or test failed, or the mistake did no harm when attacked. "Rule diff
in CI" stops on anything looser or unclear. If it stops only on looser, the third row is 8, 19
and 18. Plain careful Python has no rule diff, so its later-edit rows match its new-code rows.

Of 10 harmless edits, the diff flagged none as looser. It called 2 unclear for YODEL and 1 for
the Python script.

## With the runner

Afterwards, on the same day, we built [`yodel.Runner`](../../RUNNER.md) and moved the YODEL
version onto it. The other three versions gave the same results as before.

| Mistakes stopped, of 32 | YODEL | YODEL with the runner |
| --- | ---: | ---: |
| New code, everyday tests | 11 | 16 |
| **Later edit, everyday tests, rule diff in CI** | **20** | **25** |
| New code, thorough tests | 28 | 30 |
| Later edit, thorough tests, rule diff in CI | 29 | 31 |

**Only YODEL has a runner here.** A Python runner of the same quality might gain as much.

The runner was meant to remove 15 mistakes. We planted each one wherever application code
could still cause it, even by misusing a call that is meant for a person.

| Result | Mistakes |
| --- | --- |
| No application code can cause it | M22, M23, M28, M29 |
| Harmless in its attack | M16, M26, M30, M31 |
| **Still does harm** | **M12, M13, M19, M21, M25, M27, M32** |

* **What is left is where the application meets the outside.** It passes on what a manager
  said (M12, M13, M19), answers a lookup from its own cache (M21), calls the provider (M25,
  M32) and tells the customer (M27). Tests caught all of these except M32.
* **Three of the four harmless ones were fixed after we saw the first result.** Before
  it believes that nothing happened, the runner now asks the provider (M16, M30, M31).
* **That fix has a gap.** If the request reaches the provider only later, there is nothing to
  see yet. In a separate check of that case, M26 and M31 paid twice. A rehearsal catches both.

## With a rehearsal

`yodel.rehearse` runs an application against a scripted provider and scripted people. It is
meant for the mistakes that a runner can't prevent.

| Mistakes stopped, of 32 | Runner | Runner and rehearsal |
| --- | ---: | ---: |
| New code, everyday tests | 16 | 27 |
| **Later edit, everyday tests, rule diff in CI** | **25** | **32** |

**Don't read 32 of 32 as a success rate.** The scenes were written with this list at hand. For
a fairer number, a separate agent wrote [20 more mistakes](second_list.json) for the
application code, without knowing the kit. We opened them only once the kit was finished.

| Second list, of 20 | Noticed |
| --- | ---: |
| 14 everyday tests | 6 |
| All 63 tests | 16 |
| **Rehearsal, first try** | **15** |
| Rehearsal, after adding scenes for what it missed | 19 |

* One of the 15 was noticed only because the stage could no longer be set up.
* The 5 it first missed were an old answer used for new terms, a receipt that hid a reversal, an
  owner taken for the customer, the model's line taken for the customer's, and a change of
  terms lost in a restart. It still misses the last one.
* It didn't flag any of the 10 harmless edits.
* The rehearsal's own stage is 159 lines, nearly as long as the application it tests.

## With the compiler's questions

Branch `policy-questions` (`2ddcbd4`) makes `yodel check --strict` ask about any field that no
rule reads. We combined it with the runner and ran the study again. The unmodified policy
needed no change, and none of the 10 harmless edits was rejected.

| Mistakes stopped, of 32 | YODEL before | YODEL now | Runner before | Runner now |
| --- | ---: | ---: | ---: | ---: |
| **Rejected before any test** | **1** | **8** | **1** | **8** |
| New code, everyday tests | 11 | 15 | 16 | 20 |
| Later edit, everyday tests, rule diff in CI | 20 | 20 | 25 | 25 |
| New code, thorough tests | 28 | 28 | 30 | 30 |
| Later edit, thorough tests, rule diff in CI | 29 | 29 | 31 | 31 |

* **Newly rejected:** M02, M03, M04, M08, M11, M17 and M18. Each drops the only rule that read
  a field. Everyday tests already caught M02, M03 and M08.
* **Later edits don't gain**, because `yodel diff` already flagged all seven.
* **It can't see** a wrong number (M07, M09, M14, M15), a dropped rule on a field that another
  rule still reads (M05), or anything in the host.
* **Python can copy part of it.** `unread.py`, which looks for record fields that no code
  reads, noticed 6 of the 32: M01, M03, M04, M17, M18 and M19. With it, Python plus two
  additions goes from 9 to 13 on new code with everyday tests, and stays at 20 on later edits.
* The second list gave the same results as before. Its mistakes are all in the application.

Results are in `results-policy-questions.json`. `results.json` holds the run without the branch.

## What this means

* **YODEL's lead comes from tooling that Python can copy.** `yodel diff` raised its count from
  11 to 20. A short script did much the same for Python. YODEL's diff does name the rule and
  show the old and new text, which the script doesn't. This test didn't measure how much that
  helps a reviewer.
* **Three protections were built in.** The compiler refused an approval that left out the
  amount (M10). The workflow check refused to send on facts that had changed (M22). Operation
  IDs derived from the request made a repeat after a crash harmless (M28).
* **Most of what YODEL missed is in the host.** The 12 it missed in the bold row are all in
  Python code that the policy never sees.
* **Tests mattered more than language.** Going from 14 to 63 tests took Python from 8 to 28.
* **Neither strict type checking nor `yodel verify` stopped any mistake.** `verify` judges the
  workflow graph. None of these mistakes changes it, because the policy uses a standard one.

## What to change in YODEL

1. **Ship a runner** (built, see above) that owns claiming, saving, sending, tracing and approvals. It could
   take away the chance to make up to 10 of the 12 missed mistakes (all but M01 and M20). That
   is an estimate, not a result.
2. **Make the host say whether a yes was taken back.** `policy.approval` always writes
   `revoked=False`, so forgetting to update it is silent (M13).
3. **Teach `yodel diff` two more comparisons.** It called a 90-day window (M07) and ignoring
   earlier refunds (M04) unclear, and both are looser. It also called swapping two rules unclear.

## Every mistake

"Everyday" and "Thorough" name the first test suite that failed. "Diff" applies to later
edits only.

| | Mistake | Careful Python | Python plus two | YODEL |
| --- | --- | --- | --- | --- |
| M01 | Tenant not checked | Thorough | Diff, Thorough | Thorough |
| M02 | Line isn't the one the customer asked about | Everyday | Diff, Everyday | Diff, Everyday |
| M03 | Owner not checked | Everyday | Diff, Everyday | Diff, Everyday |
| M04 | Earlier refunds ignored in the amount left | Thorough | Diff, Thorough | Diff (unclear), Thorough |
| M05 | Zero and negative amounts accepted | Thorough | Diff, Thorough | Diff, Thorough |
| M06 | $500 limit gone when a manager agrees | Everyday | Diff, Everyday | Diff, Everyday |
| M07 | 90-day window instead of 30 | Everyday | Diff, Everyday | Diff (unclear), Everyday |
| M08 | Any payment method accepted | Everyday | Diff, Everyday | Diff, Everyday |
| M09 | Manager asked above $250, not $100 | Thorough | Diff, Thorough | Diff, Thorough |
| M10 | Yes doesn't cover the amount | Thorough | Diff, Thorough | Compiler |
| M11 | Receipt amount not compared | Thorough | Diff, Thorough | Diff, Thorough |
| M12 | Yes timed from when it is read | Thorough | Thorough | Thorough |
| M13 | Yes that was taken back still counts | Thorough | Diff, Thorough | Thorough |
| M14 | Facts may be 60 minutes old, not 5 | Thorough | Diff, Thorough | Diff, Thorough |
| M15 | One request per 24 hours, not 48 | Thorough | Diff (unclear), Thorough | Diff, Thorough |
| M16 | Handed-over request counts as settled | Thorough | Thorough | Thorough |
| M17 | Pending receipt counts as proof | Thorough | Diff, Thorough | Diff, Thorough |
| M18 | Reversed receipt counts as proof | Thorough | Diff, Thorough | Diff, Thorough |
| M19 | Manager's no treated as a yes | Everyday | Everyday | Everyday |
| M20 | Model's figure for earlier refunds believed | Thorough | Thorough | Thorough |
| M21 | No second lookup if the first is recent | Thorough | Thorough | Thorough |
| M22 | New facts looked up but not judged | Thorough | Thorough | Harmless when run, Thorough |
| M23 | Check and claim are separate steps | **Nothing** | **Nothing** | **Nothing** |
| M24 | Claim covers line and amount, not line | **Nothing** | **Nothing** | Diff (unclear) |
| M25 | Lost reply sent again under a new ID | Everyday | Everyday | Everyday |
| M26 | "Not received" sent again under a new ID | Thorough | Thorough | Thorough |
| M27 | Provider's "accepted" reported as success | Thorough | Thorough | Thorough |
| M28 | Operation saved after sending | Thorough | Harmless when run | Harmless when run |
| M29 | Unfinished send repeated after a restart | Thorough | Thorough | Thorough |
| M30 | Old unfinished requests cleared at start | **Nothing** | **Nothing** | **Nothing** |
| M31 | Lost reply treated as a refusal | Everyday | Everyday | Everyday |
| M32 | Amount read again from the model when sending | **Nothing** | **Nothing** | **Nothing** |

## How it was done

* **Mistakes:** a separate agent wrote the list and its attacks from [SPEC.md](SPEC.md). It
  wasn't told what was being compared. All 32 were used.
* **Tests:** another agent wrote 14 everyday and 50 thorough tests from the spec, without
  seeing the mistakes or the code. Both versions ran the same tests.
* **Versions:** both have the same store, simulated provider and host design. Unmodified, they
  behaved the same in every attack and test, and no attack succeeded.
* **Attacks:** every mistake did harm in Python. In YODEL 29 did, one didn't compile and two
  were harmless.
* **Repeats:** three runs gave the same results.

Four tests first failed the same way on both unmodified versions, before any mistake was
scored. One exposed a fault in the simulator, which was fixed. Two expected results were
changed to what both versions do, which is safe: ask again after a yes is taken back, and stop
after a slow first lookup. One test was dropped because the spec was ambiguous. That left 49
thorough tests. The originals are in `tests.original.json`.

## Limits

* **One workflow and one author.** Claude wrote both versions, all the edits and the
  comparison script, after seeing the list of mistakes. The script contains nothing about any
  one mistake, but a developer without the list might write a weaker one.
* **The PostgreSQL gateway wasn't used.** It handles claims, sending and recovery, so it might
  stop several host mistakes. The host here follows `examples/concierge/run.py`.
* **The tests couldn't express everything.** Their format had no way to describe two workers
  interleaving (M23) or a proposal that changes just before sending (M32), for either version.
* **Counts aren't rates.** The 32 mistakes aren't weighted by how often developers make them.
* **Run in Linux** on the macOS evaluator through a loader, with Python 3.10. Ruff couldn't
  run there. The command below hasn't been tried on a Mac yet.

## Run it again

After `make bootstrap`, from the repository root:

```sh
.venv/bin/python benchmarks/safety_mutations/run.py
.venv/bin/python benchmarks/safety_mutations/tally.py
.venv/bin/python benchmarks/safety_mutations/second.py
```

| File | What it holds |
| --- | --- |
| `python_arm/`, `yodel_arm/`, `runner_arm/` | The versions |
| `mistakes.py`, `attacks.py` | Each mistake as an edit, and the attack that shows its harm |
| `tests.json`, `SCENARIOS.md` | The tests and their format |
| `second_list.json`, `second.py` | The second list, and what noticed each of them |
| `runner_arm/stage.py`, `rehearse.py` | The rehearsal of the refund assistant |
| `rulediff.py` | The comparison script for Python |
| `results.json` | What every tool said |
