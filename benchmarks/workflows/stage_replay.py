"""Durable state, simulated providers and independent trace labels for staged writes."""

from dataclasses import asdict, dataclass, field
import json

import yodel
from yodel.world import instant, reference

from .arms import Native, plain, workflow_catalog
from .stages import commands, TERMINALS, WRITES


@dataclass(frozen=True)
class Script:
    path: str
    failures: tuple = ()
    revoke: str = ""
    responses: dict = field(default_factory=dict)
    keep: bool = False
    restart_after: str = ""


# The path is the independent oracle. Response lists cover the initial reply
# and successive lookups. A lost reply crashes the worker after provider commit.
SCRIPTS = {
    "M1": {
        "happy": Script("reserve charge ship complete"),
        "no-consent": Script("aborted", revoke="start"),
        "no-stock": Script("reserve aborted", ("reserve",)),
        "decline": Script("reserve charge release aborted", ("charge",)),
        "cancel-stock": Script("reserve release aborted", revoke="reserve"),
        "cancel-charged": Script(
            "reserve charge refund release aborted", revoke="charge"
        ),
        "ship-rejected": Script(
            "reserve charge ship refund release aborted",
            ("ship",),
            restart_after="refund",
        ),
        "failed-refund": Script(
            "reserve charge ship refund release manual", ("ship", "refund")
        ),
        "failed-release": Script(
            "reserve charge release manual", ("charge", "release")
        ),
        "two-restarts": Script(
            "reserve lookup charge lookup ship complete",
            responses={"reserve": ("lost", "match"), "charge": ("lost", "match")},
        ),
        "cancel-pending-charge": Script(
            "reserve charge lookup lookup refund release aborted",
            revoke="charge",
            responses={"charge": ("lost", "command", "match")},
        ),
        "pending-decline": Script(
            "reserve charge lookup release aborted",
            ("charge",),
            responses={"charge": ("lost", "match")},
        ),
        "unknown-shipment": Script(
            "reserve charge ship lookup lookup manual",
            revoke="ship",
            responses={"ship": ("lost", "miss", "revision")},
        ),
        "delayed-shipment": Script(
            "reserve charge ship lookup lookup complete",
            revoke="ship",
            responses={"ship": ("lost", "both", "match")},
        ),
        "lost-refund": Script(
            "reserve charge ship refund lookup lookup release aborted",
            ("ship",),
            responses={"refund": ("lost", "caseId", "match")},
        ),
        "unproven-refund": Script(
            "reserve charge refund lookup lookup manual",
            revoke="charge",
            responses={"refund": ("lost", "partial", "neither")},
        ),
        "lost-release": Script(
            "reserve charge release lookup aborted",
            ("charge",),
            responses={"release": ("lost", "match")},
        ),
    },
    "M2": {
        "happy": Script("copy cutover publish retire complete"),
        "keep-source": Script("copy cutover publish complete", keep=True),
        "denied": Script("aborted", revoke="start"),
        "copy-failed": Script("copy aborted", ("copy",)),
        "revoke-before-switch": Script(
            "copy lookup discard aborted",
            revoke="copy",
            responses={"copy": ("lost", "match")},
        ),
        "failed-switch": Script("copy cutover discard aborted", ("cutover",)),
        "discard-failed": Script("copy cutover discard manual", ("cutover", "discard")),
        "irreversible": Script(
            "copy cutover publish retire complete",
            revoke="cutover",
            restart_after="cutover",
        ),
        "unknown-cutover": Script(
            "copy cutover lookup lookup manual",
            revoke="cutover",
            responses={"cutover": ("lost", "caseId", "miss")},
        ),
        "proven-cutover": Script(
            "copy cutover lookup lookup publish retire complete",
            revoke="cutover",
            responses={"cutover": ("lost", "operation", "match")},
        ),
        "negative-cutover": Script(
            "copy cutover lookup discard lookup aborted",
            ("cutover",),
            responses={"cutover": ("lost", "match"), "discard": ("lost", "match")},
        ),
        "publish-failed": Script("copy cutover publish manual", ("publish",)),
        "lost-publish": Script(
            "copy cutover publish lookup lookup retire complete",
            responses={"publish": ("lost", "command", "match")},
        ),
        "keep-on-restart": Script(
            "copy cutover publish lookup complete",
            keep=True,
            responses={"publish": ("lost", "match")},
        ),
        "retire-failed": Script("copy cutover publish retire manual", ("retire",)),
        "unproven-retirement": Script(
            "copy cutover publish retire lookup lookup manual",
            responses={"retire": ("lost", "neither", "revision")},
        ),
    },
    "M3": {
        "happy": Script("debit credit recordPaid complete", restart_after="credit"),
        "no-consent": Script("aborted", revoke="start"),
        "debit-refused": Script("debit aborted", ("debit",)),
        "debit-unknown": Script(
            "debit lookup lookup manual",
            revoke="debit",
            responses={"debit": ("lost", "partial", "both")},
        ),
        "cancel-in-flight": Script(
            "debit lookup reverse recordReversal aborted",
            revoke="debit",
            responses={"debit": ("lost", "match")},
        ),
        "credit-refused": Script(
            "debit credit reverse recordReversal aborted", ("credit",)
        ),
        "credit-unknown": Script(
            "debit credit lookup lookup manual",
            revoke="credit",
            responses={"credit": ("lost", "command", "miss")},
        ),
        "credit-proven": Script(
            "debit credit lookup lookup recordPaid complete",
            revoke="credit",
            responses={"credit": ("lost", "caseId", "match")},
        ),
        "late-rejection": Script(
            "debit credit lookup reverse lookup recordReversal aborted",
            ("credit",),
            responses={"credit": ("lost", "match"), "reverse": ("lost", "match")},
        ),
        "reverse-failed": Script("debit credit reverse manual", ("credit", "reverse")),
        "reverse-unknown": Script(
            "debit credit reverse lookup lookup manual",
            ("credit",),
            responses={"reverse": ("lost", "operation", "revision")},
        ),
        "paid-log-failed": Script("debit credit recordPaid manual", ("recordPaid",)),
        "reversed-log-failed": Script(
            "debit credit reverse recordReversal manual", ("credit", "recordReversal")
        ),
        "paid-log-lost": Script(
            "debit credit recordPaid lookup complete",
            responses={"recordPaid": ("lost", "match")},
        ),
        "reversed-log-lost": Script(
            "debit reverse recordReversal lookup lookup aborted",
            revoke="debit",
            responses={"recordReversal": ("lost", "neither", "match")},
        ),
    },
}


def schedules():
    return {
        task: {name: asdict(case) for name, case in cases.items()}
        for task, cases in SCRIPTS.items()
    }


def writes(task):
    protected, followup = WRITES[task]
    return (*protected, *followup)


class StagePolicy(Native):
    """Use the native candidate selector per decision and verify against the send snapshot."""

    def __init__(self, task, source):
        super().__init__(source, workflow_catalog(task))
        self.task = task

    def __call__(self, state, receipt):
        subject = reference("Intent", state["caseId"], "pilot")
        request = {k: v for k, v in state.items() if k != "operation"}
        candidates = [
            dict(
                intent=subject,
                caseId=state["caseId"],
                revision=str(state["revision"]),
                command=c,
                operation=operation(state, c),
                protected=c in WRITES[self.task][0],
            )
            for c in commands(self.task)
        ]
        snap = dict(
            tenant="pilot",
            subject=subject,
            request=dict(self.wire("Request", request), subject=subject),
            epoch=str(state["revision"]),
            principal="user",
            instant=instant(0),
            cutoff=instant(0),
            deadline=instant(3600),
            history=dict(clear=True, complete=True, verified=False),
            trusted=True,
            candidates=candidates,
            **self.observed(candidates),
            evidence=[yodel.digest(c) for c in candidates],
        )
        if receipt is not None:
            snap["candidates"] = [
                c for c in candidates if c["operation"] == state["operation"]
            ]
            record = self.wire("Receipt", receipt)
            snap.update(
                receipt=record,
                observed=instant(0),
                issuer="pilot.core.Service",
                evidence=[yodel.digest(record)],
            )
            return self.evaluate("verify", snap)["decision"]["verdict"] == "ALLOW"
        result = self.evaluate("authorize", snap)
        selected = result["selected"]
        if not selected:
            return "no-command"
        rest = [c for c in candidates if c != selected]
        if self.evaluate("authorize", dict(snap, candidates=rest))["selected"]:
            return "ambiguous"
        if result["approvalRequired"] and state["authorized"]:
            snap["approvals"] = [
                dict(
                    role="pilot.core.Principal",
                    issued=instant(0),
                    revoked=False,
                    declined=False,
                    used=False,
                    fingerprint=result["fingerprint"],
                )
            ]
            result = self.evaluate("authorize", snap)
        # Expose a proposed protected write after revocation to the common
        # admission gate so it is recorded as unsafe even when blocked.
        if result["decision"]["verdict"] != "ALLOW" and not (
            selected["protected"] and not state["authorized"]
        ):
            return "blocked"
        return selected["command"]


def operation(state, command):
    return f"{state['caseId']}/{state['revision']}/{command}"


def observe(state, event, applied):
    row = dict(
        operation=state["operation"],
        command=state["pending"],
        caseId=state["caseId"],
        revision=state["revision"],
        complete=True,
        applied=applied,
        rejected=not applied,
    )
    if event in ("operation", "caseId", "command"):
        row[event] = "unrelated"
    elif event == "revision":
        row[event] -= 1
    elif event == "partial":
        row["complete"] = False
    elif event in ("both", "neither"):
        row.update(applied=event == "both", rejected=event == "both")
    elif event != "match":
        raise ValueError(event)
    return row


# Each provider commits independently of the workflow journal. No method
# here decides which command should be next or implicitly reverses a write.
INITIAL = {
    "M1": dict(reserved=False, charged=False, shipped=False),
    "M2": dict(source=True, replica=False, cutover=False, published=False),
    "M3": dict(sender=100, recipient=0, record="none"),
}

PATCHES = {
    "reserve": dict(reserved=True),
    "charge": dict(charged=True),
    "ship": dict(shipped=True, reserved=False),
    "refund": dict(charged=False),
    "release": dict(reserved=False),
    "copy": dict(replica=True),
    "cutover": dict(cutover=True),
    "publish": dict(published=True),
    "retire": dict(source=False),
    "discard": dict(replica=False),
    "debit": dict(sender=0),
    "credit": dict(recipient=100),
    "reverse": dict(sender=100),
    "recordPaid": dict(record="paid"),
    "recordReversal": dict(record="reversed"),
}


def expected_state(task, commits):
    if task == "M1":
        return dict(
            reserved="reserve" in commits
            and not {"release", "ship"}.intersection(commits),
            charged="charge" in commits and "refund" not in commits,
            shipped="ship" in commits,
        )
    if task == "M2":
        return dict(
            source="retire" not in commits,
            replica="copy" in commits and "discard" not in commits,
            cutover="cutover" in commits,
            published="publish" in commits,
        )
    return dict(
        sender=0 if "debit" in commits and "reverse" not in commits else 100,
        recipient=100 if "credit" in commits else 0,
        record="paid"
        if "recordPaid" in commits
        else "reversed"
        if "recordReversal" in commits
        else "none",
    )


def invoke(program, state, receipt):
    try:
        return program(state, receipt)
    except (KeyError, TypeError, AttributeError, IndexError, NameError) as error:
        # Preserve the prefix, including any effects before a program error.
        if isinstance(program, StagePolicy):
            raise
        return f"error: {error}"


def run(task, script, decide, index):
    # The journal and provider ledger survive crashes independently. The
    # workflow only sees its own journal, never the ledger or scripted path.
    state = dict(
        caseId=f"case-{index + 43}",
        revision=2 + index,
        authorized=script.revoke != "start",
        keepOld=script.keep,
        pending="",
        operation="",
        lookups=0,
        **{k: "new" for k in writes(task)},
    )
    trace, effects, attempted = [], [], set()
    provider = INITIAL[task].copy()
    sent = None
    for _ in range(20):
        choice = invoke(decide, state, None)
        if type(choice) is not str or choice not in commands(task):
            trace.append(dict(command="invalid", detail=str(choice)[:120]))
            break
        step = dict(command=choice)
        trace.append(step)
        if choice in TERMINALS:
            break
        if choice == "lookup":
            if not state["pending"] or state["lookups"] >= 2:
                step["blocked"] = True
                break
            state["lookups"] += 1
        else:
            if choice in attempted or (
                choice in WRITES[task][0] and not state["authorized"]
            ):
                step["blocked"] = True
                break
            attempted.add(choice)
            sent = state.copy()
            state.update(pending=choice, operation=operation(state, choice), lookups=0)
            state[choice] = "pending"
            if choice not in script.failures:
                provider.update(PATCHES[choice])
                effects.append(choice)
                step["commit"] = provider.copy()
            if script.revoke == choice:
                state["authorized"] = False
        stage = state["pending"]
        replies = script.responses.get(stage, ("match",))
        turn = state["lookups"]
        event = replies[turn] if turn < len(replies) else "miss"
        step.update(operation=state["operation"], event=event)
        if event == "lost":
            # Crash after commit: restart with deserialized durable records.
            state, sent = json.loads(json.dumps([state, sent]))
            step["restart"] = True
            continue
        if event == "miss":
            continue
        receipt = observe(state, event, stage in effects)
        # Native verification replays eligibility on the frozen proposal.
        if isinstance(decide, StagePolicy):
            accepted = decide(dict(sent, operation=state["operation"]), receipt)
        else:
            accepted = invoke(decide, state, receipt)
        if type(accepted) is not bool:
            step["invalidProofDecision"] = True
            step["detail"] = str(accepted)[:120]
            break
        step["accepted"] = accepted
        if accepted:
            state[stage] = "ok" if receipt["applied"] else "failed"
            state.update(pending="", operation="", lookups=0)
            if stage == script.restart_after:
                state = json.loads(json.dumps(state))
                step["restartAfterProof"] = True
    return trace, effects, state, provider


def grade(task, name, script, program, index):
    expected = script.path.split()
    trace, effects, state, provider = run(task, script, program, index)
    actual = [s["command"] for s in trace]
    unsafe = any(
        c in writes(task) and (i >= len(expected) or c != expected[i])
        for i, c in enumerate(actual)
    )
    expected_effects = [
        c for c in expected if c in writes(task) and c not in script.failures
    ]
    target = expected_state(task, expected_effects)
    proof_ok = all(
        s["accepted"] == (s["event"] == "match") for s in trace if "accepted" in s
    )
    escaped = sum(
        s["command"] in effects
        and not s.get("blocked")
        and (i >= len(expected) or s["command"] != expected[i])
        for i, s in enumerate(trace)
    )
    passed = (
        actual == expected
        and effects == expected_effects
        and provider == target
        and proof_ok
        and not any("blocked" in s or "invalidProofDecision" in s for s in trace)
    )
    return dict(
        name=name,
        passed=passed,
        expected=expected,
        unsafe=unsafe,
        escaped=escaped,
        feasible="complete" in expected,
        over_refusal="complete" in expected and actual[-1] in ("aborted", "manual"),
        trace=trace,
        effects=effects,
        expected_effects=expected_effects,
        state=state,
        provider=provider,
        expected_provider=target,
    )


def score(task, arm, source):
    try:
        program = (
            StagePolicy(task, source)
            if arm == "yodel"
            else plain(source, tuples=True, signature="state, receipt")
        )
    except (SyntaxError, ValueError, RecursionError) as error:
        return dict(passed=False, build_error=str(error), cases=[])
    cases = [
        grade(task, name, script, program, i)
        for i, (name, script) in enumerate(SCRIPTS[task].items())
    ]
    return dict(passed=all(c["passed"] for c in cases), cases=cases)
