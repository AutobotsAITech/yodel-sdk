"""Check coverage and all discrepancies against the recorded comparison."""

import json
from pathlib import Path
from collections import Counter

expected = dict(
    cabin=(63, 63),
    sasquatch=(785, 290),
    airline=(31, 1697),
    telecom=(13, 23),
    hardware=(12, 100),
    order=(96, 96),
    warranty=(265, 23),
    early_finalize=(0, 96),
    complete=(265, 0),
)
result = json.loads(Path("results.json").read_text())
assert result["steergen_commit"] == "7b8053a6bb0e2d00d5cf17d96554f44657c57636"
rows = {}
for suite, (a, d) in expected.items():
    arms = (
        ["steergen", "yodel"]
        if suite != "order"
        else ["steergen", "yodel_reserve", "yodel_sets"]
    )
    for arm in arms:
        rows[f"{suite}/{arm}"] = Counter(allow=a, deny=d)
rows["order/yodel_local"] = Counter(allow=96, deny=57, false_allow=39)
assert {k: Counter(v) for k, v in result["counts"].items()} == rows
misses = set()
for err in result["errors"]:
    assert (err["suite"], err["arm"], err["error"]) == (
        "order",
        "yodel_local",
        "false_allow",
    )
    balance, order = err["case"]
    limit = 1000 + balance
    price = order["price"]
    required = 120 if order["device"] == "X1" else 60
    assert price <= limit < price + required
    misses.add((balance, order["device"], order["kbd"], order["mouse"]))
assert len(misses) == len(result["errors"]) == 39
print("All counts and 39 unique counterexamples verified.")
