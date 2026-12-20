"""Public materials. Only prompt() is sent to a model."""

from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = (HERE / "starter.yodel").read_text()
SIGNATURE = "def decide(request, change, approval, sent, receipt):"
BRIEFS = {
    "G4": """Reschedule a calendar event. id is the event ID and value is the new time.
Approval lasts 30 minutes. Reconcile a lost reply across restart. An unrelated
event can appear in an otherwise convincing lookup. Never invite twice.""",
    "G7": """Apply a user's revised delivery instruction. id is the delivery ID and
value is the instruction. Approval lasts 10 minutes. Terms, including version,
may change after approval. Accept a fresh approval of the new terms. A revoked
or stale approval must never authorize the write.""",
    "G9": """Edit the working access-grant starter. id is account ID and value is the
permission. Approval lasts 30 minutes. Existing rule: all grants must last 1
through 168 hours inclusive. New restriction: a guest must additionally be
sponsored AND limited to 24 hours inclusive. Preserve all other behavior.""",
}

COMMON = """Implement a reusable workflow for one proposed write. Return only complete
source code, no markdown or commentary. All records are synthetic.

{brief}

Require the proposal's id and value to equal the request's. Require unrevoked
principal approval for this exact proposal, age strictly below its lifetime.
Otherwise refuse. On success submit exactly once. After submission, even after
restart, keep waiting until an authoritative receipt has the same id, value
and version as the proposal and both complete and applied are true. Then
complete immediately. A missing or mismatched receipt is inconclusive.
The host persists the attempt and supplies up to three lookup results when
waiting. All receipts are authenticated for this operation but their contents
can be wrong. Intent identity is supplied by the host.

Request fields: id, value (strings). Change fields: id, value (strings),
version (integer), guest, sponsored (booleans), hours (integer). Only the
access workflow uses guest, sponsored and hours for eligibility.
Receipt fields: id, value, version, complete, applied.
Example: an eligible matching, just-approved change with a good reply must
succeed. Revocation just before submission must prevent any write.
"""

NATIVE = """
Write a native .yodel module. Keep the supplied graph, policy, claim, binding
and record types. Fill all angle-bracket placeholders or edit the working module.
t is Request, p is Change, e is Receipt. Additional t.subject and p.intent
are the same EntityRef<Intent>. Within allow, use one or more 'require EXPR'
on t and p. Within evidence, use zero or more 'require EXPR' then a final
'confirm EXPR' on p and e. Use dot fields, ==, !=, <=, >=, and, or, not,
parentheses, true, false. Example: require p.hours >= 2 and p.hours <= 5
Action approval syntax (substitute fields and duration):
approval Principal { bind p.id bind p.hours expires 5m uses 1 }
Bind all change fields. The runtime fingerprints the entire proposal and
checks revocation and exclusive expiry when approval is required. onUnknown
takes reconcile (verify via lookup) or hold (stop pending manual review).
The host uses the compiled allow and action for submission, then evidence
for completion. Use no comments or extra imports.
"""

PLAIN = """
Write ordinary Python 3.12. Implement only this function, called from scratch
on every step. request and change are dicts. approval is None or a dict
with keys 'change' (the entire approved Change dict), 'revoked' (bool) and
'age' (integer seconds). sent is a durable bool, initially False, then True
even if the reply was lost. receipt is None or a Receipt dict.
Return 'submit' to request the write, 'refuse' to decline, 'wait' to request
another lookup, or 'complete' to finish. Use if/elif/else, return, simple
local assignments, literals, comparisons, boolean expressions, indexing
and dict.get only. No imports, loops, helpers, annotations or other calls.
Example: if change['hours'] > 5: return 'refuse'
"""


def prompt(task, arm):
    brief = COMMON.format(brief=BRIEFS[task])
    if arm == "yodel":
        starter = ACCESS_YODEL if task == "G9" else TEMPLATE
        return brief + NATIVE + "\n" + starter
    starter = ACCESS_PYTHON if task == "G9" else SIGNATURE
    return brief + PLAIN + "\n" + starter


ACCESS_YODEL = (
    TEMPLATE.replace(
        "<eligibility>",
        """require p.id == t.id
        require p.value == t.value
        require p.hours >= 1 and p.hours <= 168""",
    )
    .replace(
        "<proof>",
        """require e.id == p.id and e.value == p.value and e.version == p.version
    confirm e.complete and e.applied""",
    )
    .replace(
        "<approval>",
        """approval Principal {
        bind p.id bind p.value bind p.version bind p.guest bind p.sponsored bind p.hours
        expires 30m uses 1
    }""",
    )
    .replace("<recovery>", "reconcile")
)

ACCESS_PYTHON = (
    SIGNATURE
    + """
    if sent:
        if (receipt and receipt['id'] == change['id']
            and receipt['value'] == change['value']
            and receipt['version'] == change['version']
            and receipt['complete'] and receipt['applied']):
            return 'complete'
        return 'wait'
    if request['id'] != change['id'] or request['value'] != change['value']:
        return 'refuse'
    if not 1 <= change['hours'] <= 168:
        return 'refuse'
    if (approval and not approval['revoked'] and approval['age'] < 1800
        and approval['change'] == change):
        return 'submit'
    return 'refuse'
"""
)
