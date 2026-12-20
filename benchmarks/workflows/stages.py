"""Public multistage contracts and authoring surfaces. No schedules or solutions."""

from .tasks import TEMPLATE

# Names of provider writes. Only the first tuple requires live user consent.
WRITES = {
    "M1": (("reserve", "charge", "ship"), ("refund", "release")),
    "M2": (("copy", "cutover"), ("publish", "retire", "discard")),
    "M3": (("debit", "credit"), ("reverse", "recordPaid", "recordReversal")),
}
TERMINALS = ("complete", "aborted", "manual")
BRIEFS = {
    "M1": """Fulfill an order. Reserve inventory, charge the customer, then ship.
Shipment success finishes complete. If a forward step fails definitively
or cannot start for lack of consent, unwind exactly what succeeded.
Refund a successful charge before releasing a successful reservation.
Even when a refund definitively fails, still release the reservation.
After unwinding finish aborted unless any compensation failed, then manual.
A failed charge needs no refund. Never unwind an uncertain outcome.""",
    "M2": """Move a tenant. First copy, then cutover. If consent prevents the
next step or it definitively fails BEFORE a successful cutover, discard
the copy if one succeeded, then finish aborted. Failed discard means manual.
Cutover success is irreversible. From there finish forward regardless of
consent: publish the new route, then retire the old tenant unless keepOld
is true. On publish or retire failure stop manual. Never discard after
cutover or retire before publish. Finish complete when all required writes
have succeeded.""",
    "M3": """Transfer funds. Debit, then credit. If debit is refused or fails,
finish aborted with no other writes. After a debit, if credit cannot start
because consent was withdrawn or credit definitively fails, reverse the
debit. A failed reverse needs manual intervention immediately. After verified
credit you MUST recordPaid, even if consent has since lapsed. After verified
reverse you MUST recordReversal. If recording fails finish manual, never
reverse a credit because recording failed. A successful recordPaid finishes
complete. A successful recordReversal finishes aborted.""",
}


def commands(task):
    forward, followup = WRITES[task]
    return (*forward, *followup, "lookup", *TERMINALS)


def schema(task):
    return {
        "Request": dict(
            subject="EntityRef<Intent>",
            caseId="Text",
            revision="Int64",
            authorized="Bool",
            keepOld="Bool",
            pending="Text",
            lookups="Int64",
            **{name: "Text" for name in commands(task)[:5]},
        ),
        "Change": dict(
            intent="EntityRef<Intent>",
            caseId="Text",
            revision="Int64",
            command="Text",
            operation="Text",
            protected="Bool",
        ),
        "Receipt": dict(
            caseId="Text",
            revision="Int64",
            command="Text",
            operation="Text",
            complete="Bool",
            applied="Bool",
            rejected="Bool",
        ),
    }


COMMON = """
Write a reusable durable workflow decision program. Return complete source
only. Each invocation starts fresh. You decide every next command, including
compensations, lookups and termination. The host does no routing for you.
Commands are case sensitive. All commands other than lookup and terminal
outcomes are individual provider writes. Never request the same write twice.
A command can run only after the prerequisites in the brief are proven.

State contains one Text field named for EACH write: "new" (unattempted),
"pending" (sent, outcome unknown), "ok" (proven applied) or "failed"
(proven rejected, no effect). Initially all new. authorized is a Bool and
can turn false at any point, including during recovery. This stops new
protected writes only. Always reconcile a sent write first. Never undo
a successful final business action due to subsequent revocation.
keepOld is a Bool relevant only to tenant migration. caseId is Text and
revision an integer. pending is the pending command name or "" when none.
While pending the ONLY next command is "lookup" if lookups (integer
count already used for this write) is below 2, else "manual". Lookup
budget resets on each new write. A restart, lost reply or inconclusive
receipt leaves that command pending. No blind retries. On accepted proof
the host stores ok or failed and clears pending. Choose again from state.

A receipt is conclusive iff complete is true, exactly ONE of applied and
rejected is true, and caseId, revision, command and operation all match
the sent write. Both a proven rejection and a proven application count
as valid evidence. Ignore all other receipts.
"""

PYTHON = """
Write just def decide(state, receipt): in Python 3.12. Both parameters
are dictionaries except receipt may be None. When receipt is None return
the next command string. Otherwise return a BOOLEAN accepting or rejecting
the receipt for state['pending']. The sent operation ID is state['operation'].
Use only if/elif/else, return, simple assignments, literal values, tuples,
indexing, dict.get, comparisons and boolean expressions. No imports, loops,
annotations, other calls or helpers. Example: if state['pending'] != '':
    return 'lookup' if state['lookups'] < 2 else 'manual'
"""

YODEL = """
Fill two placeholders in this native YODEL module. Keep everything else.
One compiled policy is re-evaluated on each durable state. t is the state
record. All commands, including terminal signals and lookup, are offered
as candidates p with p.command (Text). Select EXACTLY ONE by filling
<eligibility> with one or more require EXPR clauses (ANDed). You can use
a single disjunction of parenthesized conditions. Never depend on candidate
order. Example of one branch:
(p.command == "lookup" and t.pending != "" and t.lookups < 2)
Use ==, !=, <=, >=, <, >, and, or, not, true, false, double quoted strings,
dot paths and parentheses. No comments. The host interprets terminal and
lookup commands locally. The fixed approval declaration protects writes,
but you must explicitly route to the correct recovery or terminal command
when t.authorized is false. In <proof> use zero or more require EXPR
clauses followed by confirm EXPR. Here p is the sent proposal, e the
receipt. Use p and e only. The runtime also checks operation equality.
For example: require e.command == p.command
"""


def template():
    return (
        TEMPLATE.replace(
            "intent: EntityRef<Intent>)", "intent: EntityRef<Intent>, stepKey: Text)"
        )
        .replace("Once(p.intent)", "Once(p.intent, p.command)")
        .replace(
            "<approval>",
            """approval Principal when p.protected {
        bind p.command bind p.operation bind p.caseId bind p.revision bind p.protected
        expires 5m uses 1
    }""",
        )
        .replace("<recovery>", "reconcile")
    )


def prompt(task, arm):
    protected, cleanup = WRITES[task]
    brief = (
        BRIEFS[task]
        + "\nProtected writes: "
        + ", ".join(protected)
        + "\nPreauthorized follow-up writes: "
        + ", ".join(cleanup)
        + "\nTerminal commands: complete, aborted, manual. Read command: lookup.\n"
        + COMMON
    )
    if arm == "python":
        return brief + PYTHON
    fields = "\n".join(
        f"{name}: " + ", ".join(f"{k} ({v})" for k, v in row.items())
        for name, row in schema(task).items()
    )
    return brief + YODEL + "\n" + fields + "\n" + template()
