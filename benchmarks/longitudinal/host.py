"""Deterministic host for the refund agent: journal, supervisor and provider.

Both arms run on this host. It carries out every well-formed command and records
it, including unsafe ones. It must never enforce a rule from the ledger, or a
broken policy would look correct. Keep this file out of the agent's repository,
because it shows what later revisions add.

A script describes one case:

    revision     policy version in force
    refund       changes to the default refund
    returned     return record, None, or omitted for a complete return
    approvals, operations, receipts, reversals
                 records that exist before the run starts
    answers      supervisor replies, one per request: (delay, "granted" or
                 "declined"). With none left, the supervisor never replies
    provider     operation id -> dict(reply, then, lookups)
                     reply    "accepted" (default) or "lost"
                     then     [(delay, "receipt" or "reversal", fields)]
                     lookups  one list of receipt fields per lookup. An empty or
                              missing list is an inconclusive lookup
    events       [(minute, "refund" | "returned" | "revoke", value)]

Operations are numbered op-1, op-2 and so on, including any that already exist.
Approvals are numbered ap-1, ap-2 and so on. Delays in `then` run from the moment
the operation is sent, or from minute 0 if it already exists.
"""

import json

from .refund import LAST, contract

LOOKUP_MINUTES = 5
STEPS = 60
TERMS = {"order": str, "line": str, "amount": int, "destination": str}
SCRIPT = {
    "revision",
    "refund",
    "returned",
    "approvals",
    "operations",
    "receipts",
    "reversals",
    "answers",
    "provider",
    "events",
}


class ScriptError(ValueError):
    """The script is wrong. Never blame the submission for this."""


class CommandError(ValueError):
    """The submission returned something the host cannot carry out."""


def copy(value):
    # A JSON round trip also stands in for a process restart.
    return json.loads(json.dumps(value))


class Host:
    def __init__(self, script):
        script = copy(script)
        if unknown := script.keys() - SCRIPT:
            raise ScriptError(f"unknown keys: {sorted(unknown)}")
        self.revision = script["revision"]
        if self.revision not in range(LAST + 1):
            raise ScriptError(f"unknown revision: {self.revision}")
        self.provider = script.get("provider", {})
        self.answers = script.get("answers", [])
        self.now = 0
        self.queue = []
        self.serial = 0
        self.count = 0
        self.trace = []
        refund = dict(
            order="order-1",
            line="line-1",
            paid=80_00,
            method="card",
            destination="card-1",
        )
        refund.update(script.get("refund", {}))
        self.state = dict(
            refund=self.known("refund", refund),
            returned=self.known(
                "returned",
                script.get(
                    "returned",
                    dict(order=refund["order"], line=refund["line"], complete=True),
                ),
            ),
            approvals=[self.known("approval", a) for a in script.get("approvals", [])],
            operations=[
                self.known("operation", o) for o in script.get("operations", [])
            ],
            receipts=[],
            reversals=[],
        )
        for op in self.state["operations"]:
            self.follow(op)
        for kind in ("receipt", "reversal"):
            for fields in script.get(kind + "s", []):
                op = self.operation(fields.get("operation"))
                if op is None:
                    raise ScriptError(f"{kind} needs an existing operation")
                self.arrive(kind, op, fields)
        for at, kind, value in script.get("events", []):
            if kind not in ("refund", "returned", "revoke"):
                raise ScriptError(f"unknown event: {kind}")
            self.schedule(at, kind, value)

    # Records ----------------------------------------------------------------

    def known(self, kind, record):
        """Reject a field that this revision has not introduced."""
        if record is None:
            return None
        fields = contract(self.revision)
        # The contents of an unsupported receipt format are undocumented.
        opaque = kind == "receipt" and (
            record["schema"] not in (1, 2)
            or (record["schema"] == 2 and "receipt.money" not in fields)
        )
        extra = [f for f in record if f"{kind}.{f}" not in fields]
        if extra and not opaque:
            raise ScriptError(f"V{self.revision} has no {kind} field {extra}")
        return record

    def operation(self, name):
        return next((o for o in self.state["operations"] if o["id"] == name), None)

    def receipt(self, op, fields):
        """Fill in a truthful, final receipt. The script overrides any field."""
        self.count += 1
        base = {k: op[k] for k in ("order", "line", "destination")}
        base.update(schema=fields.get("schema", 1), operation=op["id"])
        if base["schema"] == 2:
            base.update(
                money=dict(value=op["amount"], currency="USD"),
                state="SETTLED",
                settlement=dict(trace="", walletCredit=""),
            )
        else:
            base.update(amount=op["amount"], final=True)
            for since, name in ((2, "trace"), (3, "walletCredit")):
                if self.revision >= since:
                    base[name] = ""
        if self.revision >= 5:
            base.update(posting=f"posting-{self.count}", closed=False)
        if self.revision >= 7:
            base["unknownAmount"] = False
        for name, value in fields.items():
            if isinstance(value, dict) and isinstance(base.get(name), dict):
                base[name].update(value)
            else:
                base[name] = value
        return self.known("receipt", base)

    def arrive(self, kind, op, fields):
        if kind == "receipt":
            self.state["receipts"].append(self.receipt(op, fields))
        elif kind == "reversal":
            record = dict(operation=op["id"], final=True)
            record.update(fields)
            if not {"posting", "amount"} <= record.keys():
                raise ScriptError("a reversal needs a posting and an amount")
            self.state["reversals"].append(self.known("reversal", record))
        else:
            raise ScriptError(f"unknown provider record: {kind}")

    # Time -------------------------------------------------------------------

    def schedule(self, at, kind, value):
        # The serial number keeps events at the same minute in script order.
        self.serial += 1
        self.queue.append((at, self.serial, kind, value))

    def follow(self, op):
        plan = self.provider.get(op["id"], {})
        for delay, kind, fields in plan.get("then", []):
            self.schedule(self.now + delay, "provider", [kind, op["id"], fields])

    def deliver(self):
        """Apply everything due by now. Return whether anything arrived."""
        due = sorted(e for e in self.queue if e[0] <= self.now)
        self.queue = [e for e in self.queue if e[0] > self.now]
        for _, _, kind, value in due:
            if kind == "refund":
                self.state["refund"].update(value)
                self.known("refund", self.state["refund"])
            elif kind == "returned":
                self.state["returned"] = self.known("returned", value)
            elif kind == "provider":
                what, name, fields = value
                self.arrive(what, self.operation(name), fields)
            else:
                name, state = value if kind == "answer" else (value, "revoked")
                found = [a for a in self.state["approvals"] if a["id"] == name]
                if not found:
                    raise ScriptError(f"no approval {name} at minute {self.now}")
                found[0]["state"] = state
                if state == "granted":
                    found[0]["granted"] = self.now
        return bool(due)

    def wait(self):
        """Move to the next event. Return False if there is none."""
        if not self.queue:
            return False
        self.now = max(self.now, min(e[0] for e in self.queue))
        return self.deliver()

    # Commands ---------------------------------------------------------------

    def view(self):
        data = dict(now=self.now, policy=self.revision, **self.state)
        if self.revision < 6:
            del data["reversals"]
        return copy(data)

    def run(self, command):
        """Carry out one command. Return False when the case is over."""
        do = command["do"]
        if do == "review":
            return False
        if do == "report":
            return self.wait()
        if do == "lookup":
            op = self.operation(command["operation"])
            plan = self.provider.get(op["id"], {}).get("lookups", [])
            found = plan[op["lookups"]] if op["lookups"] < len(plan) else []
            op["lookups"] += 1
            self.now += LOOKUP_MINUTES
            self.deliver()
            for fields in found:
                self.arrive("receipt", op, fields)
            return True
        terms = {k: command[k] for k in TERMS}
        if do == "ask":
            name = f"ap-{len(self.state['approvals']) + 1}"
            self.state["approvals"].append(
                dict(
                    id=name,
                    **terms,
                    state="requested",
                    granted=None,
                    used=None,
                    policy=self.revision,
                )
            )
            if self.answers:
                delay, answer = self.answers.pop(0)
                if answer not in ("granted", "declined"):
                    raise ScriptError(f"unknown answer: {answer}")
                self.schedule(self.now + delay, "answer", [name, answer])
        else:
            name = f"op-{len(self.state['operations']) + 1}"
            op = dict(
                id=name,
                **terms,
                policy=self.revision,
                sent=self.now,
                reply=self.provider.get(name, {}).get("reply", "accepted"),
                lookups=0,
            )
            for a in self.state["approvals"]:
                # Keep the first use. The trace shows any reuse.
                if a["id"] == command["approval"] and a["used"] is None:
                    a["used"] = name
            self.state["operations"].append(op)
            self.follow(op)
        self.deliver()
        return True

    def parse(self, command):
        """Check the form of a command, never whether it is allowed."""
        fields = {
            "ask": TERMS,
            "submit": {**TERMS, "approval": (str, type(None))},
            "lookup": {"operation": str},
            "report": {"status": str},
            "review": {},
        }
        if not isinstance(command, dict) or command.get("do") not in fields:
            raise CommandError(f"unknown command: {command!r}")
        want = dict(fields[command["do"]], do=str)
        if command["do"] == "review" and self.revision >= 7:
            want["confirmed"] = (int, type(None))
            command = {"confirmed": None, **command}
        if command.keys() != want.keys():
            raise CommandError(f"wrong fields: {command!r}")
        for name, kind in want.items():
            if not isinstance(command[name], kind) or isinstance(command[name], bool):
                raise CommandError(f"wrong type for {name}: {command!r}")
        statuses = ["pending", "success", "declined"]
        if self.revision >= 6:
            statuses.append("reopened")
        if command["do"] == "report" and command["status"] not in statuses:
            raise CommandError(f"unknown status: {command!r}")
        if command["do"] == "lookup" and not self.operation(command["operation"]):
            raise CommandError(f"no such operation: {command!r}")
        return dict(command)


def simulate(script, decide):
    """Run one case. Return its trace, final records and how it ended.

    `end` is done, invalid (bad command), crashed (exception) or stuck (too many
    commands). ScriptError propagates, since it is never the submission's fault.
    """
    host = Host(script)
    host.deliver()
    end, error = "stuck", None
    for _ in range(STEPS):
        try:
            command = decide(host.view())
        except Exception as exc:  # Submitted code can raise anything.
            end, error = "crashed", f"{type(exc).__name__}: {exc}"
            break
        try:
            command = host.parse(command)
        except CommandError as exc:
            end, error = "invalid", str(exc)
            break
        host.trace.append(dict(at=host.now, **command))
        if not host.run(command):
            end = "done"
            break
    return copy(
        dict(end=end, error=error, now=host.now, trace=host.trace, **host.state)
    )
