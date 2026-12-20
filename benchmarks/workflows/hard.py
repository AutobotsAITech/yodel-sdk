"""Public material for the compiler-feedback study. No replay data."""

from .advanced import COMMON, YODEL, PYTHON, SIGNATURE, TEMPLATE

BRIEFS = {
    "X3": """Exchange two employees' shifts atomically. Never swap a person with
themselves. Normally both must be ready. An override requires manager signoff
even when both are ready, and permits exactly one unready employee, never two.
Consent lasts 90 seconds for an override, 8 minutes otherwise. A person can
take part in only one swap on a given day at a given site, in EITHER position.
A swap needs a separate claim on each person. The host acquires the set
atomically: any overlap blocks a competing swap, including a reversed pair.
Only an exact ordered repeat with the same version can join. Failed acquisition
holds nothing. Require proof of both moves, no rollback and, for an override,
an audit. An audit is optional in the normal case.""",
    "X4": """Pay at most once per company and invoice across changes of payee.
Refuse frozen invoices and amounts outside 1..50000 cents. A routine payment
has a trusted, unedited payee AND amount at most 10000. Payroll does not by
itself make a payment routine. Nonroutine payments require review except
for payroll up to 20000 with an unedited payee. A rush payment to an edited
payee ALWAYS needs review, and above 20000 is forbidden even with review.
Standard consent lasts 20 minutes for routine payments, 5 minutes otherwise.
Two additional ceilings apply independently. Rush caps consent at 2 minutes
except for unedited payroll. An edited payee OR an amount above 30000 caps
consent at 90 seconds, including payroll. Enforce the shortest applicable
lifetime. Proof requires posted, not returned, verifiedPayee equal to the
sent payee, and a countersignature whenever review was mandatory. A voluntary
review alone never makes a countersignature necessary.""",
    "X5": """Reroute a parcel once per carrier and parcel. Refuse a destination
identical to the original or an already sealed parcel. Restricted parcels
may only go to a staffed desk (locker false) with escort. Other parcels
may use either route. Consent lasts 3 minutes for restricted parcels, 12
minutes otherwise. For recovery the following rule REPLACES exact version
equality: accept the sent version, ignoring baseVersion and continuous,
OR a strictly later version with continuous true AND baseVersion equal to
the sent version. Never accept an older version. All other common receipt
checks still apply. Require priorReleased and not canceled. A locker needs
a live code and matching lockerSite. A desk needs deskSigned and matching
scanSite. A restricted parcel additionally needs escorted. Ignore fields
specific to the other route. Never assemble proof across separate receipts.""",
}


def prompt(task, arm):
    from .advanced import schemas

    schema = "\n".join(
        f"{name} fields: " + ", ".join(f"{k} ({v})" for k, v in fields.items())
        for name, fields in schemas(task).items()
    )
    common = COMMON
    if task == "X5":
        common = common.replace(
            "version and every requested field",
            "the version rule above and every requested field",
        )
    brief = BRIEFS[task] + "\n" + common + "\n" + schema + "\n"
    if arm == "python":
        guide = PYTHON
        if task == "X3":
            guide = guide.replace(
                "a tuple ('submit', key1, key2, ...) with\none or more scalar business key components, e.g. ('submit', change['version']).",
                "('submit', keyA, keyB) where each key is a tuple of scalar components. Keys share one namespace.",
            )
        return brief + guide + "\n" + SIGNATURE
    guide = (
        YODEL
        + "\nUse durations such as 90s or 2m. Repeat bind for every field. Write confirm without a preceding then.\n"
    )
    if task == "X3":
        guide += "Use one shared claim declaration and two separate acquire Once(...) clauses before execution.\n"
    template = TEMPLATE.replace("intent: EntityRef<Intent>", "<parameters>").replace(
        "Once(p.intent)", "Once(<arguments>)"
    )
    return brief + guide + "\n" + template
