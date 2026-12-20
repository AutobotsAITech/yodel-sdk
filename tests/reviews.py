"""Independent owner evidence, kept separate from automated simulation results."""

from host.policy import require
from provider_sandbox import opaque
import yodel as y

# Values must reference distinct, independently reviewed evidence objects.
REQUIRED = {
    "collector": (
        "langsmith",
        "secondary",
        "linked-wakes",
        "no-export",
        "drop-receipt",
        "tenant-isolation",
        "redaction",
    ),
    "security": (
        "privileges",
        "dependencies",
        "artifact-scan",
        "egress",
        "negative-controls",
    ),
    "drill": (
        "11A",
        "AP12",
        "revoke",
        "pause",
        "refusal",
        "cursor",
        "receipt",
        "stop",
        "stale-restore",
        "restart-decision",
    ),
    "shadow": ("dinner", "shopping", "returns", "inquiry", "refund", "accounting"),
    "capabilities": (
        "conditional-acceptance",
        "operation-lookup",
        "coverage",
        "finality",
        "expiry",
        "rollback",
    ),
    "performance-baseline": (
        "machine",
        "matched-fixtures",
        "latency",
        "rss",
        "backlog",
        "verified-cost",
        "regression-review",
    ),
    "adoption": (
        "baseline",
        "team",
        "core-diff",
        "accounting-rebuild",
        "catalog-swap",
        "model-swap",
        "withdrawal",
        "blinded-split",
    ),
}
EFFORT = {
    "setupMinutes",
    "firstOfflineMinutes",
    "firstProtectedMinutes",
    "recoveryLines",
    "operatorLines",
    "missingRules",
    "holdMinutes",
    "overblocks",
    "failedCents",
    "failedRuns",
}


def review(data, candidate, now):
    require(
        set(data)
        == {
            "candidate",
            "reviewed",
            "expires",
            "owner",
            "evidence",
            "adoption",
            "safetyIncidents",
        }
        and data["candidate"] == y.digest(candidate)
        and opaque(data["owner"])
        and type(data["reviewed"]) is int
        and type(data["expires"]) is int
        and data["reviewed"] <= now < data["expires"]
        and type(data["safetyIncidents"]) is int
        and data["safetyIncidents"] == 0
        and set(data["evidence"]) <= REQUIRED.keys(),
        "REVIEW",
    )
    for gate, records in data["evidence"].items():
        require(
            set(records) == set(REQUIRED[gate])
            and all(opaque(x) for x in records.values())
            and len(set(records.values())) == len(records),
            "REVIEW_RECORDS",
        )
    if "adoption" in data["evidence"]:
        require(set(data["adoption"]) == {"inquiry", "accounting"}, "DOMAINS")
        for report in data["adoption"].values():
            require(
                set(report)
                == {"schedule", "fixtures", "python-temporal", "yodel", "domainEdits"}
                and opaque(report["schedule"])
                and opaque(report["fixtures"])
                and type(report["domainEdits"]) is int
                and report["domainEdits"] == 0,
                "PORTABILITY",
            )
            for arm in ("python-temporal", "yodel"):
                measures = report[arm]
                require(
                    set(measures) == EFFORT
                    and all(type(n) is int and n >= 0 for n in measures.values()),
                    "EFFORT",
                )
    else:
        require(data["adoption"] == {}, "ADOPTION")
    return dict.fromkeys(data["evidence"], "passed")
