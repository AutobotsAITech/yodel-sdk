"""Rehearse the refund assistant in the current folder. Prints what failed as JSON."""

import json
import logging
import sys

sys.path.insert(0, ".")
import yodel  # noqa: E402
from runner_arm import app, stage  # noqa: E402

# Lost replies are part of the scenes.
logging.disable()
with yodel.load(app.ROOT) as policy:
    report = yodel.rehearse(lambda clock, store: stage.Refunds(clock, store, policy))
if "--text" in sys.argv:
    print(report)
else:
    print(json.dumps({r.scene: r.failed for r in report.results if r.failed}))
