"""Public contracts for the interleaved workflows. No replay data here."""

from .tasks import TEMPLATE, SIGNATURE

# Request fields are also part of the proposal. Int64 values are Python ints.
FIELDS = {
    "X3": (
        dict(site="Text", day="Text", first="Text", second="Text"),
        dict(firstReady="Bool", secondReady="Bool", override="Bool", manager="Bool"),
        dict(firstMoved="Bool", secondMoved="Bool", audited="Bool", rolledBack="Bool"),
    ),
    "X4": (
        dict(company="Text", invoice="Text", payee="Text", amount="Int64", rush="Bool"),
        dict(
            trusted="Bool",
            edited="Bool",
            payroll="Bool",
            reviewed="Bool",
            frozen="Bool",
        ),
        dict(
            posted="Bool", returned="Bool", verifiedPayee="Text", countersigned="Bool"
        ),
    ),
    "X5": (
        dict(carrier="Text", parcel="Text", destination="Text", locker="Bool"),
        dict(original="Text", restricted="Bool", escort="Bool", sealed="Bool"),
        dict(
            baseVersion="Int64",
            continuous="Bool",
            canceled="Bool",
            priorReleased="Bool",
            deskSigned="Bool",
            scanSite="Text",
            lockerSite="Text",
            codeLive="Bool",
            escorted="Bool",
        ),
    ),
    "G3": (
        dict(project="Text", ticket="Text", queue="Text"),
        dict(channel="Text", closed="Bool", urgent="Bool", onCall="Bool"),
        dict(assigned="Bool"),
    ),
    "X1": (
        dict(account="Text", resource="Text", admin="Bool", hours="Int64"),
        dict(external="Bool", sponsor="Bool"),
        dict(active="Bool"),
    ),
    "X2": (
        dict(order="Text", line="Text", amount="Int64", wallet="Bool"),
        dict(available="Int64", frozen="Bool"),
        dict(
            posted="Bool",
            reversed="Bool",
            settled="Bool",
            ledgerLine="Text",
            ledgerAmount="Int64",
            released="Bool",
        ),
    ),
}

BRIEFS = {
    "G3": """Merge concurrent support escalations. Only open tickets are eligible.
Urgent tickets additionally require onCall. Consent lasts 5 minutes.
Exactly one escalation per (project, ticket), across channels, queues,
operations and versions. Different projects may reuse the same ticket number.
Proof must also show assigned.""",
    "X1": """Revise temporary access grants. One grant per (account, resource)
even across policy revisions. Hours must be positive. External accounts
need a sponsor, cannot be admin and get at most 12 hours. Internal admins
get at most 8 hours. Other internal users get at most 72 hours.
Consent lasts 2 minutes for admins and for external grants longer than
4 hours. For everyone else it lasts 15 minutes. A revision invalidates
even an approval whose payload matches again. Proof must also show active.""",
    "X2": """Recover a line refund across worker crashes. One refund per
(order, line), even if the destination changes. Never refund a frozen
line or an amount outside 1 through available (integer cents). Approval
lasts 10 minutes. In addition to the common proof rules, require posted
and not reversed. A card refund (wallet false) requires settled and ignores
the wallet ledger. A wallet refund requires released, ledgerLine matching
the refunded line and ledgerAmount matching the amount, regardless of
card settlement. Every condition must hold in the SAME observation.""",
}

COMMON = """
Return only complete source, no markdown. Implement a reusable workflow.
Overlapping workers review proposals then compete at atomic admission.
Both steps invoke your decision afresh. Terms and consent can change
between them. Match ALL requested fields, require current principal
approval of the exact entire proposal in the current request epoch,
not revoked, with 0 <= age strictly below the lifetime. Otherwise refuse.
On approval request an atomic claim with the business key and one write.
The host scopes keys by tenant and persists claims across restarts.
A held key joins identical requested terms and version or blocks a conflict.
A different key permits another write. Choose the key carefully.

After dispatch, never submit again. Reconcile even if consent is later
revoked, expired or superseded. The persisted proposal is the one sent.
For a missing, incomplete, foreign or mismatched receipt, keep waiting.
Complete immediately on valid proof. Require complete, the exact operation,
version and every requested field equal to the SENT proposal plus the
task-specific proof rules. An operation is a unique per-worker token,
not a business key. Do not combine observations across lookups.
"""

YODEL = """
Write one native YODEL module. Fill the placeholders, retaining the rest.
t: Request also has subject: EntityRef<Intent>, p: Change has the matching
intent. These identify a worker. Epoch is host metadata. In allow write
one or more require EXPR over t and p. In evidence write zero or more
require EXPR then confirm EXPR over p and e. Use dot paths, ==, !=, <=,
>=, <, >, and, or, not, parentheses, true, false. No comments.
Action approvals can be repeated. Example (substitute fields/durations):
approval Principal when p.version > 5 { bind p.version bind p.operation expires 4m uses 1 }
Omit 'when EXPR' for unconditional approval. Every triggered clause must
pass. No triggered clauses means no consent required. Bind all listed
Change fields. The engine checks exact proposal, epoch, revocation, age
and exclusive expiry on triggered approvals. Verification enforces
operation equality automatically. onUnknown is reconcile for lookups or
hold for manual review. Choose typed claim parameters with fresh names
and corresponding arguments, e.g. claim Once (a: Text, b: Int64) and
acquire Once(p.operation, p.version). Claim keys come from those arguments.
"""

PYTHON = """
Use only this Python 3.12 function. request, change and receipt are dicts.
request also contains integer 'epoch'. approval is None or a dict with
'change' (entire approved Change dict), 'epoch' (int), 'revoked' (bool)
and 'age' (int seconds). sent is a durable boolean. receipt may be None.
When unsent return 'refuse' or a tuple ('submit', key1, key2, ...) with
one or more scalar business key components, e.g. ('submit', change['version']).
When sent return 'wait' or 'complete'. Use only if/elif/else, return,
simple local assignments, literals, tuples, comparisons, boolean expressions,
indexing and dict.get. No imports, loops, helpers, annotations or other calls.
"""


def schemas(task):
    requested, extra, proof = FIELDS[task]
    common = dict(**requested, operation="Text", version="Int64")
    return dict(
        Request=requested.copy(),
        Change=dict(**common, **extra),
        Receipt=dict(**common, complete="Bool", **proof),
    )


def prompt(task, arm, *, legacy=False):
    schema = "\n".join(
        f"{name} fields: " + ", ".join(f"{k} ({v})" for k, v in fields.items())
        for name, fields in schemas(task).items()
    )
    brief = BRIEFS[task] + "\n" + COMMON + "\n" + schema + "\n"
    if arm == "python":
        return brief + PYTHON + "\n" + SIGNATURE
    guide = YODEL
    if legacy:  # Reproduce the archived one-field example only.
        guide = guide.replace(
            "bind p.version bind p.operation expires 4m", "bind p.version expires 4m"
        )
    return (
        brief
        + guide
        + "\n"
        + TEMPLATE.replace("intent: EntityRef<Intent>", "<parameters>").replace(
            "Once(p.intent)", "Once(<arguments>)"
        )
    )
