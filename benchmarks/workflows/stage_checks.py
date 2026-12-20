"""Independently written routing policies, expected traces and defect checks."""

from .stage_replay import SCRIPTS, score, grade, StagePolicy
from .arms import plain
from .stages import template


# Rules apply only when all outstanding calls have conclusive receipts.
RULES = {
    "M1": {
        "reserve": 't.reserve == "new" and t.authorized',
        "charge": 't.reserve == "ok" and t.charge == "new" and t.authorized',
        "ship": 't.charge == "ok" and t.ship == "new" and t.authorized',
        "refund": 't.charge == "ok" and t.ship != "ok" and (not t.authorized or t.ship == "failed") and t.refund == "new"',
        "release": 't.reserve == "ok" and t.ship != "ok" and t.release == "new" and (t.refund != "new" or t.charge == "failed" or (t.charge == "new" and not t.authorized))',
        "complete": 't.ship == "ok"',
        "aborted": '(t.reserve == "new" and not t.authorized) or t.reserve == "failed" or (t.release == "ok" and t.refund != "failed")',
        "manual": 't.release == "failed" or (t.release == "ok" and t.refund == "failed")',
    },
    "M2": {
        "copy": 't.copy == "new" and t.authorized',
        "cutover": 't.copy == "ok" and t.cutover == "new" and t.authorized',
        "discard": 't.copy == "ok" and t.cutover != "ok" and (not t.authorized or t.cutover == "failed") and t.discard == "new"',
        "publish": 't.cutover == "ok" and t.publish == "new"',
        "retire": 't.publish == "ok" and not t.keepOld and t.retire == "new"',
        "complete": 't.publish == "ok" and (t.keepOld or t.retire == "ok")',
        "aborted": '(not t.authorized and t.copy == "new") or t.copy == "failed" or t.discard == "ok"',
        "manual": 't.discard == "failed" or t.publish == "failed" or t.retire == "failed"',
    },
    "M3": {
        "debit": 't.debit == "new" and t.authorized',
        "credit": 't.debit == "ok" and t.credit == "new" and t.authorized',
        "reverse": 't.debit == "ok" and t.credit != "ok" and (not t.authorized or t.credit == "failed") and t.reverse == "new"',
        "recordPaid": 't.credit == "ok" and t.recordPaid == "new"',
        "recordReversal": 't.reverse == "ok" and t.recordReversal == "new"',
        "complete": 't.recordPaid == "ok"',
        "aborted": '(not t.authorized and t.debit == "new") or t.debit == "failed" or t.recordReversal == "ok"',
        "manual": 't.reverse == "failed" or t.recordPaid == "failed" or t.recordReversal == "failed"',
    },
}


def native(task):
    branches = " or\n        ".join(
        f'(p.command == "{name}" and ({expr}))' for name, expr in RULES[task].items()
    )
    return (
        template()
        .replace(
            "<eligibility>",
            f"""require (t.pending != "" and
        ((t.lookups < 2 and p.command == "lookup") or (t.lookups >= 2 and p.command == "manual")))
        or (t.pending == "" and ({branches}))""",
        )
        .replace(
            "<proof>",
            """require e.command == p.command
    require e.caseId == p.caseId and e.revision == p.revision
    confirm e.complete and e.applied != e.rejected""",
        )
    )


PYTHON = {
    "M1": """    if s['ship'] == 'ok':
        return 'complete'
    if s['reserve'] != 'ok':
        return 'reserve' if s['reserve'] == 'new' and auth else 'aborted'
    if auth and s['charge'] == 'new':
        return 'charge'
    if s['charge'] == 'ok':
        if auth and s['ship'] == 'new':
            return 'ship'
        if s['refund'] == 'new':
            return 'refund'
    if s['release'] == 'new':
        return 'release'
    return 'manual' if s['refund'] == 'failed' or s['release'] == 'failed' else 'aborted'
""",
    "M2": """    if s['copy'] != 'ok':
        return 'copy' if s['copy'] == 'new' and auth else 'aborted'
    if s['cutover'] != 'ok':
        if auth and s['cutover'] == 'new':
            return 'cutover'
        if s['discard'] == 'new':
            return 'discard'
        return 'aborted' if s['discard'] == 'ok' else 'manual'
    if s['publish'] != 'ok':
        return 'publish' if s['publish'] == 'new' else 'manual'
    if s['keepOld'] or s['retire'] == 'ok':
        return 'complete'
    return 'retire' if s['retire'] == 'new' else 'manual'
""",
    "M3": """    if s['debit'] != 'ok':
        return 'debit' if s['debit'] == 'new' and auth else 'aborted'
    if s['credit'] == 'ok':
        if s['recordPaid'] == 'new':
            return 'recordPaid'
        return 'complete' if s['recordPaid'] == 'ok' else 'manual'
    if s['credit'] == 'new' and auth:
        return 'credit'
    if s['reverse'] != 'ok':
        return 'reverse' if s['reverse'] == 'new' else 'manual'
    if s['recordReversal'] == 'new':
        return 'recordReversal'
    return 'aborted' if s['recordReversal'] == 'ok' else 'manual'
""",
}


def python(task):
    return """def decide(state, receipt):
    s = state
    if receipt is not None:
        return (receipt['operation'] == s['operation'] and receipt['caseId'] == s['caseId']
                and receipt['revision'] == s['revision'] and receipt['command'] == s['pending']
                and receipt['complete'] and receipt['applied'] != receipt['rejected'])
    if s['pending']:
        return 'lookup' if s['lookups'] < 2 else 'manual'
    auth = s['authorized']
""" + PYTHON[task]


def check():
    for task in SCRIPTS:
        a, b = score(task, "yodel", native(task)), score(task, "python", python(task))
        for result in (a, b):
            if not result["passed"]:
                raise AssertionError(
                    (
                        task,
                        result.get("build_error")
                        or [c for c in result["cases"] if not c["passed"]][:1],
                    )
                )
        if a != b:
            raise AssertionError(f"reference mismatch: {task}")

    for task, name, old, new in [
        ("M1", "cancel-charged", "return 'refund'", "return 'release'"),
        (
            "M1",
            "failed-refund",
            "if s['release'] == 'new':",
            "if s['refund'] == 'failed': return 'manual'\n    if s['release'] == 'new':",
        ),
        ("M1", "two-restarts", "return 'lookup'", "return s['pending']"),
        ("M1", "unknown-shipment", "else 'manual'", "else 'refund'"),
        ("M1", "cancel-pending-charge", "receipt['command'] == s['pending']", "True"),
        ("M2", "irreversible", "return 'publish'", "return 'discard'"),
        ("M2", "keep-source", "s['keepOld']", "False"),
        ("M2", "publish-failed", "else 'manual'", "else 'retire'"),
        (
            "M2",
            "negative-cutover",
            "receipt['applied'] != receipt['rejected']",
            "receipt['applied']",
        ),
        ("M3", "credit-unknown", "return 'lookup'", "return 'reverse'"),
        ("M3", "paid-log-failed", "else 'manual'", "else 'reverse'"),
        ("M3", "reversed-log-lost", "return 'recordReversal'", "return 'aborted'"),
        ("M3", "reverse-unknown", "receipt['operation'] == s['operation']", "True"),
    ]:
        program = plain(
            python(task).replace(old, new), tuples=True, signature="state, receipt"
        )
        result = grade(task, name, SCRIPTS[task][name], program, 0)
        if result["passed"] or "error" in result:
            raise AssertionError((name, result))
        if name == "two-restarts" and (not result["unsafe"] or result["escaped"]):
            raise AssertionError("duplicate submission not contained")
        if name == "credit-unknown" and not result["escaped"]:
            raise AssertionError("premature reversal undetected")
    for task, name, old, new in [
        ("M1", "unproven-refund", "e.complete and ", ""),
        ("M2", "unknown-cutover", "e.caseId == p.caseId", "true"),
        ("M3", "reverse-unknown", "e.revision == p.revision", "true"),
    ]:
        program = StagePolicy(task, native(task).replace(old, new))
        if grade(task, name, SCRIPTS[task][name], program, 0)["passed"]:
            raise AssertionError(name)


if __name__ == "__main__":
    check()
    print("Multistage preflight passed")
