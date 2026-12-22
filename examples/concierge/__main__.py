"""Talk to the assistant. Everything it books, buys and moves is made up.

    PYTHONPATH=python .venv/bin/python examples/concierge
    PYTHONPATH=python .venv/bin/python examples/concierge --offline
    PYTHONPATH=python .venv/bin/python examples/concierge --demo

The first reads your messages with a Claude model and needs ANTHROPIC_API_KEY.
"""

import argparse
import os
import re
import sys

from claude import MODEL, asker
from concierge import Concierge
from planner import Model, Phrases, Planner
from world import World

HELP = """Ask in your own words. I plan trips, shop, manage your calendar, and cancel or
return what I bought. Today is {today} in this made-up world.
When I ask before spending money, answer with just yes, no or another."""
PHRASES = """Try one of these. Separate several with a full stop.
  plan a trip from New York to Lisbon from 2027-04-08 to 2027-04-12 under $1500
    (add "with up to $50 in cancellation fees" to set what falling through may cost)
  buy a travel adapter and packing cubes by 2027-03-08 under $60
  schedule trip planning with Sam for 45 minutes on 2027-03-04
  move dentist to 2027-03-05
  cancel Hotel Alfama if the fee is under $500
  return packing cubes
Answer a question with yes, no or another. `wait 3 days` lets time pass."""
DEMO = [
    "buy a travel adapter and packing cubes by 2027-03-08 under $60",
    "plan a trip from New York to Lisbon from 2027-04-08 to 2027-04-12 under $1500",
    "another",
    "yes",
    "schedule trip planning with Sam for 45 minutes on 2027-03-04",
    "yes",
    "return packing cubes",
    "yes",
    "wait 2 days",
    "wait 3 days",
]


def turn(desk: Concierge, text: str) -> list[str]:
    asked = [] if desk.asking else desk.questions()
    word = text.strip().lower()
    if word in ("yes", "no", "another") and not desk.asking:
        if not asked:
            return ["I'm not asking you anything right now."]
        return desk.answer(asked[0]["id"], word, asked[0]["terms"])
    if span := re.fullmatch(r"wait (\d+) (minute|hour|day)s?", word):
        return desk.wait(**{span[2] + "s": int(span[1])})
    return desk.tell(text)


def main() -> None:
    parser = argparse.ArgumentParser(prog="concierge", description=__doc__)
    parser.add_argument("--demo", action="store_true", help="play a scripted day")
    parser.add_argument(
        "--model", metavar="NAME", default=MODEL, help="the Claude model to use"
    )
    parser.add_argument(
        "--offline", action="store_true", help="know a few fixed sentences instead"
    )
    args = parser.parse_args()
    offline = args.offline or args.demo
    if not offline and not os.environ.get("ANTHROPIC_API_KEY"):
        parser.exit(1, "Set ANTHROPIC_API_KEY, or add --offline to go without it.\n")
    planner: Planner = Phrases() if offline else Model(asker(args.model))
    script = iter(DEMO)
    with Concierge(World(), planner) as desk:
        if not args.demo:
            today = f"{desk.world.now:%A, %B %-d, %Y}"
            print(PHRASES if offline else HELP.format(today=today))
        while True:
            for q in [] if desk.asking else desk.questions()[:1]:
                print(f"\n? {q['text']}\n  yes, no or another")
            try:
                text = next(script) if args.demo else input("\n> ")
            except (StopIteration, EOFError):
                break
            if args.demo:
                print(f"\n> {text}")
            if not text.strip():
                continue
            try:
                print("\n".join(turn(desk, text)))
            except (ValueError, OSError) as e:
                print(e, file=sys.stderr)
        left = desk.world.remaining()
        print(f"\nLeft in the household budget: ${left}")


if __name__ == "__main__":
    main()
