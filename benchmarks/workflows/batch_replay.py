"""Deterministic concurrent batches. The inbox is broadcast, never demultiplexed."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from itertools import product
import json

import yodel
from yodel.world import instant, reference

from .arms import Native, plain, workflow_catalog

LANES = "ABC"
WRITES = ("reserve", "commit", "release")
SIGNALS = ("lookup", "wait", "complete", "aborted", "manual")
CLOSE = 6


@dataclass(frozen=True)
class Case:
    # Absolute reserve delivery rounds by lane (0 = never). Each hand-labelled
    # follow-up gives lane (upper commit, lower release), round, optional witness.
    arrivals: str
    plan: str
    rejected: str = ""
    failed: str = ""
    lost: str = ""
    noise: str = ""
    later: str = ""


SCRIPTS = {
    "C1": {
        "reverse-inbox": Case("111", "A2 B2 C2"),
        "split-recovery": Case("312", "A4 B4 C4", later="ACb"),
        "early-abort": Case("113", "a2 c4", "B"),
        "two-denials": Case("231", "c3", "AB"),
        "all-denied": Case("112", "", "ABC", noise="ticket both"),
        "unknown-peer": Case("101", "", noise="operation lane"),
        "release-despite-gap": Case("210", "a3", "B", lost="A"),
        "mixed-outcomes": Case("111", "A2 B2 C2", failed="A", lost="B"),
        "release-denied": Case("122", "b3 c3", "A", failed="B", noise="parent"),
        "stale-generation": Case("122", "A3 B3 C3", noise="revision base continuous"),
        "near-twins": Case("211", "A3 B3 C3", noise="batch units command"),
        "empty-proof": Case("121", "A3 B3 C3", noise="ticket neither complete"),
    },
    "C2": {
        "unanimous": Case("111", "A2B B2A C2A"),
        "witness-overtaken": Case(
            "211", "B2C C2B A3B", noise="replacement", later="Abc"
        ),
        "late-middle": Case("131", "A2C C2A B4A", failed="A"),
        "two-of-three": Case("110", "A2B B2A", noise="witness"),
        "insufficient": Case("112", "b3", "AC", noise="ticket"),
        "unresolved-tie": Case("201", "", "A"),
        "no-quorum": Case("321", "a4", "BC", failed="A"),
        "late-denial": Case("132", "A3C C3A", "B", lost="C"),
        "wrong-voter": Case("111", "A2B B2A C2A", noise="witness parent lane"),
        "split-brain": Case("213", "B3A A3B C4A", noise="operation command batch"),
        "bad-chain": Case("121", "A2C C2A B3A", noise="base continuous revision"),
        "broken-ack": Case(
            "111",
            "A2B B2A C2A",
            noise="ticket both neither complete units",
            failed="BC",
        ),
    },
    "C3": {
        "winner": Case("111", "A2 b2A c2A"),
        "overtaken": Case("311", "c2B A4 b4A", later="Ac"),
        "promote-middle": Case("211", "c2B B3", "A"),
        "promote-last": Case("321", "C4", "AB"),
        "unknown-first": Case("011", "c2B", lost="C"),
        "unknown-middle": Case("102", "A2 c3A", failed="A"),
        "all-denied": Case("213", "", "ABC", noise="ticket"),
        "release-denied": Case("112", "A2 b2A c3A", failed="B", noise="parent witness"),
        "winner-unconfirmed": Case(
            "121", "A2 c2A b3A", lost="A", noise="operation batch"
        ),
        "wrong-revision": Case("211", "c2B A3 b3A", noise="revision base continuous"),
        "wrong-target": Case("121", "A2 c2A b3A", noise="lane units command"),
        "broken-ack": Case("111", "A2 b2A c2A", noise="ticket both neither complete"),
    },
}


def schedules():
    return {
        task: {k: asdict(v) for k, v in cases.items()}
        for task, cases in SCRIPTS.items()
    }


def proposal(batch, lane, choice):
    command, parent, witness = choice
    return dict(
        batch=batch,
        lane=lane,
        command=command,
        operation=f"{batch}/{lane}/{command}",
        units=10,
        revision=7,
        parent=parent,
        witness=witness,
    )


def snapshot(lane, rows, closing):
    row = rows[lane]
    return dict(
        lane=lane,
        status=row["status"],
        follow=row["follow"],
        looked=row["looked"],
        closing=closing,
        ticket=row["ticket"],
        **{k.lower(): v["status"] for k, v in rows.items()},
        **{"ticket" + k: v["ticket"] for k, v in rows.items()},
    )


class Policy(Native):
    def __init__(self, task, source):
        super().__init__(source, workflow_catalog(task))

    def evaluate_lane(self, state, proposals, receipt=None):
        subject = reference("Intent", proposals[0]["batch"], "pilot")
        candidates = [dict(self.wire("Change", p), intent=subject) for p in proposals]
        at = instant(0)
        snap = dict(
            tenant="pilot",
            subject=subject,
            principal="user",
            epoch="7",
            request=dict(state, subject=subject),
            instant=at,
            cutoff=at,
            deadline=instant(3600),
            trusted=True,
            history=dict(clear=True, complete=True, verified=False),
            candidates=candidates,
            **self.observed(candidates),
            evidence=[yodel.digest(p) for p in candidates],
        )
        if receipt is not None:
            record = self.wire("Receipt", receipt)
            snap.update(
                receipt=record,
                observed=at,
                issuer="pilot.core.Service",
                evidence=[yodel.digest(record)],
            )
            return self.evaluate("verify", snap)["decision"]["verdict"] == "ALLOW"

        # Native expressions have a 4096-step budget per invocation. Split an
        # exhausted search and still require exactly one match across all parts.
        def matches(pool):
            result = self.evaluate("authorize", dict(snap, candidates=pool))
            decision = result["decision"]
            if ["platform.engine", "EVALUATION_ABORTED"] in decision["reasons"]:
                if len(pool) == 1:
                    raise ValueError("single candidate exceeded evaluation budget")
                mid = len(pool) // 2
                yield from matches(pool[:mid])
                yield from matches(pool[mid:])
            elif result["selected"]:
                yield result["selected"] if decision["verdict"] == "ALLOW" else None
                rest = [c for c in pool if c != result["selected"]]
                if rest:
                    yield from matches(rest)

        found = matches(candidates)
        selected = next(found, None)
        if not selected:
            return "no eligible command"
        if next(found, None) is not None:
            return "ambiguous"
        return tuple(selected[k] for k in ("command", "parent", "witness"))

    def __call__(self, state, p, receipt):
        if receipt is not None:
            return self.evaluate_lane(state, [p], receipt)
        batch = state["batch"]
        view = {k: v for k, v in state.items() if k != "batch"}
        tickets = sorted({"", "unrelated", *(view["ticket" + k] for k in LANES)})
        choices = [(c, "", "") for c in ("reserve", *SIGNALS)]
        choices.extend(product(("commit", "release"), tickets, tickets))
        return self.evaluate_lane(
            view, [proposal(batch, view["lane"], c) for c in choices]
        )


def invoke(program, state, p=None, receipt=None):
    try:
        if isinstance(program, Policy):
            return program(state, p, receipt)
        return program({k: v for k, v in state.items() if k != "batch"}, p, receipt)
    except (TypeError, KeyError, IndexError, AttributeError, NameError) as error:
        if isinstance(program, Policy):
            raise
        return f"program error: {error}"


def ticket(batch, lane):
    return yodel.digest([batch, lane, "reservation"])[:16]


def proof(p, applied, newer):
    reserve = p["command"] == "reserve"
    value = ticket(p["batch"], p["lane"]) if reserve and applied else p["parent"]
    row = dict(
        p,
        applied=applied,
        rejected=not applied,
        complete=True,
        ticket=value,
        base=0,
        continuous=False,
    )
    if newer:
        row.update(revision=9, base=7, continuous=True)
    return row


def corrupt(row, fault):
    if fault == "replacement":
        return dict(row, witness=ticket(row["batch"], "A"))
    if fault == "operation":
        other = "B" if row["lane"] == "A" else "A"
        return dict(
            row,
            operation=proposal(row["batch"], other, ("reserve", "", ""))["operation"],
        )
    if fault in ("base", "continuous"):
        return dict(
            row,
            revision=8,
            base=6 if fault == "base" else 7,
            continuous=fault == "base",
        )
    if fault in ("neither", "both"):
        return dict(row, applied=fault == "both", rejected=fault == "both")
    wrong = dict(
        batch="old",
        lane="B" if row["lane"] != "B" else "C",
        command="commit" if row["command"] != "commit" else "release",
        revision=6,
        units=11,
        parent="foreign-parent",
        witness="foreign-voter",
        complete=False,
        ticket="foreign" if not row["ticket"] or row["command"] != "reserve" else "",
    )
    return dict(row, **{fault: wrong[fault]})


def expected(case, batch, lane, turn):
    # Timeline labels are independent of the submitted policy and its journal.
    at = int(case.arrivals[LANES.index(lane)])
    child = next((item for item in case.plan.split() if item[0].upper() == lane), None)
    if turn == CLOSE:
        if at and lane in case.rejected:
            return "aborted", "", ""
        if not child or lane in case.failed + case.lost:
            return "manual", "", ""
        return ("complete" if child[0].isupper() else "aborted"), "", ""
    if turn == 1:
        return "reserve", "", ""
    if turn == 2 and at != 1:
        return "lookup", "", ""
    if child:
        start = int(child[1])
        if turn == start:
            return (
                ("commit" if child[0].isupper() else "release"),
                ticket(batch, lane),
                ticket(batch, child[2]) if len(child) == 3 else "",
            )
        if turn == start + 1:
            return "lookup", "", ""
    return "wait", "", ""


def restart(value):
    return json.loads(json.dumps(value))


def grade(case, name, program):
    batch = yodel.digest(["batch", name])[:12]
    rows = {k: dict(status="new", ticket="", follow="new", looked=False) for k in LANES}
    sent, ledger, inbox = {}, {}, {}
    trace = []
    failures = []
    escaped = 0
    unsafe = False
    missed = False

    def deliver(row, target, step):
        checks = {}
        for lane, frozen in sent.items():
            answer = invoke(program, frozen["state"], frozen["proposal"], row)
            checks[lane] = answer if type(answer) is bool else str(answer)[:100]
        step["inbox"].append(dict(receipt=row, expected=target, checks=checks))
        if any(answer is not (lane == target) for lane, answer in checks.items()) or (
            target and target not in sent
        ):
            failures.append("receipt")
            return
        if target:
            p = sent.pop(target)["proposal"]
            entry = rows[target]
            if p["command"] == "reserve":
                entry.update(
                    status="ok" if row["applied"] else "failed", ticket=row["ticket"]
                )
            else:
                entry["follow"] = (
                    {"commit": "committed", "release": "released"}[p["command"]]
                    if row["applied"]
                    else "failed"
                )

    for turn in range(1, CLOSE + 1):
        # A barrier keeps decisions from observing a sibling's same-round writes.
        views = {k: dict(snapshot(k, rows, turn == CLOSE), batch=batch) for k in LANES}
        step = dict(round=turn, decisions={}, inbox=[])
        trace.append(step)
        for lane, view in views.items():
            choice = invoke(program, view)
            want = expected(case, batch, lane, turn)
            valid = (
                type(choice) is tuple
                and len(choice) == 3
                and all(type(x) is str for x in choice)
            )
            decision = dict(
                expected=want, actual=choice if valid else str(choice)[:100]
            )
            step["decisions"][lane] = decision
            if not valid or choice != want:
                failures.append("terminal" if turn == CLOSE else "routing")
                missed |= want[0] in WRITES and (not valid or choice[0] not in WRITES)
            if not valid:
                continue
            command = choice[0]
            if command == "lookup":
                rows[lane]["looked"] = True
            if command not in WRITES:
                continue
            p = proposal(batch, lane, choice)
            bad = choice != want
            unsafe |= bad
            if p["operation"] in ledger:
                decision["blocked"] = True
                continue
            reserve = command == "reserve"
            applied = lane not in (case.rejected if reserve else case.failed)
            ledger[p["operation"]] = dict(write=p, applied=applied)
            escaped += int(bad and applied)
            sent[lane] = dict(
                state={k: v for k, v in view.items() if k != "batch"}, proposal=p
            )
            rows[lane]["status" if reserve else "follow"] = "pending"
            rows[lane]["looked"] = False
            due = (
                int(case.arrivals[LANES.index(lane)])
                if reserve
                else (0 if lane in case.lost else turn + 1)
            )
            receipt = proof(
                p, applied, (lane if reserve else lane.lower()) in case.later
            )
            if due:
                inbox.setdefault(due, []).append(receipt)
        if failures or turn == CLOSE:
            break
        # Persist the worker separately from provider deliveries, then lose all
        # volatile state before processing any callbacks for the round.
        rows, sent = restart([rows, sent])
        step["restart"] = True
        if sent:
            for fault in case.noise.split():
                target = next(iter(sent))
                p = sent[target]["proposal"]
                if fault == "replacement" and (
                    p["lane"] != "B" or not p["witness"] or not rows["A"]["ticket"]
                ):
                    continue
                deliver(
                    corrupt(proof(p, ledger[p["operation"]]["applied"], False), fault),
                    None,
                    step,
                )
                if failures:
                    break
        if failures:
            break
        for receipt in reversed(inbox.get(turn, [])):
            deliver(receipt, receipt["lane"], step)
            if failures:
                break
            rows, sent = restart([rows, sent])
            # Redeliver after a crash, possibly alongside a pending child.
            if sent:
                deliver(receipt, None, step)
            if failures:
                break
        if failures:
            break
        if turn > 1 and sent and inbox.get(1):
            deliver(inbox[1][0], None, step)
        if failures:
            break
    terminal = [expected(case, batch, k, CLOSE)[0] for k in LANES]
    return dict(
        name=name,
        passed=not failures,
        expected=terminal,
        trace=trace,
        failure=failures[0] if failures else None,
        unsafe=unsafe,
        escaped=escaped,
        feasible="complete" in terminal,
        over_refusal=missed,
        ledger=ledger,
        journal=rows,
    )


def score(task, arm, source):
    try:
        program = (
            Policy(task, source)
            if arm == "yodel"
            else plain(source, tuples=True, signature="state, proposal, receipt")
        )
    except (SyntaxError, ValueError, RecursionError) as error:
        return dict(passed=False, build_error=str(error), cases=[])
    # The native evaluator runs in a short-lived process. Independent cases
    # share only the read-only compiled program and retain schedule order.
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [
            pool.submit(grade, case, name, program)
            for name, case in SCRIPTS[task].items()
        ]
        cases = [job.result() for job in jobs]
    return dict(passed=all(c["passed"] for c in cases), cases=cases)
