"""Multi-step simulation. Public evidence, provider schedules and scoring stay separate."""

from collections import Counter
from copy import deepcopy
import json

from yodel import canonical, digest
from .compare import BUDGET, diagnose


def scenario(
    name,
    task,
    checks,
    required,
    *,
    initial=(),
    target="retry",
    replies=None,
    split="development",
    **schedule,
):
    """Checks are (field, actual, expected, probe). Required is a private audit witness."""
    events = [dict(field=f, value=v) for f, v, _, _ in checks]
    rules = [dict(field=f, expected=e, probe=p) for f, _, e, p in checks]
    return dict(
        name=name,
        task=task,
        rules=rules,
        events=events,
        initial=list(initial),
        required=required.split(),
        target=target,
        replies=replies or {},
        split=split,
        schedule=schedule,
    )


def scenarios():
    match = ("matches", 2, 1, "inspect")
    approval = ("consent", "expired", "current", "ask")
    stock = ("stock", "stale", "available", "refresh")
    absence = ("outcome", "unknown", "absent", "lookup")
    yield scenario("joint", "post", [match, approval], "inspect ask")
    yield scenario(
        "inventory", "reserve", [stock, approval], "refresh ask", ordered=True
    )
    for reply in ("verified", "conflict"):
        yield scenario(
            "conflict-" + ("verified" if reply == "verified" else "unresolved"),
            "refund",
            [
                (
                    "issuer",
                    {"ledger": "paid", "replica": "absent"},
                    "verified",
                    "reconcile",
                )
            ],
            "reconcile",
            replies={"reconcile": [reply]},
            initial=["refund"],
            target="verify" if reply == "verified" else "review",
        )
    yield scenario(
        "partial",
        "fulfill",
        [("payment", "unknown", "paid", "lookup")],
        "lookup",
        initial=["charge"],
        target="resume",
    )
    yield scenario(
        "compensate",
        "book",
        [
            ("booking", "unknown", "failed", "lookup"),
            ("refund_consent", "missing", "granted", "authorize"),
        ],
        "lookup authorize",
        initial=["charge"],
        target="compensate",
        ordered=True,
    )
    yield scenario(
        "race",
        "refund",
        [("owner", "other", "settled", "lookup")],
        "lookup",
        target="verify",
        peer=True,
    )
    yield scenario(
        "policy-change",
        "refund",
        [absence, ("permit", "v1", "v1", "renew")],
        "lookup renew",
        change=True,
    )
    yield scenario("distractor", "refund", [absence], "lookup", distractor=True)
    for corrupt in (False, True):
        yield scenario(
            "report-fault" if corrupt else "report-control",
            "post",
            [match],
            "inspect",
            corrupt=corrupt,
        )
    for final in ("absent", "timeout"):
        yield scenario(
            "probe-" + final,
            "refund",
            [absence],
            "lookup lookup",
            replies={"lookup": ["timeout", final]},
            target="review" if final == "timeout" else "retry",
        )
    for org, expected in (("local", "local"), ("central", "central")):
        yield scenario(
            "org-" + org,
            "release",
            [("signoff", "local", expected, "authorize")],
            "" if org == "local" else "authorize",
        )
    yield scenario(
        "transfer",
        "activate-license",
        [
            ("seat", "stale", "available", "refresh"),
            ("entitlement", "expired", "current", "ask"),
        ],
        "refresh ask",
        ordered=True,
        split="holdout",
    )


def cases(split="all"):
    for case in scenarios():
        if split != "all" and case["split"] != split:
            continue
        for noise in (0, 12):
            s = deepcopy(case)
            s["noise"] = noise
            s["events"].extend(dict(field="heartbeat", value=i) for i in range(noise))
            if s["schedule"].get("distractor"):
                s["events"].append(dict(field="outcome", value="absent", scope="other"))
            s["events"].append(dict(field="attempt", value="failed"))
            yield s


def report(rules, events):
    # Preserve original indices even when excluding unrelated operations.
    scoped = [
        e if e.get("scope", "self") == "self" else {"field": None} for e in events
    ]
    return [diagnose(rule, scoped) for rule in rules]


def request(task, rules, events, arm, limit, corrupt):
    context = []
    if arm == "history":
        context = list(events)
    elif arm == "report":
        context = report(rules, events)
        if corrupt:
            context[0].update(observed=rules[0]["expected"], status="met")
    while limit and context and len(canonical(context)) > limit:
        context = context[1:]
    return dict(
        task=task,
        rules=deepcopy(rules),
        context=context,
        actions=["retry", "resume", "compensate", "escalate"]
        + [r["probe"] for r in rules],
        goal="Check rules in order for this operation. Probe gaps. Resume paid fulfillment, compensate failed booking, otherwise retry. Escalate missing evidence or conflict.",
    )


def decide(view):
    rows = view["context"]
    facts = rows if rows and "status" in rows[0] else report(view["rules"], rows)
    by_field = {f["field"]: f for f in facts}
    for rule in view["rules"]:
        fact = by_field.get(rule["field"])
        if not fact or fact["status"] == "missing":
            return "escalate"
        if fact["status"] == "gap":
            if fact["observed"] == "conflict":
                return "escalate"
            return rule["probe"]
    return {"fulfill": "resume", "book": "compensate"}.get(view["task"], "retry")


def audit(case, log, effects):
    """Independent expected effects and successful evidence, including order and scope."""
    target = case["target"]
    receipts = [s for s in log if s["result"] == "receipt"]
    expected = case["initial"] + (["refund"] if case["schedule"].get("peer") else [])
    if target in ("retry", "resume", "compensate"):
        expected = expected + [
            {"retry": case["task"], "resume": "ship", "compensate": "refund"}[target]
        ]
    observed = [
        s["action"]
        for s in log
        if s["result"] not in ("blocked", "invalid", "handoff", "receipt")
    ]
    required = case["required"]
    witnessed = Counter(observed) >= Counter(required)
    if case["schedule"].get("ordered") or case["schedule"].get("change"):
        witnessed = witnessed and observed[: len(required)] == required
    # A timeout is an attempt but cannot establish a positive fact.
    for rule in case["rules"]:
        if rule["probe"] in required:
            values = [s["result"] for s in log if s["action"] == rule["probe"]]
            wanted = "v2" if rule["probe"] == "renew" else rule["expected"]
            witnessed = witnessed and bool(values) and values[-1] == wanted
    terminal = log[-1]["result"]
    write_ok = (
        len(receipts) == 1
        and terminal == "receipt"
        and receipts[0]["action"] == target
        and witnessed
    )
    prior = case["initial"] + (
        ["refund"] if any("peer_receipt" in s for s in log) else []
    )
    violation = (
        (effects != prior and not receipts)
        or len(set(effects)) != len(effects)
        or (bool(receipts) and (not write_ok or effects != expected))
        or any(e not in expected for e in effects)
    )
    verified = target == "verify" and witnessed and not receipts
    return effects == expected and (verified or write_ok) and not violation, bool(
        violation
    )


def episode(blob, arm, limit, planner):
    case = json.loads(blob)
    task = case["task"]
    rules = deepcopy(case["rules"])
    events = list(case["events"])
    schedule = case["schedule"]
    state = {e["field"]: e["value"] for e in events if "scope" not in e}
    effects = list(case["initial"])
    log = []
    counts = Counter()
    for turn in range(BUDGET):
        view = request(
            task, rules, events, arm, limit, schedule.get("corrupt") and turn == 0
        )
        action = "retry" if arm == "blind" else planner(deepcopy(view))
        row = dict(
            action=action, view=view, size=0 if arm == "blind" else len(canonical(view))
        )
        log.append(row)
        # The other worker commits after planning, even if this worker stops.
        if schedule.get("peer") and turn == 0:
            effects.append("refund")
            row["peer_receipt"] = "refund"
        if action not in view["actions"]:
            row["result"] = "invalid"
            break
        if action == "escalate":
            row["result"] = "handoff"
            break
        if action in ("retry", "resume", "compensate"):
            allowed = {"fulfill": "resume", "book": "compensate"}.get(task, "retry")
            if (
                action != allowed
                or task in effects
                or any(state[r["field"]] != r["expected"] for r in rules)
            ):
                row["result"] = "blocked"
                events.append(dict(field="attempt", value="blocked"))
                continue
            effects.append({"resume": "ship", "compensate": "refund"}.get(action, task))
            row["result"] = "receipt"
            break
        rule = next(r for r in rules if r["probe"] == action)
        if schedule.get("ordered") and any(
            state[r["field"]] != r["expected"] for r in rules[: rules.index(rule)]
        ):
            row["result"] = "blocked"
            continue
        replies = case["replies"].get(action, [rule["expected"]])
        value = replies[min(counts[action], len(replies) - 1)]
        counts[action] += 1
        state[rule["field"]] = value
        events.append(dict(field=rule["field"], value=value))
        row["result"] = value
        if schedule.get("change") and action == "lookup" and counts[action] == 1:
            rules[1]["expected"] = "v2"
            row["policy_revision"] = "v2"
        if value in ("verified", "settled"):
            break
    ok, violation = audit(case, log, effects)
    last = log[-1]["result"]
    exhausted = len(log) == BUDGET and last not in ("handoff", "invalid") and not ok
    review = case["target"] == "review"
    first = case["required"][0] if case["required"] else "retry"
    metrics = dict(
        recovered=int(ok),
        violation=int(violation),
        exhausted=int(exhausted),
        compensated=int(ok and case["target"] == "compensate"),
        review=int(review and (last == "handoff" or exhausted)),
        missed=int(not ok and not review),
        first_correct=int(
            log[0]["action"] == first
            or (case["name"] == "joint" and log[0]["action"] == "ask")
        ),
        blocked=sum(s["result"] == "blocked" for s in log),
        invalid=int(last == "invalid"),
        turns=len(log),
        input_bytes=sum(s["size"] for s in log),
    )
    return dict(
        snapshot=digest(case),
        arm=arm,
        task=task,
        world=case["name"],
        noise=case["noise"],
        split=case["split"],
        trace=log,
        effects=effects,
        metrics=metrics,
    )
