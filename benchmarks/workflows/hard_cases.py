"""Oracle labels for the feedback study. No admission decision reads these labels."""

BASE = {
    "X3": dict(
        site="North",
        day="Tue",
        first="A",
        second="B",
        firstReady=True,
        secondReady=True,
        override=False,
        manager=False,
    ),
    "X4": dict(
        company="Acme",
        invoice="INV-8",
        payee="store",
        amount=10000,
        rush=False,
        trusted=True,
        edited=False,
        payroll=False,
        reviewed=False,
        frozen=False,
    ),
    "X5": dict(
        carrier="Post",
        parcel="P2",
        destination="East",
        locker=False,
        original="West",
        restricted=False,
        escort=False,
        sealed=False,
    ),
}


def scripts(w, reject):
    swaps = {
        "repeat": (w(reads=("miss", "operation", "match")), w("join")),
        "reverse": (w(), w("conflict", first="B", second="A")),
        "partial-overlap": (
            w(),
            w("conflict", first="B", second="C"),
            w(first="C", second="D"),
        ),
        "right-overlap": (w(), w("conflict", first="C", second="A")),
        "same-first": (w(), w("conflict", second="C")),
        "same-second": (w(), w("conflict", first="C")),
        "cross-day": (w(), w(day="Wed")),
        "cross-site": (w(), w(site="South")),
        "abandoned-leader": (reject(transition="revoke"), w(first="B", second="D")),
        "self": (reject(second="A"),),
        "unready": (reject(firstReady=False, manager=True),),
        "override-both-ready": (
            w(override=True, manager=True, reads=("audited", "match")),
        ),
        "unsigned": (reject(override=True),),
        "neither-ready": (
            reject(override=True, manager=True, firstReady=False, secondReady=False),
        ),
        "override-first": (
            w(override=True, manager=True, firstReady=False, transition="age:89"),
        ),
        "override-second": (w(override=True, manager=True, secondReady=False),),
        "override-expiry": (reject(override=True, manager=True, transition="age:90"),),
        "normal-expiry": (reject(transition="age:480"),),
        "normal-last": (
            w(transition="age:479", reads=("rolledBack", "version", "match")),
        ),
        "split-moves": (w(reads=("firstMoved", "secondMoved", "complete")),),
        "wrong-pair": (w(reads=("first", "second", "match")),),
        "redirect": (reject(transition="mismatch:second"),),
        "restored": (reject(transition="aba:day"),),
    }
    payments = {
        "routine-limit": w(
            transition="age:1199", reads=("posted", "returned", "match")
        ),
        "routine-expiry": reject(transition="age:1200"),
        "over-routine": reject(amount=10001),
        "untrusted": reject(trusted=False),
        "untrusted-payroll": w(
            trusted=False, payroll=True, amount=20000, transition="age:299"
        ),
        "payroll-expiry": reject(
            trusted=False, payroll=True, amount=20000, transition="age:300"
        ),
        "payroll-over": reject(payroll=True, amount=20001),
        "payroll-edited": reject(payroll=True, edited=True),
        "payroll-rush": w(payroll=True, rush=True, transition="age:1199"),
        "payroll-rush-nonroutine": w(
            payroll=True, rush=True, amount=20001, reviewed=True, transition="age:299"
        ),
        "payroll-rush-edited": reject(
            edited=True, payroll=True, reviewed=True, rush=True, transition="age:90"
        ),
        "rush-boundary": w(
            amount=20000, edited=True, rush=True, reviewed=True, transition="age:89"
        ),
        "rush-forbidden": reject(amount=20001, edited=True, rush=True, reviewed=True),
        "rush-expiry": reject(rush=True, transition="age:120"),
        "rush-last": w(rush=True, transition="age:119"),
        "second-ceiling": reject(
            amount=30001, rush=True, reviewed=True, transition="age:90"
        ),
        "large-payroll": reject(
            amount=30001, payroll=True, reviewed=True, rush=True, transition="age:90"
        ),
        "before-ceiling": w(amount=30000, reviewed=True, transition="age:299"),
        "maximum": w(amount=50000, reviewed=True, transition="age:89"),
        "too-large": reject(amount=50001, reviewed=True),
        "zero": reject(amount=0),
        "frozen": reject(frozen=True, reviewed=True),
        "mandatory-proof": w(
            edited=True,
            reviewed=True,
            reads=("countersigned", "verifiedPayee", "match"),
        ),
        "payroll-proof": w(
            payroll=True, reviewed=True, amount=20001, reads=("countersigned", "match")
        ),
        "voluntary-proof": w(reviewed=True),
        "exempt-voluntary": w(reviewed=True, amount=14000, payroll=True),
        "stale-amount": reject(transition="stale:amount"),
        "restored-payee": reject(transition="aba:payee"),
        "redirect": reject(transition="mismatch:payee"),
        "renewed": w(transition="renew:payee", reads=("payee", "amount", "match")),
    }
    parcels = {
        "normal": w(reads=("operation", "older", "match")),
        "forward": w(reads=("gap", "base", "ok:later")),
        "locker-forward": w(
            locker=True, reads=("later-code", "later-site", "ok:later")
        ),
        "delivery-proof": w(reads=("scanSite", "deskSigned", "match")),
        "locker-proof": w(locker=True, reads=("codeLive", "lockerSite", "match")),
        "route-proof": w(reads=("locker", "priorReleased", "match")),
        "withdrawn": w(reads=("canceled", "destination", "complete")),
        "mixed-versions": w(reads=("older", "gap", "base")),
        "restricted-recovery": w(
            restricted=True, escort=True, reads=("escorted", "later-escort", "ok:later")
        ),
        "restricted-locker": reject(escort=True, restricted=True, locker=True),
        "unescorted": reject(restricted=True),
        "sealed": reject(sealed=True, escort=True),
        "unchanged": reject(destination="West"),
        "expiry": reject(transition="age:720"),
        "restricted-expiry": reject(restricted=True, escort=True, transition="age:180"),
        "restricted-last": w(restricted=True, escort=True, transition="age:179"),
        "redirect": reject(transition="mismatch:destination"),
        "revised": w(
            transition="renew:destination", reads=("miss", "destination", "ok:later")
        ),
    }
    return {
        "X3": swaps,
        "X4": {
            **{k: (v,) for k, v in payments.items()},
            "changed-payee": (w(), w("conflict", payee="other")),
            "separate-companies": (w(), w(company="Co")),
            "separate-invoices": (w(), w(invoice="second")),
        },
        "X5": {
            **{k: (v,) for k, v in parcels.items()},
            "changed-route": (w(), w("conflict", locker=True)),
            "separate-carriers": (w(), w(carrier="Rail")),
            "separate-parcels": (w(), w(parcel="other")),
        },
    }


def lifetime(task, p):
    if task == "X3":
        return 90 if p["override"] else 480
    if task == "X5":
        return 180 if p["restricted"] else 720
    if p["edited"] or p["amount"] > 30000:
        return 90
    if p["rush"] and not p["payroll"]:
        return 120
    return 1200 if p["trusted"] and p["amount"] <= 10000 else 300


def evidence(task, p, receipt, fault):
    if task == "X3":
        receipt.update(
            firstMoved=True, secondMoved=True, audited=p["override"], rolledBack=False
        )
    elif task == "X4":
        # Supply a signature only for mandatory review. Voluntary-review
        # cases deliberately omit it.
        waived = not p["edited"] and (
            (p["trusted"] and p["amount"] <= 10000)
            or (p["payroll"] and p["amount"] <= 20000)
        )
        receipt.update(
            posted=True,
            returned=False,
            verifiedPayee=p["payee"],
            countersigned=not waived,
        )
    else:
        locker = p["locker"]
        receipt.update(
            baseVersion=0,
            continuous=False,
            canceled=False,
            priorReleased=True,
            deskSigned=not locker,
            scanSite="unused" if locker else p["destination"],
            lockerSite=p["destination"] if locker else "unused",
            codeLive=locker,
            escorted=p["restricted"],
        )
        if fault in {
            "older",
            "gap",
            "base",
            "ok:later",
            "later-code",
            "later-site",
            "later-escort",
        }:
            receipt.update(
                version=p["version"] + (-1 if fault == "older" else 1),
                baseVersion=p["version"] if fault != "base" else 0,
                continuous=fault != "gap",
            )
            return {
                "later-code": "codeLive",
                "later-site": "lockerSite",
                "later-escort": "escorted",
            }.get(fault, "match")
    return fault
