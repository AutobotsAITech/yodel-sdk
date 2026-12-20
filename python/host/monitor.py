"""Aggregate-only metrics. Scrape each tenant through its own restricted login."""

from yodel import Data
from . import store
from .telemetry import Telemetry

# Threshold is inclusive. The event sink accepts only declared incident kinds.
ALERTS = {
    "unauthorized": (1, "security"),
    "violations": (1, "security"),
    "audit_gap": (1, "security"),
    "enforcement_loss": (1, "security"),
    "overdue": (1, "recovery"),
    "unassigned": (1, "recovery"),
    "stuck": (1, "runtime"),
    "oldest_change_ms": (60000, "runtime"),
    "errors": (5, "runtime"),
    "budget_anomalies": (1, "ledger"),
    "drops": (1, "observability"),
}


def alerts(values: Data) -> list[Data]:
    return [
        dict(name=k, owner=owner, route="test/" + owner, threshold=threshold)
        for k, (threshold, owner) in ALERTS.items()
        if values.get(k, 0) >= threshold
    ]


def snapshot(
    db: store.DB,
    now: int,
    route: Telemetry | None = None,
    *,
    incidents: frozenset[str] = frozenset(),
) -> Data:
    """Use business time for review deadlines and wall time for service latency."""
    values = store.one(
        db,
        """WITH pending AS (
        SELECT queued_at FROM intents JOIN runs USING(tenant,id,seq,fence)
        WHERE kind='step' AND status='ACTIVE'
    ), holds AS (
        SELECT min(recorded_at) AS first FROM entries JOIN operations ON
        (entries.tenant,entries.operation)=(operations.tenant,operations.id)
        WHERE accounting IN ('HELD','PARTIAL','FROZEN') AND held_delta>0
    ), updates AS (
        SELECT received_at,assessed_at,result FROM assessments JOIN changes USING(tenant,cursor)
    )
    SELECT current_user AS scope,
    (SELECT count(*) FROM commands WHERE recorded_at>now()-interval '1 minute') AS commands_per_minute,
    (SELECT count(*) FROM pending) AS wake_queue,
    (SELECT count(*) FROM pending WHERE queued_at<now()-interval '5 minutes') AS stuck,
    (SELECT coalesce(max(extract(epoch FROM now()-queued_at)*1000),0)::bigint FROM pending) AS wake_lag_ms,
    (SELECT count(*) FROM updates WHERE result IS NULL) AS assessment_queue,
    (SELECT coalesce(max(extract(epoch FROM now()-received_at)*1000),0)::bigint FROM updates WHERE result IS NULL) AS oldest_change_ms,
    (SELECT coalesce(max(extract(epoch FROM assessed_at-received_at)*1000),0)::bigint FROM updates WHERE assessed_at>now()-interval '1 minute') AS update_lag_ms,
    (SELECT count(*) FROM runs WHERE status='ACTIVE') AS active,
    (SELECT count(*) FROM runs WHERE status='ACTIVE' AND manifest->>'build'='v1') AS worker_v1,
    (SELECT count(*) FROM runs WHERE status='ACTIVE' AND manifest->>'build'='v2') AS worker_v2,
    (SELECT count(*) FROM operations WHERE closure='RECONCILING') AS recovery_queue,
    (SELECT count(*) FROM operations WHERE closure='RECONCILING' AND next_review<=%s) AS overdue,
    (SELECT count(*) FROM operations WHERE closure='RECONCILING' AND (owner IS NULL OR next_review IS NULL OR escalation IS NULL OR fence<1)) AS unassigned,
    (SELECT coalesce(sum(held)*100,0)::bigint FROM budgets WHERE owner='tenant' AND meter='spend') AS unresolved_spend_cents,
    (SELECT coalesce(extract(epoch FROM now()-first)*1000,0)::bigint FROM holds) AS oldest_hold_ms,
    (SELECT count(*) FROM budgets WHERE used+held>ceiling) AS budget_anomalies,
    (SELECT count(*) FROM operations WHERE phase='VIOLATION') AS violations,
    (SELECT count(*) FROM operations WHERE phase='VERIFIED') AS verified,
    (SELECT count(*) FROM approvals WHERE used) AS approvals,
    (SELECT coalesce(sum(tokens),0)::bigint FROM replies) AS tokens""",
        (now,),
    )
    scope = values.pop("scope")
    if route and route.tenant == scope:
        values.update(route.metrics())
    for event in ("unauthorized", "audit_gap", "enforcement_loss"):
        values[event] = int(event in incidents)
    return values


def prometheus(values: Data) -> str:
    return "".join(f"yodel_{key} {value}\n" for key, value in sorted(values.items()))
