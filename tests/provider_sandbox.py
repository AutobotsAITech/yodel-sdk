"""Explicit, authorized release-lab boundary. No fallback to the fixture provider."""

from http.client import HTTPSConnection
import os
import re
import secrets
import time

import yodel as y
from yodel.replay import write
from candidate import REAL, PROVIDER
from host.policy import require

# Expected host projection and independent provider facts after each schedule.
# A late injected second delivery must be distinguishable from a second send.
EXPECTED = {
    "withdraw": ("NO_EFFECT", 0, True, True),
    "rotate": ("NO_EFFECT", 0, True, True),
    "no-guard": ("BLOCKED", 0, False, False),
    "late": ("VERIFIED", 1, True, True),
    "restart": ("VERIFIED", 1, True, True),
    "expired": ("VERIFIED", 1, True, True),
    "exhausted": ("OUTCOME_UNKNOWN", 0, False, False),
    "merge": ("OUTCOME_UNKNOWN", 0, False, False),
    "closed": ("VERIFIED", 1, True, True),
    "uncertain": ("OUTCOME_UNKNOWN", 0, False, False),
    "ack": ("PENDING", 0, False, False),
    "incomplete": ("DELIVERED", 1, False, False),
    "duplicate": ("VERIFIED", 1, True, True),
    "second": ("VIOLATION", 2, True, True),
    "audit-loss": ("VERIFIED", 1, True, True),
}


def opaque(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def validate(row, case, variant):
    phase, n, coverage, final = EXPECTED[variant]
    calls = int(variant != "no-guard")
    require(
        set(row)
        == {
            "case",
            "variant",
            "journal",
            "provider",
            "workers",
            "schedule",
            "audit",
            "log",
        }
        and row["case"] == case
        and row["variant"] == variant
        and type(row["workers"]) is list
        and len(set(row["workers"])) == len(row["workers"]) == 2
        and all(
            opaque(x)
            for x in [*row["workers"], row["audit"], row["log"], row["schedule"]]
        )
        and row["audit"] != row["log"],
        "RECEIPTS",
    )
    host, truth = row["journal"], row["provider"]
    require(
        set(host)
        == {
            "operation",
            "condition",
            "calls",
            "phase",
            "settlements",
            "attempts",
            "suppressed",
            "correction",
            "escalated",
        }
        and set(truth)
        == {
            "operation",
            "condition",
            "calls",
            "deliveries",
            "coverage",
            "final",
            "injected",
        },
        "FIELDS",
    )
    require(
        all(
            opaque(host[k]) and truth[k] == host[k] for k in ("operation", "condition")
        ),
        "BINDING",
    )
    require(
        type(truth["calls"]) is list
        and len(truth["calls"]) == calls
        and truth["calls"] == host["calls"]
        and type(truth["deliveries"]) is list
        and len(set(truth["deliveries"])) == len(truth["deliveries"]) == n
        and all(opaque(x) for x in truth["calls"] + truth["deliveries"])
        and truth["coverage"] is coverage
        and truth["final"] is final
        and truth["injected"] is (variant == "second"),
        "PROVIDER_TRUTH",
    )
    require(
        type(host["attempts"]) is int
        and host["attempts"] == calls
        and host["phase"] == phase
        and type(host["settlements"]) is int
        and host["settlements"] == int(phase in {"VERIFIED", "NO_EFFECT", "VIOLATION"})
        and host["correction"] is (variant == "second")
        and host["suppressed"] is (case in {"T2", "T3"})
        and host["escalated"] is (variant in {"exhausted", "second"}),
        "JOURNAL",
    )


def check(receipt, request, now):
    require(
        set(receipt)
        == {"request", "environment", "adapter", "issued", "expires", "rows"}
        and receipt["request"] == y.digest(request)
        and receipt["environment"] == "real-provider-sandbox"
        and receipt["adapter"] == request["adapter"]
        and type(receipt["issued"]) is int
        and type(receipt["expires"]) is int
        and request["started"] <= receipt["issued"] <= now < receipt["expires"]
        and type(receipt["rows"]) is list,
        "ATTESTATION",
    )
    expected = {
        (case, variant) for case, variants in REAL.items() for variant in variants
    }
    operations = set()
    for row in receipt["rows"]:
        key = (row["case"], row["variant"])
        require(key in expected, "SCHEDULE")
        expected.remove(key)
        validate(row, *key)
        operation = row["journal"]["operation"]
        require(operation not in operations, "OPERATION_REUSE")
        operations.add(operation)
    require(not expected, "MISSING_SCHEDULE")


def qualify(root, plan):
    # The trusted lab runs two workers against the approved integration and
    # returns redacted independent records. Never print response bodies or keys.
    report = dict(
        status="blocked",
        profile=PROVIDER,
        candidate=plan["candidate"],
        simulationOnly=True,
    )
    path = root / "manifest.json"
    write(path, report)
    host = os.getenv("YODEL_SANDBOX_HOST", "")
    token = os.getenv("YODEL_SANDBOX_TOKEN", "")
    identity = os.getenv("YODEL_SANDBOX_IDENTITY", "")
    adapter = os.getenv("YODEL_SANDBOX_ADAPTER", "")
    if not (
        re.fullmatch("[a-z0-9.-]+", host)
        and token
        and opaque(identity)
        and opaque(adapter)
    ):
        write(path, dict(report, reason="MISSING_AUTHORIZED_SANDBOX"))
        raise SystemExit(
            "Blocked: configure an approved sandbox host, identity, adapter and token."
        )
    require(not plan["candidate"]["dirty"], "DIRTY_CANDIDATE")
    request = dict(
        version=1,
        environment="sandbox",
        candidate=y.digest(plan["candidate"]),
        identity=identity,
        adapter=adapter,
        schedules=REAL,
        started=int(time.time()),
        nonce=secrets.token_hex(32),
    )
    directory = root / request["nonce"]
    write(directory / "request.json", request)
    write(path, dict(report, reason="IN_FLIGHT", nonce=request["nonce"]))
    client = HTTPSConnection(host, timeout=300)
    try:
        client.request(
            "POST",
            "/v1/qualification",
            y.canonical(request),
            {"Content-Type": "application/json", "Authorization": "Bearer " + token},
        )
        response = client.getresponse()
        require(response.status == 200, "SANDBOX_HTTP")
        receipt = y.decode(response.read(4194305))
        check(receipt, request, int(time.time()))
    except Exception:
        write(path, dict(report, reason="SANDBOX_INCOMPLETE", nonce=request["nonce"]))
        raise SystemExit(
            "Sandbox incomplete. Resolve possible effects by request nonce before retrying."
        ) from None
    finally:
        client.close()
    write(directory / "receipt.json", receipt)
    write(
        path,
        dict(
            report,
            status="passed",
            nonce=request["nonce"],
            receipt=y.digest(receipt),
            expires=receipt["expires"],
        ),
    )
