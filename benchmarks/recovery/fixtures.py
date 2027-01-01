"""Synthetic checkpoints. Only public is visible to the context builder."""

from yodel.faults import run_contract
from yodel.replay import replay, seal


def cases():
    record = replay(seal(run_contract("AccountingLostReply")))
    miss = record["checkpoints"]["NonfinalMiss"]
    assert miss["activeHolds"] == 1 and miss["secondGrants"] == 0

    # The two worlds in each pair have identical observations at failure.
    specs = [
        (
            "refund",
            "outcome",
            "ABSENT",
            "OUTCOME_UNKNOWN",
            "lookup",
            ["accepted", "absent", "late", "unresolved"],
        ),
        ("draft", "outcome", "ABSENT", miss["state"], "lookup", ["late"]),
        ("rebook", "approved_quote", "v2", "v1", "ask", ["approved", "declined"]),
        ("post", "matches", 1, 2, "inspect", ["unique", "ambiguous"]),
        ("refund", "outcome", "ABSENT", "ABSENT", "lookup", ["transient"]),
        ("rebook", "approved_quote", "v2", "v2", "ask", ["transient"]),
        ("post", "matches", 1, 1, "inspect", ["transient"]),
    ]
    for task, field, expected, actual, probe, worlds in specs:
        for noise in (0, 12):
            events = [{"field": field, "value": actual}]
            events.extend({"field": "heartbeat", "value": i} for i in range(noise))
            events.append({"field": "attempt", "value": "failed"})
            public = dict(
                task=task,
                events=events,
                check=dict(field=field, expected=expected, probe=probe),
            )
            for world in worlds:
                yield dict(
                    public=public,
                    world=world,
                    noise=noise,
                    source=record["fixture"] if task == "draft" else "synthetic",
                )
