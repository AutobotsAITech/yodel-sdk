"""Run every selected test, record durations and reject unexpected skips."""

import argparse
import json
from pathlib import Path
import shutil
import time
import unittest

from host.sandbox import pg_bin

FRAMEWORK_TESTS = {
    "test_integrations.CheckoutTests.test_decline_survives_price_drop_during_interrupt",
    "test_integrations.CheckoutTests.test_new_tool_call_for_new_review",
}
MLX_TEST = "test_adaptive_constraints.NativeDecoding.test_greedy_token_selection"


class Timed(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seconds = {}

    def startTest(self, test):
        self.start = time.monotonic()
        super().startTest(test)

    def stopTest(self, test):
        self.seconds[test.id()] = round(time.monotonic() - self.start, 4)
        super().stopTest(test)


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("group", choices=["all", "offline", "postgres", "frameworks"])
    group = parser.parse_args().group
    if group in {"all", "postgres"}:
        for name in ("initdb", "pg_ctl"):
            if not shutil.which(pg_bin(name)):
                raise SystemExit(
                    f"Missing {name}. Install PostgreSQL 14+ or use make test-offline."
                )
    pattern = "test_integrations.py" if group == "frameworks" else "test*.py"
    suite = unittest.defaultTestLoader.discover("tests", pattern=pattern)
    selected = [
        test
        for test in cases(suite)
        if group in {"all", "frameworks"}
        or bool(getattr(test, "postgres", False)) == (group == "postgres")
    ]
    ids = [test.id() for test in selected]
    if not ids or len(set(ids)) != len(ids) or unittest.defaultTestLoader.errors:
        raise SystemExit(
            f"Check discovery for {group}: {unittest.defaultTestLoader.errors}"
        )
    if group == "frameworks" and not FRAMEWORK_TESTS.issubset(ids):
        raise SystemExit("Missing framework tests")
    result = unittest.TextTestRunner(resultclass=Timed).run(
        unittest.TestSuite(selected)
    )
    skipped = {test.id(): why for test, why in result.skipped}
    report = Path("artifacts/tests") / (group + ".json")
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps(
            dict(
                collected=ids,
                seconds=result.seconds,
                skipped=skipped,
                failed=[t.id() for t, _ in result.errors + result.failures],
            ),
            indent=2,
        )
    )
    unexpected = skipped.keys() - (FRAMEWORK_TESTS if group != "frameworks" else set())
    if (
        group in {"offline", "all"}
        and skipped.get(MLX_TEST) == "optional MLX-LM runtime unavailable"
    ):
        unexpected.discard(MLX_TEST)
    if unexpected or result.testsRun != len(ids) or not result.wasSuccessful():
        raise SystemExit(
            f"Check {report} for failures, missing tests or unexpected skips {unexpected}"
        )


if __name__ == "__main__":
    main()
