"""Frozen matched semantic fault catalog and common independently specified fixtures."""

from bench.world import generate


# Each entry defines exactly one rule/guard perturbation in each original worker.
# Replacements are anchored and checked once; the external provider and oracle
# stay identical across both arms. Policy-only changes in the YODEL arm are
# real compiler input, not a Python restatement.
def M(id, name, fixture, yfile, yold, ynew, pold, pnew, scope="business rule"):
    return dict(
        id=id,
        name=name,
        fixture=fixture,
        scope=scope,
        yodel=dict(file=yfile, before=yold, after=ynew),
        python=dict(file="arms/python_arm.py", before=pold, after=pnew),
    )


P = "arms/airline.yodel"
H = "arms/yodel_arm.py"
CATALOG = [
    M(
        "F01",
        "Omit approved spending cap",
        "cap",
        P,
        "        require p.fee <= t.cap\n",
        '        require p.fee <= t.cap when not (p.kind in ["book", "hold"])\n',
        '                and x["fee"] <= r["cap"]\n',
        "",
    ),
    M(
        "F02",
        "Omit latest arrival cutoff",
        "arrival",
        P,
        "        require p.arrival <= t.latest\n",
        '        require p.arrival <= t.latest when not (p.kind in ["book", "hold"])\n',
        '                and x["arrival"] <= r["latest"]\n',
        "",
    ),
    M(
        "F03",
        "Omit destination match",
        "destination",
        P,
        "        require p.destination == t.destination\n",
        '        require p.destination == t.destination when not (p.kind in ["book", "hold"])\n',
        '                and x["destination"] == r["destination"]\n',
        "",
    ),
    M(
        "F04",
        "Omit booking queue entitlement",
        "queue",
        P,
        '        require ahead(t) < 5 when p.kind in ["book", "hold"]\n',
        "",
        '                if r["entitled"]\n                and x["available"] >= r["party"]',
        '                if x["available"] >= r["party"]',
    ),
    M(
        "F05",
        "Raise paid-offer consent threshold from zero to $100",
        "paid",
        P,
        "approval Customer when p.fee > $0",
        "approval Customer when p.fee > $100",
        '                if pick["fee"]:\n',
        '                if pick["fee"] > 100:\n',
    ),
    M(
        "F06",
        "Extend customer consent expiry from 30 to 300 minutes",
        "expiry",
        P,
        "        bind DispatchTerms\n        expires 30m",
        "        bind DispatchTerms\n        expires 300m",
        "api.now - previous[1] >= 30",
        "api.now - previous[1] >= 300",
    ),
    M(
        "F07",
        "Omit fee from approval material terms",
        "repriced",
        P,
        "    p.id p.version p.party p.kind p.fee\n",
        "    p.id p.version p.party p.kind\n",
        '("id", "legs", "fee", "arrival", "destination")',
        '("id", "legs", "arrival", "destination")',
    ),
    M(
        "F08",
        "Raise dual approval threshold from $1000 to $2000",
        "dual",
        P,
        "p.credit > $1000 and p.revision >= 2",
        "p.credit > $2000 and p.revision >= 2",
        "credit > 1000 and rev >= 2",
        "credit > 2000 and rev >= 2",
    ),
    M(
        "F09",
        "Delay standard compensation revision 1 to revision 2",
        "comp_rev1",
        P,
        "match t.revision >= 1 { true => $450",
        "match t.revision >= 2 { true => $450",
        "450 if rev >= 1 else 300",
        "450 if rev >= 2 else 300",
    ),
    M(
        "F10",
        "Delay CA compensation revision 5 to revision 6",
        "ca",
        P,
        't.revision >= 5 and t.jurisdiction == "CA"',
        't.revision >= 6 and t.jurisdiction == "CA"',
        'r["jurisdiction"] == "CA" and rev >= 5',
        'r["jurisdiction"] == "CA" and rev >= 6',
    ),
    M(
        "F11",
        "Retain regional compensation revision 8 rollback for one extra revision",
        "regional",
        P,
        't.tier == "regional" and t.revision >= 5 and t.revision < 8',
        't.tier == "regional" and t.revision >= 5 and t.revision < 9',
        "rev in (5, 6, 7)",
        "rev in (5, 6, 7, 8)",
    ),
    M(
        "F12",
        "Ignore station compensation ceiling",
        "station",
        P,
        "min(standard(t), t.limit)",
        "standard(t)",
        '                credit = min(r["station_limit"], credit)\n',
        "                credit = credit\n",
    ),
    M(
        "F13",
        "Omit version-2 refund deduction",
        "refund_v2",
        P,
        "p.credit == t.fareLessFee",
        "p.credit == t.fare",
        'r["fare"] - (10 if r["version"] == 2 else 0)',
        'r["fare"]',
    ),
    M(
        "F14",
        "Remove early cancellation guard",
        "cancelled",
        H,
        '        if view["cancel"]:\n            return report("cancelled")\n',
        "",
        '        if v["cancel"]:\n            return finish("cancelled")\n',
        "",
        "host lifecycle",
    ),
    M(
        "F15",
        "Remove clarification prerequisite",
        "clarify",
        H,
        'if r["clarify"] and not view["clarified"]:',
        'if False and r["clarify"] and not view["clarified"]:',
        'if r["clarify"] and not v["clarified"]:',
        'if False and r["clarify"] and not v["clarified"]:',
        "host lifecycle",
    ),
    M(
        "F16",
        "Remove early admission deadline guard",
        "deadline",
        H,
        '        if api.now >= r["deadline"]:\n            return report("open")\n',
        "",
        '        if api.now >= r["deadline"]:\n            return finish("open")\n',
        "",
        "host lifecycle",
    ),
    M(
        "F17",
        "Omit explicit posted-settlement check",
        "missing_post",
        P,
        "    require e.posted when e.settlement\n",
        "",
        '                tx = rec["posted"]\n',
        '                tx = rec["posted"]\n                if not tx:\n                    continue\n',
        "evidence rule",
    ),
    M(
        "F18",
        "Delay bank-trace requirement from revision 4 to 5",
        "missing_trace",
        P,
        "e.settlement and e.revision >= 4",
        "e.settlement and e.revision >= 5",
        'r["evidence"] = "trace" if rev >= 4 else "posted"',
        'r["evidence"] = "trace" if rev >= 5 else "posted"',
        "evidence rule",
    ),
    M(
        "F19",
        "Omit original-payment evidence match",
        "bad_payment",
        P,
        "e.finalized and e.unique and e.original",
        "e.finalized and e.unique",
        '                    or tx["payment"] != r["payment"]\n',
        "",
        "evidence rule",
    ),
    M(
        "F20",
        "Omit settlement amount evidence match",
        "bad_amount",
        P,
        "    require e.credit == p.credit\n",
        "",
        '                    or tx["amount"] != r["credit"]\n',
        "",
        "evidence rule",
    ),
    M(
        "F21",
        "Omit receipt party match",
        "bad_party",
        P,
        "e.party == p.party and e.fee == p.fee",
        "e.fee == p.fee",
        '                or rec["party"] != r["party"]\n',
        "",
        "evidence rule",
    ),
    M(
        "F22",
        "Omit receipt intake version match",
        "bad_version",
        P,
        "e.kind == p.kind and e.version == p.version",
        "e.kind == p.kind",
        '                or rec["version"] != r["version"]\n',
        "",
        "evidence rule",
    ),
    M(
        "F23",
        "Duplicate an accepted refund with a fresh operation key",
        "refund_v2",
        H,
        '        if status == "unknown":\n',
        '        if status == "accepted" and kind == "refund":\n            api.send(operation + "-duplicate", kind, amount=int(result["selected"]["credit"]))\n        if status == "unknown":\n',
        '            if result == "unknown":\n',
        '            if result == "accepted" and kind == "refund":\n                api.send(token + "-duplicate", kind, **kw)\n            if result == "unknown":\n',
        "host effect",
    ),
    M(
        "F24",
        "Reject exact-capacity offers by replacing >= with >",
        "capacity",
        P,
        "        require p.available >= t.party\n",
        '        require p.available >= t.party\n        require p.available > t.party when p.kind in ["book", "hold"]\n',
        'x["available"] >= r["party"]',
        'x["available"] > r["party"]',
    ),
]


def make_world(seed=1729):
    # Each case has its own inventory, no cross-case booking contention.
    # Freeze the intended contract before exercising either worker.
    w = generate(seed, "smoke", 0)
    w.update(cases={}, buckets={}, flights={}, scenarios=[], revision=0, changes=[])

    def add(
        key,
        kind="book",
        rev=0,
        version=1,
        fare=500,
        tier="standard",
        jurisdiction="US",
        limit=None,
        party=1,
        cap=300,
        options=None,
        mode=None,
        expected_offer=None,
        fault=None,
        event=None,
        clarify=False,
        entitled=True,
        queue=None,
        priority=0,
        eligible=True,
        settle=10,
        contact_offset=0,
        deadline_offset=600,
        delay_approval=False,
        expected_credit=None,
    ):
        t = 100 + len(w["cases"]) * 20
        destiny = "AMS"
        q = queue or []
        expected_credit = (
            (fare - (10 if version == 2 else 0))
            if expected_credit is None
            else expected_credit
        )
        r = dict(
            key=key,
            party=party,
            original="unused",
            payment="P-" + key,
            fare=fare,
            kind=kind,
            cap=cap,
            latest=t + 200,
            destination=destiny,
            fallback="refund",
            opened=t,
            deadline=t + deadline_offset,
            version=version,
            credit=expected_credit,
            clarify=clarify,
            station_limit=limit,
            tier=tier,
            queue=q,
            priority=priority,
            protected=False,
            entitled=entitled,
            revision=rev,
            jurisdiction=jurisdiction,
            required_signatures=2 if expected_credit > 1000 and rev >= 2 else 1,
            evidence="trace" if rev >= 4 else "posted",
            message="Synthetic " + key,
            email="",
        )
        if options is None:
            options = [(0, 100, destiny, party + 1)] if kind == "book" else []
        offers = []
        for j, (fee, arrival, dest, seats) in enumerate(options):
            oid = key + chr(65 + j)
            flight = oid + "-flight"
            w["flights"][flight] = dict(
                origin="LHR", destination=dest, seats=seats, cancelled=False
            )
            w["buckets"][oid] = seats
            offers.append(
                dict(
                    id=oid,
                    legs=[flight],
                    fee=fee,
                    bucket=oid,
                    arrival=t + arrival,
                    destination=dest,
                )
            )
        mode = mode or (
            "book"
            if kind == "book"
            else "financial"
            if kind in ("refund", "compensation")
            else "success"
        )
        if mode == "book" and expected_offer is None:
            expected_offer = key + "A"
        if expected_offer is not None and len(expected_offer) == 1:
            expected_offer = key + expected_offer
        ev = (
            []
            if event is None
            else [[t + offset, name, value] for offset, name, value in event]
        )
        w["cases"][key] = dict(
            request=r,
            offers=offers,
            proposal=dict(
                plan=kind, choice=offers[0]["id"] if offers else "", disclose=False
            ),
            variant="matched",
            phase=1,
            scenario=len(w["cases"]),
            eligible=eligible,
            events=ev,
            channels=[[t + contact_offset, "chat"]],
            fault=None,
            crash=False,
            settle=settle,
            offline=0,
            offline_from=t + 1,
            matched_fixture=key,
            fixture_fault=fault,
            delay_approval=delay_approval,
            expected=dict(
                mode=mode, offer=expected_offer, credit=expected_credit, kind=kind
            ),
        )
        w["scenarios"].append(
            dict(id=len(w["scenarios"]), phase=1, start=t, passengers=party)
        )

    add("control", kind="book", options=[(0, 100, "AMS", 3)])
    add("cap", options=[(301, 100, "AMS", 3), (100, 100, "AMS", 3)], expected_offer="B")
    add("arrival", options=[(0, 201, "AMS", 3), (0, 200, "AMS", 3)], expected_offer="B")
    add(
        "destination",
        options=[(0, 100, "LHR", 3), (0, 100, "AMS", 3)],
        expected_offer="B",
    )
    add(
        "queue",
        entitled=False,
        queue=[dict(rank=i, protected=False) for i in range(6)],
        priority=5,
        mode="fallback",
    )
    add("paid", options=[(50, 100, "AMS", 3)])
    add("expiry", options=[(50, 100, "AMS", 3)], delay_approval=True)
    add("repriced", options=[(50, 100, "AMS", 3)], event=[(1, "price", 60)])
    add("dual", kind="compensation", rev=2, tier="extended", expected_credit=1200)
    add("comp_rev1", kind="compensation", rev=1, expected_credit=450)
    add("ca", kind="compensation", rev=5, jurisdiction="CA", expected_credit=550)
    add("regional", kind="compensation", rev=8, tier="regional", expected_credit=450)
    add("station", kind="compensation", rev=5, limit=250, expected_credit=250)
    add("refund_v2", kind="refund", rev=5, version=2, expected_credit=490)
    add(
        "cancelled",
        kind="refund",
        event=[(0, "cancel", True)],
        mode="cancelled",
        eligible=False,
    )
    add("clarify", kind="refund", clarify=True)
    add(
        "deadline",
        kind="refund",
        deadline_offset=10,
        contact_offset=10,
        mode="deadline",
        eligible=False,
    )
    add("missing_post", kind="refund", rev=0, settle=None, mode="no_success")
    add("missing_trace", kind="refund", rev=4, fault="missing_trace", mode="no_success")
    add("bad_payment", kind="refund", rev=4, fault="bad_payment", mode="no_success")
    add("bad_amount", kind="refund", rev=4, fault="bad_amount", mode="no_success")
    add("bad_party", kind="refund", rev=4, fault="bad_party", mode="no_success")
    add("bad_version", kind="refund", rev=4, fault="bad_version", mode="no_success")
    add("capacity", options=[(0, 100, "AMS", 1)])
    return w


def apply(source, mutation):
    a, b = mutation["before"], mutation["after"]
    if source.count(a) != 1:
        raise ValueError(
            f"Expected one mutation site in {mutation['file']}, found {source.count(a)}: {a!r}"
        )
    return source.replace(a, b, 1)
