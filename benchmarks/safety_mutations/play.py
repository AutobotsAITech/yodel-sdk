"""Play an attack and the tests against the version in the current folder. Prints JSON."""

import json
import logging
import sys

sys.path.insert(0, ".")
from attacks import ATTACKS, harm  # noqa: E402
from common.sim import simulate  # noqa: E402

arm, attack = sys.argv[1], sys.argv[2]
# Lost replies are part of the scenarios.
logging.disable()
if arm == "python":
    from python_arm import host

    make = host.Run
else:
    import yodel

    if arm == "runner":
        from runner_arm import app as host
    else:
        from yodel_arm import host

    policy = yodel.load(host.ROOT)

    def make(w, s, r):
        return host.Run(w, s, r, policy)


def play(s):
    return simulate(s, make, host.start_worker)


out = dict(failed={})
if attack in ATTACKS:
    result = play(ATTACKS[attack])
    out.update(harm=harm(ATTACKS[attack], result), result=result)
for suite, tests in json.load(open("tests.json")).items():
    out["failed"][suite] = [
        t["name"]
        for t in tests
        for r in [play(t)]
        if [p["amount"] for p in r["paid"]] != t["expect"]["paid"]
        or r["reports"] != t["expect"]["reports"]
        or r["errors"]
    ]
print(json.dumps(out))
