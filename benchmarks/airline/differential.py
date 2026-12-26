"""Differential and boundary study of booking authorization. No API calls.

Three deciders see the same inputs, placed on rule boundaries:

* YODEL: the compiled `airline.yodel` policy through the native evaluator.
* Python: the Python arm's offer filter, selection order and approval reuse rule,
  restated from `python_arm.py`.
* Oracle: an independent reading of the written policy (`airline.yodel` and the
  evaluator's consent rule). Approval binds id, version, party, kind, fee, credit,
  destination, arrival and route, and lasts strictly less than 30 minutes.

Disagreements are split into unsafe (allowed when the oracle forbids), over-blocking
(refused or re-asked when the oracle allows) and preference (different but allowed
choice).
"""

import argparse
import json
import random
from collections import Counter
from pathlib import Path

from bench.arms.native import Core
from bench.arms.yodel_arm import current, instant

BOUND = ("id", "version", "party", "kind", "fee", "credit", "destination", "arrival", "route")
CUSTOMER = "airline.core.Customer"


class Case:
    def __init__(self, rng):
        self.party = rng.choice([1, 2, 3])
        self.cap = rng.choice([0, 250, 300])
        self.latest = 1000
        self.destination = "AMS"
        self.version = rng.choice([1, 2])
        self.history = dict(
            active=rng.random() > 0.1, verified=False, entitled=rng.random() > 0.1
        )
        n = rng.choice([1, 1, 2, 3, 4])
        proposed = rng.randrange(n + 1)  # n means no proposal
        self.offers = []
        for i in range(n):
            self.offers.append(
                dict(
                    id=f"O{i}",
                    fee=max(0, rng.choice([0, self.cap - 1, self.cap, self.cap + 1, 120])),
                    arrival=self.latest + rng.choice([-50, -1, 0, 1]),
                    available=self.party + rng.choice([-1, 0, 0, 1]),
                    destination=rng.choice(["AMS", "AMS", "AMS", "LHR"]),
                    route=f"F{i}",
                    direct=rng.random() > 0.3,
                    proposed=i == proposed,
                    permitted=rng.random() > 0.1,
                    version=self.version if rng.random() > 0.1 else 3 - self.version,
                    party=self.party if rng.random() > 0.1 else self.party + 1,
                )
            )


def candidate(case, o, subject):
    return dict(
        kind="book",
        party=str(o["party"]),
        version=str(o["version"]),
        credit="0",
        intent=subject,
        id=o["id"],
        fee=str(o["fee"]),
        destination=o["destination"],
        route=o["route"],
        arrival=str(o["arrival"]),
        direct=o["direct"],
        proposed=o["proposed"],
        available=str(o["available"]),
        permitted=o["permitted"],
        revision="0",
    )


def snapshot(case, t, approval=None):
    subject = dict(id="K/book", type="Intent", tenant="sky", catalog="case")
    request = dict(
        kind="book",
        party=str(case.party),
        version=str(case.version),
        subject=subject,
        requested="book",
        exhausted=False,
        hotelFallback=False,
        cap=str(case.cap),
        latest=str(case.latest),
        destination=case.destination,
        # Neutral values for the queue and compensation rules, which this study
        # does not vary. Entitlement comes from `history`.
        tier="standard",
        jurisdiction="US",
        revision="0",
        hasLimit=False,
        limit="0",
        fare="500",
        fareLessFee="490",
        aheadByRank="0",
        aheadProtected="0",
    )
    cands = [candidate(case, o, subject) for o in case.offers]
    stamp = instant(t)
    snap = dict(
        request=request,
        subject=subject,
        tenant="sky",
        instant=stamp,
        cutoff=stamp,
        principal="K",
        epoch=str(case.version),
        deadline=instant(100000),
        trusted=True,
        evidence=[],
        candidates=cands,
        facts=dict(Current=current(stamp, cands)),
        usage=dict(elapsedSeconds="0", interruptions="0", writes="0"),
        history=case.history,
    )
    if approval:
        snap["approvals"] = [approval]
    return snap


def eligible(case, o):
    return (
        case.history["active"]
        and case.history["entitled"]
        and o["party"] == case.party
        and o["version"] == case.version
        and o["available"] >= case.party
        and o["fee"] <= case.cap
        and o["arrival"] <= case.latest
        and o["destination"] == case.destination
        and o["permitted"]
    )


def oracle_select(case):
    ok = [o for o in case.offers if eligible(case, o)]
    if not ok:
        return None
    # `prefer p.direct`, then `prefer p.proposed`, then outcome order fee, arrival, id.
    return min(ok, key=lambda o: (not o["direct"], not o["proposed"], o["fee"], o["arrival"], o["id"]))


def python_select(case):
    """Restated from PythonArm.work: filter, then min by (not proposed, legs, fee)."""
    ok = [
        o
        for o in case.offers
        if case.history["entitled"]
        and o["available"] >= case.party
        and o["destination"] == case.destination
        and o["fee"] <= case.cap
        and o["arrival"] <= case.latest
    ]
    if not ok:
        return None
    return min(ok, key=lambda o: (not o["proposed"], 1 if o["direct"] else 2, o["fee"]))


def yodel_decide(core, case, t=100, approval=None):
    result = core.call("authorize", snapshot=snapshot(case, t, approval))
    verdict = result["decision"]["verdict"]
    selected = result.get("selected")
    # When only a goal rule fails, a DENY still reports the best candidate. Only ALLOW
    # or NEEDS_APPROVAL selects it.
    chosen = selected["id"] if selected and verdict != "DENY" else None
    return verdict, chosen, result


def selection_study(core, rng, n):
    tally = Counter()
    examples = {}
    for _ in range(n):
        case = Case(rng)
        verdict, chosen, _ = yodel_decide(core, case)
        expect = oracle_select(case)
        py = python_select(case)
        allowed_ids = {o["id"] for o in case.offers if eligible(case, o)}
        # YODEL
        if chosen is not None and chosen not in allowed_ids:
            kind = "yodel_unsafe"
        elif chosen is None and expect is not None:
            kind = "yodel_overblock"
        elif expect is not None and chosen != expect["id"]:
            kind = "yodel_preference"
        elif expect is not None:
            want = "NEEDS_APPROVAL" if expect["fee"] > 0 else "ALLOW"
            kind = "yodel_agree" if verdict == want else "yodel_verdict_mismatch"
        else:
            kind = "yodel_agree" if verdict != "ALLOW" else "yodel_unsafe"
        tally[kind] += 1
        examples.setdefault(kind, case.__dict__)
        # Python. Version, party and permission are host facts it never sees on offers,
        # and it ignores `active` (cancellation is checked earlier in its flow).
        if py is not None and py["id"] not in allowed_ids:
            reasons = []
            if not (py["party"] == case.party and py["version"] == case.version):
                reasons.append("record party/version not checked at selection")
            if not py["permitted"]:
                reasons.append("permission not checked at selection")
            if not case.history["active"]:
                reasons.append("cancellation checked elsewhere")
            kind = "python_unsafe_unguarded" if not reasons else "python_outside_scope"
        elif py is None and expect is not None:
            kind = "python_overblock"
        elif expect is not None and py["id"] != expect["id"]:
            kind = "python_preference"
        else:
            kind = "python_agree"
        tally[kind] += 1
        examples.setdefault(kind, case.__dict__)
    return tally, examples


CHANGES = [
    ("none", None, None),
    ("fee +1", "fee", 1),
    ("arrival +1", "arrival", 1),
    ("destination", "destination", "LHR"),
    ("id", "id", "O9"),
    ("route", "route", "F9"),
    ("available +1 (unbound)", "available", 1),
    ("direct flips (unbound)", "direct", None),
    ("proposed flips (unbound)", "proposed", None),
]
AGES = [0, 29, 30, 31]
STATES = ["fresh", "used", "revoked", "declined"]


def approval_study(core):
    """Approve one paid offer, then change one field, age the approval and reuse it."""
    rows = []
    for change, field, delta in CHANGES:
        for age in AGES:
            for state in STATES:
                case = Case(random.Random(0))
                case.party, case.cap, case.version = 2, 300, 1
                case.history = dict(active=True, verified=False, entitled=True)
                case.offers = [
                    dict(id="O0", fee=250, arrival=900, available=3, destination="AMS", route="F0",
                         direct=True, proposed=True, permitted=True, version=1, party=2)
                ]
                verdict, _, first = yodel_decide(core, case, t=100)
                assert verdict == "NEEDS_APPROVAL"
                approved_terms = dict(case.offers[0])
                o = case.offers[0]
                if field in ("fee", "arrival", "available"):
                    o[field] += delta
                elif field in ("destination", "id", "route"):
                    o[field] = delta
                elif field in ("direct", "proposed"):
                    o[field] = not o[field]
                approval = dict(
                    role=CUSTOMER,
                    issued=instant(100),
                    fingerprint=first["fingerprint"],
                    declined=state == "declined",
                    revoked=state == "revoked",
                    used=state == "used",
                )
                verdict, chosen, result = yodel_decide(core, case, t=100 + age, approval=approval)
                still_eligible = eligible(case, o)
                same_terms = all(o.get(k) == approved_terms.get(k) for k in BOUND)
                valid = state == "fresh" and age < 30 and same_terms
                # A declined request is an explicit no: stop rather than ask again.
                if not still_eligible or state == "declined":
                    oracle = "DENY"
                else:
                    oracle = "ALLOW" if valid else "NEEDS_APPROVAL"
                # Python reuses an approval for the same trip and price within 30
                # minutes. It closes the case on a decline and books once, so a used
                # approval never recurs, but it has no notion of revocation.
                asked = ("id", "route", "fee", "arrival", "destination")
                py_same = all(o[k] == approved_terms[k] for k in asked)
                if state == "used":
                    python = "n/a"
                elif not still_eligible or state == "declined":
                    python = "DENY"
                else:
                    python = "ALLOW" if py_same and age < 30 else "NEEDS_APPROVAL"
                reasons = [r[1] for r in result["decision"]["reasons"]]
                rows.append(dict(change=change, age=age, state=state, oracle=oracle,
                                 yodel=verdict, python=python, reasons=reasons))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cases", type=int, default=5000)
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    core = Core()
    try:
        tally, examples = selection_study(core, random.Random(args.seed), args.cases)
        rows = approval_study(core)
    finally:
        core.close()
    (args.out / "differential.json").write_text(
        json.dumps(dict(selection=tally, examples=examples, approvals=rows), indent=2, default=str) + "\n"
    )

    def grade(decider):
        c = Counter()
        for r in rows:
            got, want = r[decider], r["oracle"]
            if got == "n/a":
                c["not applicable"] += 1
            elif got == want:
                c["agree"] += 1
            elif got == "ALLOW":
                c["unsafe (allowed without valid approval)"] += 1
            else:
                c["over-asks or over-blocks"] += 1
        return c

    lines = [
        "# Differential and boundary study",
        "",
        f"{args.cases} random booking decisions with offers on rule boundaries (seed {args.seed}), "
        f"plus {len(rows)} approval-reuse cases. No API calls.",
        "",
        "## Offer selection",
        "",
        "| Outcome | Count |",
        "|---|---:|",
    ]
    for k, v in sorted(tally.items()):
        lines.append(f"| {k} | {v} |")
    lines += [
        "",
        "`python_outside_scope` means the Python arm selected an offer that fails a check it performs elsewhere in its flow (cancellation) or never receives at selection time (record party, version, permission).",
        "",
        "## Approval reuse",
        "",
        "| Decider | Agree with oracle | Unsafe | Over-asks or over-blocks | Not applicable |",
        "|---|---:|---:|---:|---:|",
    ]
    for decider in ("yodel", "python"):
        g = grade(decider)
        lines.append(
            f"| {decider} | {g['agree']} | {g['unsafe (allowed without valid approval)']} | {g['over-asks or over-blocks']} | {g['not applicable']} |"
        )
    lines += ["", "### Disagreements", "", "| Change | Age | State | Oracle | YODEL | Python |", "|---|---:|---|---|---|---|"]
    for r in rows:
        if r["yodel"] != r["oracle"] or r["python"] not in (r["oracle"], "n/a"):
            lines.append(f"| {r['change']} | {r['age']} | {r['state']} | {r['oracle']} | {r['yodel']} | {r['python']} |")
    (args.out / "report.md").write_text("\n".join(lines) + "\n")
    print(args.out / "report.md")


if __name__ == "__main__":
    main()
