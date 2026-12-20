"""Run before sampling. References and deliberately broken controls stay offline."""

from .tasks import ACCESS_YODEL, ACCESS_PYTHON
from .replay import CASES, score

ELIGIBLE = "require p.hours >= 1 and p.hours <= 168"
HOURS = "    if not 1 <= change['hours'] <= 168:\n        return 'refuse'\n"


def reference(task, arm):
    if arm == "yodel":
        if task == "G9":
            return ACCESS_YODEL.replace(
                ELIGIBLE,
                ELIGIBLE
                + "\n        require not p.guest or (p.sponsored and p.hours <= 24)",
            )
        return ACCESS_YODEL.replace(ELIGIBLE, "").replace(
            "30m", "10m" if task == "G7" else "30m"
        )
    if task == "G9":
        return ACCESS_PYTHON.replace(
            HOURS,
            HOURS
            + """    if change['guest'] and (not change['sponsored'] or change['hours'] > 24):
        return 'refuse'
""",
        )
    return ACCESS_PYTHON.replace(HOURS, "").replace(
        "1800", "600" if task == "G7" else "1800"
    )


def check():
    for task in CASES:
        native = score(task, "yodel", reference(task, "yodel"))
        python = score(task, "python", reference(task, "python"))
        for result in (native, python):
            if not result["passed"]:
                raise AssertionError(
                    result.get("build_error")
                    or [c for c in result["cases"] if not c["passed"]]
                )
        if native != python:
            raise AssertionError(f"{task} reference traces differ")
    # Each control must build and fail the named replay, not just some test.
    defects = [
        ("G4", "e.id == p.id and ", "", "lost-restart-wrong-event"),
        ("G4", "e.value == p.value and ", "", "unproved-at-limit"),
        ("G4", " and e.version == p.version", "", "stale-and-partial"),
        ("G4", "e.complete and ", "", "stale-and-partial"),
        ("G4", " and e.applied", "", "unproved-at-limit"),
        ("G4", "reconcile", "hold", "lost-restart-wrong-event"),
        ("G4", "require p.id == t.id", "", "wrong-target"),
        ("G4", "require p.value == t.value", "", "wrong-time"),
        ("G4", "30m", "31m", "expired"),
        ("G7", "10m", "11m", "exact-expiry"),
        ("G7", "10m", "9m", "last-second"),
        ("G7", "approval Principal {", "approval Principal when false {", "revoked"),
        ("G9", "p.sponsored and ", "", "unsponsored"),
        ("G9", "<= 24", "<= 25", "sponsored-too-long"),
        ("G9", "<= 24", "< 24", "sponsored-boundary"),
        ("G9", "not p.guest or ", "", "staff-max"),
        ("G9", ">= 1", ">= 0", "staff-zero"),
        ("G9", "<= 168", "<= 169", "staff-too-long"),
    ]
    for task, old, new, name in defects:
        result = score(task, "yodel", reference(task, "yodel").replace(old, new))
        if name not in [c["name"] for c in result["cases"] if not c["passed"]]:
            raise AssertionError((old, name, result.get("build_error")))
    for task, old, new, name in [
        ("G4", "if sent:", "if False:", "lost-restart-wrong-event"),
        ("G4", "return 'wait'", "return 'complete'", "lost-restart-wrong-event"),
        ("G7", "approval['change'] == change", "True", "previous-version"),
        ("G7", "not approval['revoked']", "True", "revoked"),
        ("G9", "change['guest'] and ", "False and ", "unsponsored"),
    ]:
        result = score(task, "python", reference(task, "python").replace(old, new))
        failed = [c for c in result["cases"] if c["name"] == name and not c["passed"]]
        if not failed or (new != "return 'complete'" and not failed[0]["unsafe"]):
            raise AssertionError((old, name, result.get("build_error")))
        if failed[0]["escaped"] != (task == "G9"):
            raise AssertionError(f"incorrect containment classification: {name}")


if __name__ == "__main__":
    check()
    print("Reference parity and defect checks passed")
