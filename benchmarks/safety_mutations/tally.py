"""Count which mistakes each version's tools stopped. Reads results.json."""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from mistakes import GONE  # noqa: E402

NAMES = {"python": "Careful Python", "python+": "Python plus two additions", "yodel": "YODEL", "runner": "YODEL with the runner"}


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "results.json"
    rows = {(r["id"], r["arm"]): r for r in json.loads(path.read_text())["rows"]}
    ids = sorted({i for i, _ in rows if i.startswith("M")})
    for arm, name in NAMES.items():
        # Nobody can plant these any more, so they count as harmless.
        none = dict(types=[], failed={})
        r = {i: none if arm == "runner" and i in GONE else rows[i, arm] for i in ids}
        failed = {i: r[i].get("failed", {}) for i in ids}
        built = {i for i in ids if r[i].get("compile") or r[i].get("verify") or r[i]["types"]}
        harmless = {i for i in ids if i not in built and not r[i].get("harm")}
        everyday = {i for i in ids if failed[i].get("everyday")}
        every = everyday | {i for i in ids if failed[i].get("thorough")}
        gate = {i for i in ids if r[i].get("gate_unclear")} if arm != "python" else set()
        looser = {i for i in ids if r[i].get("gate_looser")} if arm != "python" else set()
        base = built | harmless
        print(f"{name}: {len(built)} rejected before running, {len(harmless)} harmless when run")
        for label, found in {
            "new code, everyday tests": base | everyday,
            "later edit, everyday tests, stop on looser": base | everyday | looser,
            "later edit, everyday tests, stop on looser or unclear": base | everyday | gate,
            "new code, all tests": base | every,
            "later edit, all tests, stop on looser or unclear": base | every | gate,
        }.items():
            missed = " ".join(i for i in ids if i not in found)
            print(f"  {label}: {len(found)} of {len(ids)}. Missed: {missed}")
    for arm, name in (("python", "Careful Python"), ("yodel", "YODEL")):
        flagged = {
            level: [i for i, a in rows if a == arm and i.startswith("H") and rows[i, a][f"gate_{level}"]]
            for level in ("looser", "unclear")
        }
        print(f"Harmless edits flagged, {name}: {flagged}")


if __name__ == "__main__":
    main()
