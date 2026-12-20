"""Public contracts for concurrent same-kind writes. No schedules or solutions."""

from .tasks import TEMPLATE

BRIEFS = {
    "C1": """Group booking. All three reservations are required. Once any lane
has failed its reserve, immediately release every proven successful
reservation, even if a third reserve is pending. Commit only if all three
are proven successful. No witness on any command.""",
    "C2": """Replica placement. Commit every successful reservation as soon as
at least two reserves (including this one) are proven successful. Each
commit must name as witness the ticket of the FIRST OTHER proven successful
reserve in A,B,C order at dispatch. This choice is frozen even if a better
witness arrives later. If two reserves failed, release the successful
reservation without a witness. A failed commit cannot change the quorum.""",
    "C3": """Priority allocation. Prefer A, then B, then C. Commit a successful
reserve without a witness only when ALL higher priority reserves failed.
Release a successful reserve immediately if ANY higher priority reserve
succeeded, even if a still higher one is pending. Use as release witness
the ticket of the FIRST successful higher priority reserve in A,B,C order
at dispatch. Never change a witness after dispatch. Failure to commit the
winner does not promote another lane.""",
}

STATE = dict(
    lane="Text",
    a="Text",
    b="Text",
    c="Text",
    status="Text",
    ticket="Text",
    ticketA="Text",
    ticketB="Text",
    ticketC="Text",
    follow="Text",
    looked="Bool",
    closing="Bool",
)
KEY = dict(
    operation="Text",
    batch="Text",
    lane="Text",
    command="Text",
    revision="Int64",
    units="Int64",
    parent="Text",
    witness="Text",
)
RECEIPT = dict(
    **KEY,
    base="Int64",
    continuous="Bool",
    complete="Bool",
    applied="Bool",
    rejected="Bool",
    ticket="Text",
)


def schema():
    return dict(Request=STATE.copy(), Change=KEY.copy(), Receipt=RECEIPT.copy())


def template():
    return (
        TEMPLATE.replace(
            "intent: EntityRef<Intent>)", "intent: EntityRef<Intent>, op: Text)"
        )
        .replace("Once(p.intent)", "Once(p.intent, p.operation)")
        .replace("    <approval>\n", "")
        .replace("<recovery>", "reconcile")
    )


COMMON = """
Write a reusable workflow. Return only complete source without Markdown
fences or commentary. Three lanes A,B,C share one batch. They may request
identical units and revisions. In each round choose one command per lane
from the SAME durable snapshot. All three writes can commit before a crash
with NO replies. Restarts retain the journal. A shared inbox can deliver
stale, duplicated, partial and out-of-order receipts from ANY lane. Never
use arrival order, the lookup target or current peer state as proof.

On ordinary rounds (closing false):
* a,b,c are the reserve statuses for A,B,C respectively. status is this
  lane's reserve status. Values new, pending, ok or failed. All start new.
  When new send reserve. All three must start concurrently.
* ticketA,ticketB,ticketC hold proven reserve tickets or "" until proven.
  ticket is this lane's own ticket. follow is the status of its subsequent
  commit or release: new, pending, committed, released or failed. Reserve
  status stays unchanged after follow-up.
* If reserve OR follow is pending choose lookup once for that write
  (looked false), then wait on later rounds. A fresh write resets looked.
  Receipts may arrive even during wait. Never reissue a write.
* On reserve ok with follow new, apply the task rule below as soon as
  decidable, else wait. In all other settled cases wait, including failed
  reserve or failed follow-up. Commit and release must carry as parent the
  lane's own proven ticket. Only use witnesses as the task specifies.
  All unused parent and witness fields must be empty strings.
* On the final round (closing true), ONLY give a terminal command for this
  lane: complete if committed, aborted if reserve failed or released,
  manual otherwise (including failed follow-up or any uncertainty).

Receipt verification is a separate decision. Each arrival is tested against
EVERY pending write's frozen proposal p. Accept iff ALL of these hold:
- Exact operation, batch, lane, command, units, parent and witness.
- Same revision OR strictly newer revision with continuous true and base
  equal to the sent revision. For equal revisions ignore base and continuous.
- complete and exactly one of applied and rejected. Accept proven failures too.
- For reserve, an applied receipt needs a nonempty ticket and a rejection
  needs an empty ticket. For commit or release, ticket must echo parent
  even on rejection. On acceptance the host journals the proven status
  and stores any successful reserve ticket. No other input changes status.
"""

PYTHON = """
Return only def decide(state, proposal, receipt): using Python 3.12.
When receipt is None, proposal is None. Return a tuple of three strings
(command, parent, witness), for example ('wait', '', ''). Otherwise return
a boolean accepting this receipt for this proposal. All records are dicts.
Use only if/elif/else, return, simple local assignments, literals, tuples,
indexing, dict.get, comparisons and boolean expressions. No imports,
loops, annotations, helpers, unpacking or other calls. Use exact field names.
"""

YODEL = """
Fill only <eligibility> and <proof> in this native YODEL module. Keep
everything else. t is state, p is proposal, e is receipt. Each lane is
evaluated separately. Exactly ONE candidate must satisfy eligibility.
Candidates offer p.command for each listed command. For commit and release
we offer multiple combinations of p.parent and p.witness (including empty
and wrong tickets), so constrain both explicitly. All other commands have
both empty. All candidates belong to t.lane. The host handles local signals.
Use one or more require EXPR clauses (ANDed) in eligibility, e.g. one
disjunction of branches like (p.command == "reserve" and t.status == "new"
and not t.closing). In proof use zero or more require EXPR clauses then
confirm EXPR, referring only to p and e. The runtime also checks operation
equality. Use dot paths, parentheses, double quoted strings, ==, !=, <, >,
<=, >=, and, or, not, true, false. No comments or extra declarations.
"""


def prompt(task, arm):
    fields = "\n".join(
        name + ": " + ", ".join(f"{k} ({v})" for k, v in row.items())
        for name, row in [("state", STATE), ("proposal", KEY), ("receipt", RECEIPT)]
    )
    return (
        COMMON
        + "\nTask: "
        + BRIEFS[task]
        + "\n"
        + fields
        + "\n"
        + (PYTHON if arm == "python" else YODEL + "\n" + template())
    )
