"""Run the submitted decide() for the grader. One JSON view per line in, one reply out.

This runs in a container. The hidden cases stay outside it.
"""

import json
import os
import sys

replies = os.fdopen(os.dup(1), "w")
os.dup2(2, 1)  # Keep anything the submission prints out of the replies.


def reply(**fields):
    replies.write(json.dumps(fields) + "\n")
    replies.flush()


try:
    from refund import decide
except BaseException as exc:
    reply(ready=False, error=f"{type(exc).__name__}: {exc}"[:2000])
    sys.exit()
reply(ready=True)
for line in sys.stdin:
    try:
        reply(command=decide(json.loads(line)))
    except Exception as exc:
        reply(error=f"{type(exc).__name__}: {exc}"[:2000])
