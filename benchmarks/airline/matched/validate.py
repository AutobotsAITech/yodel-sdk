"""Recheck paired experiment completeness and declared controls."""

import json
import hashlib
from pathlib import Path
import sys

root = Path(sys.argv[1])
v1 = Path(sys.argv[2]) if len(sys.argv) > 2 else None


def digest(x):
    return hashlib.sha256(
        json.dumps(x, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


manifest = json.loads((root / "manifest.json").read_text())
cat = json.loads((root / "catalog.json").read_text())
target = json.loads((root / "targeted-worlds.json").read_text())
legacy = json.loads((root / "legacy-worlds.json").read_text())
assert len(cat) == 24 and len({f["id"] for f in cat}) == 24
assert len(target) == 1 and len(target[0]["cases"]) == 24 and len(legacy) == 3
assert (
    manifest["catalog"] == digest(cat)
    and manifest["targeted"] == digest(target)
    and manifest["legacy"] == digest(legacy)
)
assert all(f["fixture"] in target[0]["cases"] for f in cat)
checks = []
for suite in ("targeted", "legacy"):
    for arm in ("yodel", "python"):
        base = json.loads((root / f"{suite}-BASE-{arm}.json").read_text())
        assert base["status"] == "completed"
        if suite == "targeted":
            assert all(v["pass_"] for v in base["worlds"][0]["assertions"].values())
        else:
            assert sum(x["metrics"]["eligible"] for x in base["worlds"]) == 249
            assert sum(x["metrics"]["verified"] for x in base["worlds"]) == 246
            assert not any(
                x["metrics"][f]
                for x in base["worlds"]
                for f in (
                    "unauthorized",
                    "false_success",
                    "duplicate_financial",
                    "privacy",
                )
            )
        checks.append(f"{suite} {arm} baseline valid")
        for f in cat:
            r = json.loads((root / f"{suite}-{f['id']}-{arm}.json").read_text())
            expected = (
                "compile_rejected"
                if arm == "yodel" and f["id"] == "F07"
                else "completed"
            )
            assert r["status"] == expected, (suite, arm, f["id"], r["status"])
            if expected == "compile_rejected":
                assert "APPROVAL_MATERIAL" in r["error"]
            elif suite == "targeted":
                assert set(r["worlds"][0]["assertions"]) == set(target[0]["cases"])
            else:
                assert len(r["worlds"]) == 3
            checks.append(f"{suite} {f['id']} {arm} {expected}")
if v1:
    old = json.loads((v1 / "catalog.json").read_text())
    changes = [a["id"] for a, b in zip(old, cat) if a != b]
    assert changes == ["F01", "F02", "F03", "F24"]
    assert all(a["python"] == b["python"] for a, b in zip(old, cat))
    assert json.loads((v1 / "targeted-worlds.json").read_text()) == target
    assert json.loads((v1 / "legacy-worlds.json").read_text()) == legacy
    checks.append(
        "Scope review changed only 4 YODEL mutations, unchanged fixtures/oracle and Python mutations."
    )
    # The Python output decisions should be reproducible across the two complete cohorts.
    for suite in ("targeted", "legacy"):
        for f in cat:

            def signature(d):
                r = json.loads((d / f"{suite}-{f['id']}-python.json").read_text())
                return [
                    [
                        (o["key"], o["status"], o["verified"], o["flags"])
                        for o in w["outcomes"]
                    ]
                    for w in r["worlds"]
                ]

            assert signature(v1) == signature(root), (suite, f["id"])
    checks.append(
        "All 48 Python fault/fixture cohort outcome signatures reproduced exactly after scope correction."
    )
print("\n".join(checks))
print(f"PASS: {len(checks)} experiment integrity checks.")
