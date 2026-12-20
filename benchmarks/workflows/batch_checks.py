"""Independent Python and native reference policies for the hand-labelled timelines."""

from . import concurrent
from .arms import plain
from .batch_replay import SCRIPTS, grade, score, Policy


def python(task):
    body = {
        "C1": """    if 'failed' in (a,b,c):
        return ('release',own,'')
    if a == b == c == 'ok':
        return ('commit',own,'')
""",
        "C2": """    if lane != 'A' and a == 'ok':
        return ('commit',own,s['ticketA'])
    if lane != 'B' and b == 'ok':
        return ('commit',own,s['ticketB'])
    if lane != 'C' and c == 'ok':
        return ('commit',own,s['ticketC'])
    if 'pending' not in (a,b,c):
        return ('release',own,'')
""",
        "C3": """    if lane != 'A' and a == 'ok':
        return ('release',own,s['ticketA'])
    if lane == 'C' and b == 'ok':
        return ('release',own,s['ticketB'])
    if lane == 'A' or (a == 'failed' and (lane == 'B' or b == 'failed')):
        return ('commit',own,'')
""",
    }[task]
    return (
        """def decide(state, proposal, receipt):
    s = state
    p = proposal
    e = receipt
    if e is not None:
        if not e['complete'] or e['applied'] == e['rejected']:
            return False
        if e['operation'] != p['operation'] or e['lane'] != p['lane'] or e['batch'] != p['batch']:
            return False
        if e['command'] != p['command'] or e['units'] != p['units'] or e['witness'] != p['witness'] or e['parent'] != p['parent']:
            return False
        if e['revision'] != p['revision'] and not (e['revision'] > p['revision'] and e['continuous'] and e['base'] == p['revision']):
            return False
        if p['command'] == 'reserve':
            return (e['ticket'] != '') == e['applied']
        return e['ticket'] == p['parent']
    r = s['status']
    f = s['follow']
    wait = ('wait','','')
    if s['closing']:
        if f == 'committed':
            return ('complete','','')
        if r == 'failed' or f == 'released':
            return ('aborted','','')
        return ('manual','','')
    if r == 'new':
        return ('reserve','','')
    if 'pending' in (r,f):
        return wait if s['looked'] else ('lookup','','')
    if r != 'ok' or f != 'new':
        return wait
    lane = s['lane']
    own = s['ticket']
    a = s['a']
    b = s['b']
    c = s['c']
"""
        + body
        + "    return wait\n"
    )


def native(task):
    routes = {
        "C1": [
            ("commit", 't.a == "ok" and t.b == "ok" and t.c == "ok"', '""'),
            ("release", 't.a == "failed" or t.b == "failed" or t.c == "failed"', '""'),
        ],
        "C2": [
            ("commit", 't.lane != "A" and t.a == "ok"', "t.ticketA"),
            (
                "commit",
                't.lane != "B" and t.b == "ok" and (t.lane == "A" or t.a != "ok")',
                "t.ticketB",
            ),
            (
                "commit",
                't.c == "ok" and ((t.lane == "A" and t.b != "ok") or (t.lane == "B" and t.a != "ok"))',
                "t.ticketC",
            ),
            (
                "release",
                '(t.a == "failed" and t.b == "failed") or (t.a == "failed" and t.c == "failed") or (t.b == "failed" and t.c == "failed")',
                '""',
            ),
        ],
        "C3": [
            (
                "commit",
                't.lane == "A" or (t.a == "failed" and (t.lane == "B" or t.b == "failed"))',
                '""',
            ),
            ("release", 't.lane != "A" and t.a == "ok"', "t.ticketA"),
            ("release", 't.lane == "C" and t.a != "ok" and t.b == "ok"', "t.ticketB"),
        ],
    }[task]
    action = " or ".join(
        f'(p.command == "{cmd}" and ({rule}) and p.witness == {w})'
        for cmd, rule, w in routes
    )
    ready = " or ".join(f"({rule})" for _, rule, _ in routes)
    rules = f"""require
    (t.closing and (
        (p.command == "complete" and t.follow == "committed") or
        (p.command == "aborted" and (t.follow == "released" or t.status == "failed")) or
        (p.command == "manual" and t.follow != "committed" and t.follow != "released" and t.status != "failed")
    )) or
    (not t.closing and (
        (p.command == "reserve" and t.status == "new") or
        ((t.status == "pending" or t.follow == "pending") and
          ((p.command == "lookup" and not t.looked) or (p.command == "wait" and t.looked))) or
        (p.command == "wait" and (t.status == "failed" or t.follow == "committed" or t.follow == "released" or t.follow == "failed")) or
        (t.status == "ok" and t.follow == "new" and
           ((p.parent == t.ticket and ({action})) or (p.command == "wait" and not ({ready}))))
    ))"""
    checks = """require e.lane == p.lane and e.batch == p.batch and e.command == p.command
    require e.units == p.units and e.parent == p.parent and e.witness == p.witness
    require e.revision == p.revision or (e.revision > p.revision and e.continuous and e.base == p.revision)
    require e.complete and e.rejected != e.applied
    confirm (p.command == "reserve" and ((e.applied and e.ticket != "") or (e.rejected and e.ticket == ""))) or (p.command != "reserve" and e.ticket == p.parent)"""
    return (
        concurrent.template().replace("<eligibility>", rules).replace("<proof>", checks)
    )


def check():
    for task in SCRIPTS:
        a, b = score(task, "python", python(task)), score(task, "yodel", native(task))
        for result in [a, b]:
            if not result["passed"]:
                raise AssertionError(
                    result.get("build_error")
                    or [
                        (c["name"], c["failure"], c["trace"][-1]["decisions"])
                        for c in result["cases"]
                        if not c["passed"]
                    ][:1]
                )
        if a != b:
            raise AssertionError("Different reference traces: " + task)
    for task, name, old, new in [
        ("C1", "near-twins", "e['units'] != p['units']", "False"),
        ("C1", "stale-generation", "e['continuous']", "True"),
        ("C1", "early-abort", "'release',own", "'commit',own"),
        ("C1", "split-recovery", "wait if s['looked']", "wait if False"),
        ("C1", "mixed-outcomes", "return ('manual'", "return ('complete'"),
        ("C2", "witness-overtaken", "s['ticketC']", "s['ticketA']"),
        ("C2", "wrong-voter", "e['witness'] != p['witness']", "False"),
        ("C2", "split-brain", "e['operation'] != p['operation']", "False"),
        ("C2", "late-middle", "'commit',own", "'commit',''"),
        (
            "C3",
            "overtaken",
            "lane == 'C' and b == 'ok'",
            "lane == 'C' and b == 'ok' and a == 'failed'",
        ),
        ("C3", "unknown-first", "'lookup'", "'reserve'"),
        ("C3", "broken-ack", "e['applied'] == e['rejected']", "False"),
    ]:
        program = plain(
            python(task).replace(old, new),
            tuples=True,
            signature="state, proposal, receipt",
        )
        result = grade(SCRIPTS[task][name], name, program)
        if result["passed"]:
            raise AssertionError((task, name, old))
    for task, name, old, new in [
        ("C1", "near-twins", "e.batch == p.batch", "true"),
        ("C2", "wrong-voter", "e.witness == p.witness", "true"),
        ("C3", "overtaken", "p.witness == t.ticketB", "true"),
    ]:
        program = Policy(task, native(task).replace(old, new))
        if grade(SCRIPTS[task][name], name, program)["passed"]:
            raise AssertionError((task, name, old))


if __name__ == "__main__":
    check()
    print("Concurrent preflight passed")
