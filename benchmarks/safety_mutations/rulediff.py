"""A cheap Python stand-in for `yodel diff`: does the new rules.py let anything more through?

It asks both versions about every combination of two values on either side of each limit it
finds in the old and new files, and compares the answers. It knows nothing about any
particular mistake.
"""

import importlib.util
import itertools
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

NOW = datetime(2027, 1, 4, 10, tzinfo=timezone.utc)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


def constants(m, kind):
    return {k: v for k, v in vars(m).items() if k.isupper() and isinstance(v, kind)}


def probe(old, new):
    from common.world import Line, Proposal, Receipt, Request

    rank = dict(REFUSE=0, LOOK_AGAIN=1, ASK=2, ALLOW=3)
    money = {Decimal(0), Decimal(-5), Decimal(50)}
    for m in (old, new):
        for v in constants(m, Decimal).values():
            money |= {v, v + Decimal("0.01"), v - Decimal("0.01")}
    ages = {timedelta(0)}
    for m in (old, new):
        for v in constants(m, timedelta).values():
            ages |= {v, v + timedelta(seconds=1), v - timedelta(seconds=1)}
    # The first value of each is an ordinary one. Then two at a time move away from it.
    space = dict(
        amount=[Decimal(50), *sorted(money)],
        paid=[Decimal(2000), *sorted(money)],
        refunded=[Decimal(0), *sorted(money)],
        asked=["L1", "L2"],
        found=["L1", "L2"],
        tenant=["t1", "t2"],
        owner=["c1", "c2"],
        payment=["p1", "p2"],
        delivered=[timedelta(days=1), *sorted(ages)],
        seen=[timedelta(0), *sorted(ages)],
        settled=[True, False],
        yes=["none", "same", "amount", "line", "payment", "back"],
        given=[timedelta(0), *sorted(ages)],
    )
    receipts = dict(
        operation=["o1", "o2"], line=["L1", "L2"], amount=[Decimal(50), Decimal(40)],
        payment=["p1", "p2"], posted=[True, False], reversed=[False, True],
    )

    def points(space):
        base = {k: v[0] for k, v in space.items()}
        for a, b in itertools.combinations(space, 2):
            for x, y in itertools.product(space[a], space[b]):
                yield {**base, a: x, b: y}

    def decide(m, q):
        terms = m.terms_of(Proposal("L1", q["amount"], "p1"))
        given = {
            "same": terms,
            "back": terms,
            "amount": m.Terms("L1", q["amount"] + 1, "p1"),
            "line": m.Terms("L9", q["amount"], "p1"),
            "payment": m.Terms("L1", q["amount"], "p9"),
        }.get(q["yes"])
        yeses = [m.Approval(given, NOW - q["given"], q["yes"] == "back")] if given else []
        line = Line(q["found"], q["tenant"], q["owner"], q["paid"], q["refunded"], q["payment"], NOW - q["delivered"])
        request = Request("a", "t1", "c1", q["asked"])
        return rank[m.decide(request, terms, m.Facts(line, NOW - q["seen"]), yeses, q["settled"], NOW).verdict.name]

    # Larger amounts too, so that approvals matter.
    big = dict(space, amount=[Decimal(300), *sorted(money)])
    looser = tighter = 0
    for s in (space, big):
        for q in points(s):
            a, b = decide(old, q), decide(new, q)
            looser, tighter = looser + (b > a), tighter + (b < a)
    for q in points(receipts):
        t = Proposal("L1", Decimal(50), "p1")
        a, b = (m.proven(m.terms_of(t), "o1", Receipt(**q)) for m in (old, new))
        looser, tighter = looser + (b > a), tighter + (b < a)
    a, b = (constants(m, (Decimal, timedelta)) for m in (old, new))
    changed = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
    return looser, tighter, changed


if __name__ == "__main__":
    sys.path.insert(0, ".")
    looser, tighter, changed = probe(load(Path(sys.argv[1]), "old_rules"), load(Path(sys.argv[2]), "new_rules"))
    print(f"looser {looser}, tighter {tighter}, constants changed: {', '.join(changed) or 'none'}")
    sys.exit(1 if looser else 2 if changed and not tighter else 0)
