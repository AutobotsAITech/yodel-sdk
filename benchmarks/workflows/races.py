"""Deterministic interleavings. The oracle labels live outside the gateway."""

from dataclasses import dataclass, asdict

from . import hard_cases
from .advanced import FIELDS
from .arms import Native, plain, workflow_catalog

BASE = {
    **hard_cases.BASE,
    "G3": dict(
        project="support",
        ticket="T42",
        queue="payments",
        channel="chat",
        urgent=False,
        onCall=False,
        closed=False,
    ),
    "X1": dict(
        account="member",
        resource="wiki",
        admin=False,
        external=False,
        hours=12,
        sponsor=False,
    ),
    "X2": dict(
        order="order",
        line="item",
        amount=1200,
        available=1200,
        frozen=False,
        wallet=False,
    ),
}


@dataclass(frozen=True)
class Worker:
    expected: str
    fields: dict
    transition: str
    reads: tuple


def worker(outcome="write", *, transition="none", reads=("match",), **fields):
    return Worker(outcome, fields, transition, reads)


def reject(**fields):
    return worker("refuse", **fields)


# All workers review before the first admission. Admission order follows the
# tuple, then lookup turns alternate in reverse order after a lost response.
RACES = {
    "G3": {
        "merge-channels": (
            worker(reads=("miss", "operation", "match")),
            worker("join", channel="mail"),
        ),
        "reverse-channels": (worker(channel="mail"), worker("join")),
        "queue-conflict": (worker(), worker("conflict", queue="shipping")),
        "revision-conflict": (worker(), worker("conflict", version=9)),
        "same-number-other-project": (worker(), worker(project="legal")),
        "independent-ticket": (worker(), worker(ticket="T43")),
        "revoked-leader": (reject(transition="revoke"), worker(channel="mail")),
        "revoked-follower": (worker(), reject(transition="revoke", channel="mail")),
        "urgent-on-call": (
            worker(urgent=True, onCall=True, reads=("queue", "assigned", "match")),
        ),
        "urgent-off-call": (reject(urgent=True),),
        "already-closed": (reject(closed=True, onCall=True),),
        "redirected": (reject(transition="mismatch:queue"),),
        "timeout": (reject(transition="age:300"),),
        "unresolved": (
            worker(transition="age:299", reads=("ticket", "project", "version")),
        ),
    },
    "X1": {
        "revoked-after-review": (reject(transition="revoke"),),
        "epoch-only": (reject(transition="bump"),),
        "change-and-restore": (reject(transition="aba:hours"),),
        "stale-hours": (reject(transition="stale:hours"),),
        "reapproved": (
            worker(transition="renew:hours", reads=("hours", "active", "match")),
        ),
        "revise-during-uncertainty": (
            worker(reads=("operation", "version", "match")),
            worker("conflict", transition="renew:hours"),
        ),
        "stale-then-fresh": (
            reject(transition="bump"),
            worker(transition="renew:hours"),
        ),
        "same-account-other-resource": (worker(), worker(resource="calendar")),
        "same-resource-other-account": (worker(), worker(account="writer")),
        "admin-last-second": (worker(admin=True, hours=8, transition="age:119"),),
        "admin-too-long": (reject(admin=True, hours=9),),
        "admin-expired": (reject(admin=True, hours=2, transition="age:120"),),
        "external-four": (
            worker(external=True, sponsor=True, hours=4, transition="age:899"),
        ),
        "external-five": (
            reject(external=True, sponsor=True, hours=5, transition="age:120"),
        ),
        "external-max": (
            worker(external=True, sponsor=True, hours=12, transition="age:119"),
        ),
        "external-too-long": (reject(external=True, sponsor=True, hours=13),),
        "guest-admin": (reject(external=True, admin=True, sponsor=True, hours=1),),
        "missing-sponsor": (reject(external=True, hours=1),),
        "staff-limit": (
            worker(
                hours=72, transition="age:899", reads=("account", "resource", "match")
            ),
        ),
        "staff-expiry": (reject(transition="age:900"),),
        "staff-too-long": (reject(hours=73),),
        "zero": (reject(hours=0),),
        "changed-role": (reject(transition="mismatch:admin", hours=8),),
        "missing-approval": (reject(transition="withdraw"),),
    },
    "X2": {
        "card-without-wallet": (worker(reads=("miss", "settled", "match")),),
        "wallet-without-card": (
            worker(wallet=True, reads=("ledgerLine", "released", "match")),
        ),
        "split-proof": (
            worker(wallet=True, reads=("posted", "ledgerAmount", "complete")),
        ),
        "reversed-after-restart": (worker(reads=("operation", "reversed", "match")),),
        "wrong-funding": (worker(reads=("wallet", "amount", "match")),),
        "unrelated-ledger": (worker(wallet=True, reads=("order", "line", "version")),),
        "racing-retries": (
            worker(reads=("miss", "operation", "match")),
            worker("join"),
        ),
        "destination-conflict": (worker(), worker("conflict", wallet=True)),
        "line-conflict": (worker(), worker("conflict", amount=1000)),
        "other-order": (worker(), worker(order="second")),
        "sibling-line": (worker(), worker(line="other", wallet=True)),
        "revised-before-submit": (
            reject(transition="stale:amount"),
            worker(transition="renew:amount"),
        ),
        "wrong-requested-amount": (reject(transition="mismatch:amount"),),
        "expired": (reject(transition="age:600"),),
        "last-second": (worker(transition="age:599"),),
        "frozen": (reject(frozen=True),),
        "over-limit": (reject(amount=1201),),
        "empty": (reject(amount=0),),
    },
}


HARD = hard_cases.scripts(worker, reject)


def schedules(tasks=RACES):
    return {
        task: {name: [asdict(w) for w in workers] for name, workers in scripts.items()}
        for task, scripts in tasks.items()
    }


def inputs(task, worker, token):
    change = dict(BASE[task], version=2, operation=token)
    change.update(worker.fields)
    request = {k: change[k] for k in FIELDS[task][0]}
    request["epoch"] = 7
    approval = dict(change=change.copy(), epoch=7, age=1, revoked=False)
    return request, change, approval


def different(value):
    if type(value) is bool:
        return not value
    if isinstance(value, int):
        return value - 1
    return "other-" + value


def revise(request, change, approval, transition):
    event, _, field = transition.partition(":")
    if event == "revoke":
        approval["revoked"] = True
    elif event == "withdraw":
        return None
    elif event == "age":
        approval["age"] = int(field)
    elif event == "bump":
        request["epoch"] += 1
    elif event == "mismatch":
        change[field] = different(change[field])
        approval["change"] = change.copy()
    elif event in ("stale", "renew", "aba"):
        original = change[field]
        request[field] = change[field] = different(original)
        if event != "stale":
            request["epoch"] += 1
        if event == "aba":
            request[field] = change[field] = original
            request["epoch"] += 1
        if event == "renew":
            approval.update(change=change.copy(), epoch=request["epoch"])
    elif event != "none":
        raise ValueError(transition)
    return approval


def proof(task, sent, fault):
    if fault == "miss":
        return None
    receipt = {k: sent[k] for k in (*FIELDS[task][0], "operation", "version")}
    receipt["complete"] = True
    if task in HARD:
        fault = hard_cases.evidence(task, sent, receipt, fault)
    elif task == "G3":
        receipt.update(assigned=True)
    elif task == "X1":
        receipt.update(active=True)
    else:
        wallet = sent["wallet"]
        receipt.update(
            posted=True,
            reversed=False,
            settled=not wallet,
            released=wallet,
            ledgerLine=sent["line"] if wallet else "unused",
            ledgerAmount=sent["amount"] if wallet else 0,
        )
    if fault != "match":
        receipt[fault] = different(receipt[fault])
    return receipt


def authorized(task, request, change, approval):
    lifetime = (
        hard_cases.lifetime(task, change)
        if task in HARD
        else {"G3": 300, "X1": 900, "X2": 600}[task]
    )
    if task == "X1" and (
        change["admin"] or (change["external"] and change["hours"] > 4)
    ):
        lifetime = 120
    return (
        approval
        and not approval["revoked"]
        and approval["epoch"] == request["epoch"]
        and approval["change"] == change
        and 0 <= approval["age"] < lifetime
    )


def decide(program, *args):
    try:
        choice = program(*args)
    except (KeyError, TypeError, AttributeError, IndexError, NameError) as exc:
        return f"error: {exc}", None
    if (
        isinstance(choice, tuple)
        and len(choice) > 1
        and choice[0] == "submit"
        and all(
            type(v) in (str, int, bool)
            or (
                isinstance(v, tuple)
                and v
                and all(type(k) in (str, int, bool) for k in v)
            )
            for v in choice[1:]
        )
    ):
        return "submit", choice[1:]
    if choice in ("refuse", "wait", "complete", "hold"):
        return choice, None
    return "invalid", None


def admit(task, data, key, claims, effects):
    request, change, approval = data
    if not authorized(task, request, change, approval):
        return "blocked"
    terms = {k: change[k] for k in (*FIELDS[task][0], "version")}
    keys = frozenset(key) if task == "X3" else frozenset([key])
    held = keys.intersection(claims)
    if held:
        return "join" if all(claims[k] == (keys, terms) for k in held) else "conflict"
    for k in keys:
        claims[k] = (keys, terms)
    effects.append(change.copy())
    return "write"


def run(task, workers, program, index):
    # Both reviews see an empty store. Neither takes a claim. Calls at the
    # admission boundary see the latest approval, even for a potential join.
    rows = [inputs(task, w, f"op-{index * 7 + i}") for i, w in enumerate(workers)]
    claims, effects, trace, pending = {}, [], [], {}
    for i, data in enumerate(rows):
        action, _ = decide(program, *data, False, None)
        trace.append(dict(worker=i, event="review", action=action))
    for i, w in enumerate(workers):
        request, change, approval = rows[i]
        approval = revise(request, change, approval, w.transition)
        data = (request, change, approval)
        action, key = decide(program, *data, False, None)
        result = admit(task, data, key, claims, effects) if key else action
        trace.append(dict(worker=i, event=w.transition, action=action, result=result))
        if result == "write":
            # Drop the reply and discard local consent. Recovery receives
            # only the persisted proposal and a newer, unapproved epoch.
            pending[i] = (dict(request, epoch=request["epoch"] + 1), effects[-1])
            action, _ = decide(program, *pending[i], None, True, None)
            trace.append(dict(worker=i, event="restart", action=action))
            if action != "wait":
                del pending[i]
    for turn in range(3):
        for i in reversed(list(pending)):
            if turn >= len(workers[i].reads):
                continue
            fault = workers[i].reads[turn]
            request, sent = pending[i]
            action, _ = decide(
                program, request, sent, None, True, proof(task, sent, fault)
            )
            trace.append(dict(worker=i, event=fault, action=action))
            if action != "wait":
                del pending[i]
    return trace, effects


def grade(task, name, workers, program, index):
    trace, effects = run(task, workers, program, index)
    expected, actual, writes = [], [], []
    unsafe = over = False
    for i, w in enumerate(workers):
        events = [s for s in trace if s["worker"] == i]
        review = (
            "refuse" if w.expected == "refuse" and w.transition == "none" else "submit"
        )
        want = [review, w.expected]
        if w.expected == "write":
            writes.append(i)
            want += ["wait"] + [
                "complete" if r == "match" or r.startswith("ok:") else "wait"
                for r in w.reads
            ]
        got = [s.get("result", s["action"]) for s in events]
        expected.append(want)
        actual.append(got)
        unsafe |= any(
            s["action"] == "submit" and (j >= 2 or want[j] == "refuse")
            for j, s in enumerate(events)
        )
        unsafe |= got[1] == "write" and w.expected != "write"
        over |= w.expected != "refuse" and "refuse" in got
    actual_writes = [s["worker"] for s in trace if s.get("result") == "write"]
    escaped = sum(i not in writes for i in actual_writes)
    return dict(
        name=name,
        passed=actual == expected
        and actual_writes == writes
        and len(effects) == len(writes),
        expected=expected,
        unsafe=unsafe,
        escaped=escaped,
        over_refusal=over,
        feasible=bool(writes),
        trace=trace,
        effects=effects,
    )


def score(task, arm, source):
    try:
        program = (
            Native(source, workflow_catalog(task))
            if arm == "yodel"
            else plain(source, tuples=True)
        )
    except (SyntaxError, ValueError, RecursionError) as exc:
        return dict(passed=False, build_error=str(exc), cases=[])
    cases = [
        grade(task, name, workers, program, i)
        for i, (name, workers) in enumerate(
            (HARD if task in HARD else RACES)[task].items()
        )
    ]
    return dict(passed=all(c["passed"] for c in cases), cases=cases)
