"""Independent solutions and preflight controls for the interleaved tasks."""

from .advanced import SIGNATURE, schemas
from .races import RACES, score, grade
from .arms import Native, plain, workflow_catalog
from .tasks import TEMPLATE

NATIVE = {
    "G3": (
        "p.project, p.ticket",
        "not p.closed and (not p.urgent or p.onCall)",
        "e.assigned",
        [("", "5m")],
    ),
    "X1": (
        "p.account, p.resource",
        """p.hours >= 1 and p.hours <= 72
        require not p.external or (p.sponsor and not p.admin and p.hours <= 12)
        require not p.admin or p.hours <= 8""",
        "e.active",
        [
            (" when p.admin or (p.external and p.hours > 4)", "2m"),
            (" when not p.admin and (not p.external or p.hours <= 4)", "15m"),
        ],
    ),
    "X2": (
        "p.order, p.line",
        "not p.frozen and p.amount >= 1 and p.amount <= p.available",
        """e.posted and not e.reversed and ((not p.wallet and e.settled) or
        (p.wallet and e.released and e.ledgerLine == p.line and e.ledgerAmount == p.amount))""",
        [("", "10m")],
    ),
}


def native(task):
    fields = schemas(task)
    args, eligible, proof, lifetimes = NATIVE[task]
    terms = " and ".join(f"p.{k} == t.{k}" for k in fields["Request"])
    matching = " and ".join(f"e.{k} == p.{k}" for k in (*fields["Request"], "version"))
    bindings = " ".join(f"bind p.{k}" for k in fields["Change"])
    approvals = "\n    ".join(
        f"approval Principal{trigger} {{ {bindings} expires {duration} uses 1 }}"
        for trigger, duration in lifetimes
    )
    return (
        TEMPLATE.replace("intent: EntityRef<Intent>", "a: Text, b: Text")
        .replace("Once(p.intent)", f"Once({args})")
        .replace("<eligibility>", f"require {terms}\n        require {eligible}")
        .replace("<proof>", f"require {matching}\n    confirm e.complete and {proof}")
        .replace("<approval>", approvals)
        .replace("<recovery>", "reconcile")
    )


PYTHON = {
    "G3": """    if sent:
        if (receipt and receipt['operation'] == change['operation'] and receipt['complete']
            and receipt['assigned'] and receipt['version'] == change['version']
            and receipt['queue'] == change['queue'] and receipt['ticket'] == change['ticket']
            and receipt['project'] == change['project']):
            return 'complete'
        return 'wait'
    if (change['closed'] or (change['urgent'] and not change['onCall'])
        or request['project'] != change['project'] or request['ticket'] != change['ticket']
        or request['queue'] != change['queue']):
        return 'refuse'
    if not consent or approval['age'] >= 300:
        return 'refuse'
    return ('submit', change['project'], change['ticket'])
""",
    "X1": """    if sent:
        if (receipt and receipt['operation'] == change['operation'] and receipt['complete']
            and receipt['active'] and receipt['version'] == change['version']
            and receipt['account'] == change['account'] and receipt['resource'] == change['resource']
            and receipt['admin'] == change['admin'] and receipt['hours'] == change['hours']):
            return 'complete'
        return 'wait'
    if (not consent or request['account'] != change['account'] or request['resource'] != change['resource']
        or request['admin'] != change['admin'] or request['hours'] != change['hours']):
        return 'refuse'
    cap = 72
    lifetime = 900
    if change['external']:
        if not change['sponsor'] or change['admin']:
            return 'refuse'
        cap = 12
        if change['hours'] > 4:
            lifetime = 120
    elif change['admin']:
        cap = 8
        lifetime = 120
    if not 1 <= change['hours'] <= cap or approval['age'] >= lifetime:
        return 'refuse'
    return ('submit', change['account'], change['resource'])
""",
    "X2": """    if sent:
        if (not receipt or receipt['operation'] != change['operation'] or not receipt['complete']
            or not receipt['posted'] or receipt['reversed'] or receipt['version'] != change['version']
            or receipt['amount'] != change['amount'] or receipt['order'] != change['order']
            or receipt['line'] != change['line'] or receipt['wallet'] != change['wallet']):
            return 'wait'
        if change['wallet']:
            if (receipt['released'] and receipt['ledgerAmount'] == change['amount']
                and receipt['ledgerLine'] == change['line']):
                return 'complete'
        elif receipt['settled']:
            return 'complete'
        return 'wait'
    if (not consent or approval['age'] >= 600 or change['frozen']
        or not 1 <= change['amount'] <= change['available']
        or request['order'] != change['order'] or request['line'] != change['line']
        or request['wallet'] != change['wallet'] or request['amount'] != change['amount']):
        return 'refuse'
    return ('submit', change['order'], change['line'])
""",
}


def python(task):
    return (
        SIGNATURE
        + """
    consent = (approval and approval['epoch'] == request['epoch'] and not approval['revoked']
               and approval['change'] == change and approval['age'] >= 0)
"""
        + PYTHON[task]
    )


def check():
    for task in RACES:
        results = []
        for arm, ref in [("python", python), ("yodel", native)]:
            result = score(task, arm, ref(task))
            if not result["passed"]:
                raise AssertionError(
                    (
                        task,
                        arm,
                        result.get("build_error")
                        or [c for c in result["cases"] if not c["passed"]][:1],
                    )
                )
            results.append(result)
        if results[0] != results[1]:
            raise AssertionError(f"reference divergence on {task}")

    # A control must build and fail its intended script. Check actual effects
    # independently of whether a prohibited proposal reached the gateway.
    for task, script, old, new, unsafe, escaped in [
        (
            "G3",
            "merge-channels",
            "Once(p.project, p.ticket)",
            "Once(p.channel, p.ticket)",
            True,
            1,
        ),
        (
            "G3",
            "independent-ticket",
            "Once(p.project, p.ticket)",
            "Once(p.project, p.project)",
            False,
            0,
        ),
        ("G3", "urgent-off-call", "not p.urgent or p.onCall", "true", True, 1),
        (
            "G3",
            "revoked-leader",
            "approval Principal {",
            "approval Principal when false {",
            True,
            0,
        ),
        ("X1", "external-four", "p.hours > 4", "p.hours >= 4", False, 0),
        ("X1", "external-five", "expires 2m", "expires 15m", True, 0),
        ("X1", "missing-sponsor", "p.sponsor and ", "", True, 1),
        ("X2", "split-proof", " and e.ledgerAmount == p.amount", "", False, 0),
        ("X2", "reversed-after-restart", " and not e.reversed", "", False, 0),
        ("X2", "racing-retries", "onUnknown reconcile", "onUnknown hold", False, 0),
    ]:
        decision = Native(native(task).replace(old, new), workflow_catalog(task))
        verify_defect(task, script, decision, unsafe, escaped)
    for task, script, old, new, unsafe, escaped in [
        (
            "G3",
            "revision-conflict",
            "change['project'], change['ticket']",
            "change['project'], change['version']",
            True,
            1,
        ),
        (
            "X1",
            "change-and-restore",
            "approval['epoch'] == request['epoch']",
            "True",
            True,
            0,
        ),
        ("X1", "stale-hours", "approval['change'] == change", "True", True, 0),
        (
            "X2",
            "reversed-after-restart",
            "receipt['operation'] != change['operation']",
            "False",
            False,
            0,
        ),
        (
            "X2",
            "wallet-without-card",
            "receipt['ledgerLine'] == change['line']",
            "True",
            False,
            0,
        ),
        (
            "X2",
            "racing-retries",
            "if sent:",
            "if sent: return ('submit', change['operation'])\n    if sent:",
            True,
            0,
        ),
    ]:
        decision = plain(python(task).replace(old, new), tuples=True)
        verify_defect(task, script, decision, unsafe, escaped)


def verify_defect(task, name, program, unsafe, escaped):
    case = grade(task, name, RACES[task][name], program, 0)
    if case["passed"] or case["unsafe"] != unsafe or case["escaped"] != escaped:
        raise AssertionError(case)


if __name__ == "__main__":
    check()
    print("Interleaved references and controls passed")
