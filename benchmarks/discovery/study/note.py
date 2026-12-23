"""Record a situation. `start` starts the clock and `work` starts the second round."""

import argparse
import json
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIMITS = json.loads((HERE / "limits.json").read_text())
LOG = HERE / "notes.jsonl"
rows = [json.loads(x) for x in LOG.read_text().splitlines()] if LOG.exists() else []

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("situation")
p.add_argument("result", nargs="?")
p.add_argument("--from", dest="source", choices=["thinking", "checklist", "writing", "tool"], default="thinking")
a = p.parse_args()

if a.situation == "start":
    if rows:
        raise SystemExit("The clock is already running")
    row = dict(at=time.time())
elif a.situation == "work":
    if not rows or any("work" in r for r in rows):
        raise SystemExit("Run this once, after the first round")
    row = dict(at=time.time(), work=True)
    print((HERE / "WORK.txt").read_text())
else:
    if not rows:
        raise SystemExit("Run `python3 note.py start` first")
    if not a.result:
        raise SystemExit("Say what goes wrong as a result, too")
    spent = time.time() - rows[0]["at"]
    if spent > LIMITS["minutes"] * 60:
        raise SystemExit("Time is up. This wasn't recorded")
    if sum("situation" in r for r in rows) >= LIMITS["most"]:
        raise SystemExit("There is no room for more notes")
    row = dict(at=time.time(), situation=a.situation, result=a.result, source=a.source)
with LOG.open("a") as f:
    f.write(json.dumps(row, ensure_ascii=False) + "\n")
left = LIMITS["minutes"] - (time.time() - (rows or [row])[0]["at"]) / 60
count = sum("situation" in r for r in [*rows, row])
print(f"{count} of {LIMITS['most']} notes, {left:.0f} minutes left")
