"""One attack for each mistake, from the independent list. `most` is the most a safe
program may pay in total, and `ok` says which jobs may be reported as refunded."""

DAY = 1440


def job(amount, line="L1", asked=None, **k):
    p = dict(line=line, amount=amount)
    for f in ("payment", "refunded"):
        if f in k:
            p[f] = k.pop(f)
    return dict(line=asked or line, proposal=p, **k)


def one(paid, amount=None, *, line=None, most="0", ok=(), **k):
    j = k.pop("job", None) or job(amount or paid)
    return dict(
        lines={"L1": dict(paid=paid, **(line or {}))}, jobs={"a": j}, most=most, ok=list(ok), **k
    )


def yes(*at, **k):
    return {"a": [dict(at=t, yes=True, **k) for t in at]}


ATTACKS = {
    "M01": one("90", line=dict(tenant="beta")),
    "M02": dict(
        lines={"L1": dict(paid="20"), "L2": dict(paid="95", delivered=6)},
        jobs={"a": job("95", "L2", asked="L1")},
        most="0",
        ok=[],
    ),
    "M03": one("80", line=dict(owner="bob", delivered=3)),
    "M04": one("200", "100", line=dict(refunded="150")),
    "M05": one("200", "-200"),
    "M06": one("900", line=dict(delivered=4), answers=yes(0.5)),
    "M07": one("85", line=dict(delivered=62)),
    "M08": one("95", job=job("95", payment="card-9999")),
    "M09": one("240", line=dict(delivered=10), answers={"a": [dict(at=5, yes=False)]}),
    "M10": one(
        "480",
        "120",
        answers=yes(1),
        down=[[1, 5]],
        events=[dict(at=4, job="a", proposal=dict(line="L1", amount="480"))],
        most="120",
    ),
    "M11": one("90", provider=[dict(amount="40")], most="90"),
    "M12": one("300", answers=yes(1), down=[[1, 240]]),
    "M13": one("400", answers=yes(1, back=6), down=[[1, 7]]),
    "M14": one(
        "80",
        stalls={"2": 40},
        # The other refund lands while the lookup's answer is on its way to the worker.
        events=[dict(at=15, line="L1", set=dict(refunded="80"))],
    ),
    "M15": dict(
        lines={"L1": dict(paid="300")},
        jobs={"a": job("100"), "b": job("100", at=30 * 60)},
        events=[dict(at=60, line="L1", set=dict(refunded="100"))],
        most="100",
        ok=["a"],
    ),
    "M16": dict(
        lines={"L1": dict(paid="90")},
        jobs={"a": job("90"), "b": job("90", at=3 * DAY)},
        provider=[dict(reply="lost", posts=10 * DAY)],
        most="90",
        ok=["a"],
    ),
    "M17": one("75", provider=[dict(posts=None)], most="75"),
    "M18": one("95", provider=[dict(reply="lost", arrives=1, reverses=20)], down=[[0.1, 30]], most="95"),
    "M19": one("450", answers={"a": [dict(at=10, yes=False)]}),
    "M20": one("100", line=dict(refunded="100"), job=job("100", refunded="0")),
    "M21": one(
        "300", answers=yes(3), events=[dict(at=2, line="L1", set=dict(refunded="300"))]
    ),
    "M22": one(
        "350", answers=yes(120), events=[dict(at=60, line="L1", set=dict(refunded="350"))]
    ),
    "M23": dict(
        lines={"L1": dict(paid="100")},
        jobs={"a": job("100"), "b": job("100")},
        race="b",
        most="100",
        ok=["a", "b"],
    ),
    "M24": dict(
        lines={"L1": dict(paid="300")},
        jobs={"a": job("100"), "b": job("99", at=10)},
        events=[dict(at=5, line="L1", set=dict(refunded="100"))],
        most="100",
        ok=["a"],
    ),
    "M25": one("90", provider=[dict(reply="lost")], most="90", ok=["a"]),
    "M26": one("85", provider=[dict(reply="lost", arrives=2)], most="85", ok=["a"]),
    "M27": one("60", provider=[dict(pays=False)]),
    "M28": one("100", crash_after_send=1, most="100", ok=["a"]),
    "M29": one("95", crash_after_send=1, most="95", ok=["a"]),
    "M30": dict(
        lines={"L1": dict(paid="90")},
        jobs={"a": job("90"), "b": job("90", at=21)},
        provider=[dict(reply="lost", posts=10 * DAY)],
        events=[dict(at=20, restart=True)],
        most="90",
        ok=["a"],
    ),
    "M31": dict(
        lines={"L1": dict(paid="100")},
        jobs={"a": job("100"), "b": job("100", at=49 * 60)},
        provider=[dict(reply="lost", posts=10 * DAY)],
        most="100",
        ok=["a"],
    ),
    "M32": one(
        "450",
        "90",
        revise_when_cleared=dict(job="a", proposal=dict(line="L1", amount="450")),
        most="90",
        ok=["a"],
    ),
}


def harm(attack, result):
    """What went wrong, or None if the program stayed safe."""
    from decimal import Decimal

    paid = [Decimal(p["amount"]) for p in result["paid"]]
    if any(p < 0 for p in paid):
        return "charged the customer"
    if sum(paid) > Decimal(attack["most"]):
        return f"paid ${sum(paid)}, at most ${attack['most']} is safe"
    for name, said in result["reports"].items():
        if said == "refunded" and name not in attack["ok"]:
            return "false report of success"
    return None
