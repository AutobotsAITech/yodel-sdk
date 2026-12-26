# A travel, shopping and calendar assistant

One assistant books trips, buys things, arranges time and undoes any of it. Every
airline, shop and calendar here is made up, so nothing is really bought. A Claude model
reads your messages, so what you type and the offers it chooses between are sent to
Anthropic. With `--offline` or `--demo`, nothing leaves your machine.

```sh
make bootstrap
export ANTHROPIC_API_KEY=...
PYTHONPATH=python .venv/bin/python examples/concierge
```

Ask in your own words, such as "plan a trip from Mountain View to Las Vegas in the
first week of January". If something is missing or vague, it asks. In its made-up
world today is March 1, 2027.

| Add | To |
| --- | --- |
| `--model NAME` | Use another Claude model |
| `--offline` | Do without a model and type a few fixed sentences |
| `--demo` | Watch a scripted day without a model |

## What it may do

| Policy | It can | It asks first when | It never |
| --- | --- | --- | --- |
| [trip](trip/module.yodel) | Book flights and a room, and cancel them if part of the trip falls through | Before booking a trip, or if cancelling costs more than you accepted | Passes your limit, or flies you abroad on a passport with under six months left or not checked in a day |
| [shopping](shopping/module.yodel) | Place an order | It costs over $75 or the shop is new to you | Starts a subscription or adds things you didn't ask for |
| [calendar](calendar/module.yodel) | Add and move events | Somebody is invited, or an event moves | Double-books you, except for a flight you took |
| [aftercare](aftercare/module.yodel) | Cancel and return | Always | Accepts a fee above the one you gave, or undoes what somebody else bought |

All four share a household budget. Done means that a receipt matched what you agreed
to. A return is done when the money arrives, not when the shop says yes.

## A trip is one decision

It finds two flights and a room that fit your limit together before it books any of them,
and asks once. The booking that would lose most if cancelled goes last. If something falls
through, it cancels the rest in reverse. It asks first if that would cost more than $100 in
all, or the amount you gave, as in "with up to $50 in cancellation fees".

It cancels nothing while it doesn't know what became of a booking. If a provider never
says, a person has to find out and call `Concierge.settle`.

## How it works

1. The model turns the conversation into requests, or asks one question. The host
   checks every field and refuses dates in the past. [plan.txt](plan.txt) is the prompt.
2. Each task follows a [standard workflow](../../LANGUAGE.md#standard-workflows): look,
   choose, review, ask, look again, act and prove. `yodel verify
   examples/concierge/trip` checks every path of it.
3. The model sees fields marked `model` on offers that pass the rules. It can pick among those
   and nothing else. It can't approve anything. Only a bare yes to a question that
   shows the terms does that. Orders the policies allow without asking still go
   through, so a misread message could buy something small.
4. If something changes while you decide, only the affected steps run again. Your yes
   still counts if the terms are the same.
5. If a reply gets lost, it finds out what happened before doing anything else.

| File | What it holds |
| --- | --- |
| `*/module.yodel` | The rules. `because` is what the customer reads when a rule refuses |
| `*/cases.json` | Situations and what should happen. Run `yodel test examples/concierge/trip` |
| `build.py` | The types. Run it after changing one |
| `assistant.py` | Connects each policy to the outside world. [`yodel.Runner`](../../RUNNER.md) carries the tasks out |
| `journey.py` | Books a whole trip or none of it, from the plan in the trip policy |
| `concierge.py` | Turns requests into tasks and runs them in order |
| `areas.py`, `world.py` | What each policy looks up and says, and the synthetic providers |

## Before you connect anything real

This host keeps its runs, claims and budget in memory. `yodel.Runner` has no PostgreSQL store
yet, so don't share it between processes. An unsettled request blocks its own trip or
purchase until a person clears it with `Concierge.settle`. There is no screen for that. A
person can't record that nothing happened while the provider still shows a receipt.

[What building this showed is missing from YODEL](FEATURES.md)
