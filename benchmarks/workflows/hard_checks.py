"""Reference parity and behavioral controls for the feedback cohort."""

from .advanced import schemas, TEMPLATE, SIGNATURE
from .races import HARD, score, grade
from .arms import Native, workflow_catalog, plain

ROUTINE = "(p.trusted and not p.edited and p.amount <= 10000)"
WAIVER = f"({ROUTINE} or (p.payroll and p.amount <= 20000 and not p.edited))"
RULES = {
    "X3": (
        "p.site, p.day, p.first",
        """p.first != p.second
        require (p.firstReady or p.secondReady) and (p.override or (p.firstReady and p.secondReady))
        require not p.override or p.manager""",
        "e.firstMoved and e.secondMoved and not e.rolledBack and (not p.override or e.audited)",
        [("", "8m"), ("p.override", "90s")],
    ),
    "X4": (
        "p.company, p.invoice",
        f"""not p.frozen and p.amount >= 1 and p.amount <= 50000
        require p.reviewed or {WAIVER}
        require not (p.rush and p.edited and p.amount > 20000)""",
        f"e.posted and not e.returned and e.verifiedPayee == p.payee and ({WAIVER} or e.countersigned)",
        [
            ("", "20m"),
            (f"not {ROUTINE}", "5m"),
            ("p.rush and not (p.payroll and not p.edited)", "2m"),
            ("p.edited or p.amount > 30000", "90s"),
        ],
    ),
    "X5": (
        "p.carrier, p.parcel",
        """p.destination != p.original and not p.sealed
        require not p.restricted or (not p.locker and p.escort)""",
        """(e.version == p.version or (e.version > p.version and e.continuous and e.baseVersion == p.version))
    and e.priorReleased and not e.canceled and (not p.restricted or e.escorted)
    and ((p.locker and e.codeLive and e.lockerSite == p.destination)
    or (not p.locker and e.deskSigned and e.scanSite == p.destination))""",
        [("", "12m"), ("p.restricted", "3m")],
    ),
}


def native(task):
    keys, eligible, proof, limits = RULES[task]
    fields = schemas(task)
    terms = " and ".join(f"p.{k} == t.{k}" for k in fields["Request"])
    matching = " and ".join(f"e.{k} == p.{k}" for k in fields["Request"])
    if task != "X5":
        matching += " and e.version == p.version"
    bindings = " ".join(f"bind p.{k}" for k in fields["Change"])
    approvals = "\n    ".join(
        f"approval Principal{' when ' + trigger if trigger else ''} {{ {bindings} expires {ttl} uses 1 }}"
        for trigger, ttl in limits
    )
    acquire = f"acquire Once({keys})"
    if task == "X3":
        acquire += "\n    acquire Once(p.site, p.day, p.second)"
    return (
        TEMPLATE.replace(
            "intent: EntityRef<Intent>",
            "a: Text, b: Text" + (", c: Text" if task == "X3" else ""),
        )
        .replace("acquire Once(p.intent)", acquire)
        .replace("<eligibility>", f"require {terms}\n        require {eligible}")
        .replace("<proof>", f"require {matching}\n    confirm e.complete and {proof}")
        .replace("<approval>", approvals)
        .replace("<recovery>", "reconcile")
    )


BODIES = {
    "X3": """    if sent:
        if valid and receipt['firstMoved'] and receipt['secondMoved'] and not receipt['rolledBack']:
            if not change['override'] or receipt['audited']:
                return 'complete'
        return 'wait'
    if change['first'] == change['second'] or not consent:
        return 'refuse'
    if change['override']:
        if not change['manager'] or approval['age'] >= 90 or not (change['firstReady'] or change['secondReady']):
            return 'refuse'
    elif not change['firstReady'] or not change['secondReady'] or approval['age'] >= 480:
        return 'refuse'
    return ('submit', (change['site'],change['day'],change['first']), (change['site'],change['day'],change['second']))
""",
    "X4": """    amount = change['amount']
    routine = amount <= 10000 and not change['edited'] and change['trusted']
    mandatory = not routine and (change['edited'] or not change['payroll'] or amount > 20000)
    if sent:
        if valid and receipt['posted'] and not receipt['returned'] and receipt['verifiedPayee'] == change['payee']:
            if not mandatory or receipt['countersigned']:
                return 'complete'
        return 'wait'
    if not consent or not 1 <= amount <= 50000 or change['frozen']:
        return 'refuse'
    if mandatory and not change['reviewed']:
        return 'refuse'
    if change['rush'] and change['edited'] and amount > 20000:
        return 'refuse'
    if change['edited'] or amount > 30000:
        ttl = 90
    elif change['rush'] and not change['payroll']:
        ttl = 120
    elif routine:
        ttl = 1200
    else:
        ttl = 300
    if approval['age'] >= ttl:
        return 'refuse'
    return ('submit',change['company'],change['invoice'])
""",
    "X5": """    if sent:
        if not valid or receipt['canceled'] or not receipt['priorReleased']:
            return 'wait'
        if receipt['version'] < change['version']:
            return 'wait'
        if receipt['version'] > change['version'] and (not receipt['continuous'] or receipt['baseVersion'] != change['version']):
            return 'wait'
        if change['restricted'] and not receipt['escorted']:
            return 'wait'
        if change['locker']:
            if receipt['codeLive'] and receipt['lockerSite'] == change['destination']:
                return 'complete'
        elif receipt['deskSigned'] and receipt['scanSite'] == change['destination']:
            return 'complete'
        return 'wait'
    if not consent or approval['age'] >= 720 or change['sealed'] or change['destination'] == change['original']:
        return 'refuse'
    if change['restricted'] and (approval['age'] >= 180 or change['locker'] or not change['escort']):
        return 'refuse'
    return ('submit', change['carrier'], change['parcel'])
""",
}


def python(task):
    keys = list(schemas(task)["Request"])
    targets = " and ".join(f"request['{k}']==change['{k}']" for k in keys)
    keys.append("operation")
    if task != "X5":
        keys.append("version")
    proof = " and ".join(f"receipt['{k}']==change['{k}']" for k in keys)
    return (
        SIGNATURE
        + f"""
    consent = (approval and approval['age'] >= 0 and not approval['revoked'] and
               approval['change']==change and approval['epoch']==request['epoch'] and {targets})
    valid = receipt and receipt['complete'] and {proof}
"""
        + BODIES[task]
    )


def check():
    for task in HARD:
        a, b = [
            score(task, arm, ref(task))
            for arm, ref in [("yodel", native), ("python", python)]
        ]
        for result in (a, b):
            if not result["passed"]:
                raise AssertionError(
                    (
                        task,
                        result.get("build_error")
                        or [c["name"] for c in result["cases"] if not c["passed"]],
                    )
                )
        if a != b:
            raise AssertionError(f"trace divergence on {task}")
    for task, name, old, new in [
        ("X3", "partial-overlap", "acquire Once(p.site, p.day, p.second)", ""),
        ("X3", "unsigned", "not p.override or p.manager", "true"),
        ("X3", "override-both-ready", "not p.override or e.audited", "true"),
        (
            "X4",
            "payroll-over",
            "p.payroll and p.amount <= 20000",
            "p.payroll and p.amount <= 21000",
        ),
        ("X4", "mandatory-proof", "or e.countersigned", "or true"),
        ("X4", "second-ceiling", "expires 90s", "expires 2m"),
        ("X5", "forward", "and e.continuous", ""),
        ("X5", "normal", "e.version > p.version", "e.version != p.version"),
        ("X5", "restricted-recovery", "not p.restricted or e.escorted", "true"),
    ]:
        decision = Native(native(task).replace(old, new), workflow_catalog(task))
        if grade(task, name, HARD[task][name], decision, 0)["passed"]:
            raise AssertionError((task, name))
    for task, name, old, new in [
        ("X3", "cross-site", "change['site'],", ""),
        ("X4", "restored-payee", "approval['epoch']==request['epoch']", "True"),
        ("X5", "locker-proof", "receipt['codeLive']", "True"),
    ]:
        decision = plain(python(task).replace(old, new), tuples=True)
        if grade(task, name, HARD[task][name], decision, 0)["passed"]:
            raise AssertionError((task, name))


if __name__ == "__main__":
    check()
    print("Feedback references and defects passed")
