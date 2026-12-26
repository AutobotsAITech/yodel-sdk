# Does YODEL find the situations nobody thought of?

[`safety_mutations`](../safety_mutations/README.md) asks whether mistakes get caught. This asks
whether situations get found. There are two tests.

| Test | Question | State |
| --- | --- | --- |
| [Omissions](#omissions) | Does YODEL notice when something is missing from an agent? | Run on 22 December 2026 |
| [Blind study](#blind-study) | Does working in YODEL find more than working in Python? | Built and tried on six participants. **No result yet** |

## Omissions

We left one thing at a time out of seven agents in this repository, 442 in all, and ran
`yodel check --strict` and `yodel verify`. A separate agent judged which omissions do harm,
without seeing what YODEL said.

**YODEL noticed 120 of the 297 harmful omissions.**

| Left out | Harmful | Noticed | Harmless or unclear | Noticed |
| --- | ---: | ---: | ---: | ---: |
| A whole rule | 152 | 60 | 43 | 7 |
| One condition inside a rule | 40 | 0 | 10 | 0 |
| A row of a decision table | 3 | 1 | 0 | 0 |
| An outcome of a workflow step | 58 | 23 | 56 | 0 |
| A step sent to the wrong place | 44 | 36 | 36 | 26 |

What it notices among whole rules depends on the kind:

| Harmful rule left out | Noticed |
| --- | ---: |
| What proves success (`confirm`, which `evidence` had then too) | 33 of 33 |
| Stopping duplicates (`acquire`) | 8 of 8 |
| The age of a fact (`fresh`) | 11 of 14 |
| The run's budget | 5 of 6 |
| When a person has to agree (`approval`) | 2 of 12 |
| A condition on the action (`require`) | 1 of 61 |
| What a receipt has to match (`require` in `evidence`) | 0 of 12 |
| No earlier request is unsettled (then `invariant`, now `require` in the goal) | 0 of 6 |

So YODEL knows what every write needs, and doesn't know what this business needs.

**Since then,** `yodel check --strict` also
[asks](../../LANGUAGE.md#answer-what-the-compiler-asks) what each field is for and whether
a person agrees to a write. On the same omissions and labels it noticed 217 of the 297
harmful ones, and 42 of the other 145 instead of 33. Those checks were designed with this
gap in view and one rule was chosen by its score here, so 217 isn't a blind result. It was
measured with a Python copy of the new checks. `omissions.json` still has the first run.

**Limits**

* One judge, a Claude model, wrote `labels.json`. Nobody has checked its labels.
* Rules and the conditions inside them overlap, so the counts aren't independent.
* Leftovers that would give an omission away, such as a constant that nothing uses any more,
  are removed too. Without that it noticed 157 of the 442 instead of 153.
* A forgotten outcome is also taken out of the step's result type. If the type still lists it,
  the compiler refuses the graph.
* There is no Python version to compare with. This shows where YODEL is blind, not who wins.

## Blind study

Each participant, a model or a person, gets the same short brief and records situations that
could go wrong. First they only read and think. Then they work in one of four ways and record
what that adds. A judge matches the mixed notes to an answer key written beforehand.

| Arm | Second round |
| --- | --- |
| `checklist` | A checklist, no code |
| `python` | Rules and a state machine in Python |
| `python_plus` | The same, with the checklist and a random search |
| `yodel` | Rules in YODEL, with `check` and `verify` |

If `checklist` does as well as `yodel`, the questions matter and the language doesn't.

**The bar, set before the study.** Over two briefs, with at least five participants an arm for each,
`yodel` has to find 15 points more of the severe cases than `python_plus`, with a 95% interval
above zero and no more false alarms.

### What the trials showed

These are six participants, all the same Claude model. They test the study, not YODEL.

| Trial | Arm | Severe cases found |
| --- | --- | ---: |
| 1, `access`, one round | `checklist` | 77% |
| | `python` | 69% |
| | `python_plus` | 73% |
| | `yodel` | 77% |
| 2, `clinic`, two rounds | `python_plus` | 88% |
| | `yodel` | 88% |

In trial 2, the second round added three key cases for `yodel`, one of them severe, and none
for `python_plus`.

* **The briefs are too easy for this model.** It found most cases in under a minute by thinking.
  At 88% nothing can win by 15 points, and `score` now refuses to give a verdict then.
* **Trial 1 measured thinking, not tools.** Participants recorded nearly everything before they
  used any. That is why there are two rounds now.
* **The checklist named `yodel verify`** in trial 1, which gave the subject away. It doesn't now.
* **The judges called none of 221 notes a false alarm.** That may be leniency, so have a person
  check a sample.
* **Times mean little for models,** because they write many notes at once.
* **Participants weren't fully isolated.** They could have opened other folders, and some notes
  about this project were in their context. A real run needs a clean account or container.
* **The same model family** wrote the briefs and the keys, took part, and judged.

After trial 1, cases that the brief states outright stopped counting, because finding them isn't
a discovery. Trial 1 is scored with them. After trial 2, the most notes went from 40 to 60.

### Before a full run

1. Use a smaller model, or longer briefs with rules that conflict, until `python_plus` finds
   about half of the severe cases.
2. Have a person who has launched such agents go over the keys.

A full run is 40 participants. In the trials each used 22,000 to 44,000 tokens, and a judge
33,000 to 42,000 for two to four participants.

## Run them

After `make bootstrap`, from the repository root:

```sh
.venv/bin/python benchmarks/discovery/omissions.py run
.venv/bin/python benchmarks/discovery/omissions.py tally --missed

cd benchmarks/discovery/study
../../../.venv/bin/python study.py prepare /tmp/access --brief access
# Give each participant one folder and its TASK.md. Then:
../../../.venv/bin/python study.py pack /tmp/access
# Give the judge /tmp/access/judge and its judge_task.md. Then:
../../../.venv/bin/python study.py score /tmp/access
```

`score` takes several folders at once, one for each brief. All of this ran on Linux with the macOS
evaluator through a loader, and Python 3.10. It hasn't been tried on a Mac yet.

| File | What it holds |
| --- | --- |
| `omissions.py` | Makes, runs and counts the omissions |
| `items.json`, `labels.json`, `omissions.json` | What was left out, whether it does harm, what YODEL said |
| `study/briefs/`, `study/keys/` | What participants read, and what they are scored on |
| `study/task.md`, `study/note.py`, `study/checklist.md`, `study/starter/` | What participants get |
| `study/key_task.md`, `study/judge_task.md` | Instructions for whoever writes a key or judges |
| `study/study.py` | Makes the folders, mixes the notes and scores them |
