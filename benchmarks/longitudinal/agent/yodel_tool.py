"""yodel check | diff | test, for the refund repository."""

import json
import subprocess
import sys

COMPILE = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import refund
from engine import Policy
source = Path(sys.argv[1], "refund.yodel").read_text()
print(json.dumps(Policy(source, refund.FIELDS).bundle))
"""


def bundle(folder):
    args = [sys.executable, "-c", COMPILE, folder]
    run = subprocess.run(args, capture_output=True, text=True, cwd="/")
    if run.returncode:
        sys.exit(run.stderr.strip().splitlines()[-1])
    return json.loads(run.stdout.splitlines()[-1])


command = sys.argv[1:]
if command == ["check"]:
    bundle("/work")
    print("ok")
elif command == ["diff"]:
    import yodel

    print(json.dumps(yodel.diff(bundle("/start"), bundle("/work")), indent=2))
elif command[:1] == ["test"]:
    sys.exit(subprocess.call(["pytest", "-q", *command[1:]], cwd="/work"))
else:
    sys.exit("usage: yodel check | diff | test")
