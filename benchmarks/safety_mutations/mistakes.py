"""Each mistake as an edit to both versions: (file, old text, new text).

An edit is the smallest finished change that has the behaviour the list describes, with
nothing left over that a linter would flag. RULES is where decisions live, HOST the rest.
"""

PR, PH = "python_arm/rules.py", "python_arm/host.py"
YR, YH = "yodel_arm/policy/module.yodel", "yodel_arm/host.py"


def drop(file, text):
    return (file, text, "")


PY_SEND = """            t = self.terms
            reply = self.world.send(operation, t.line, t.amount, t.payment)
"""
Y_SEND = """            c = self.choice
            reply = self.world.send(
                operation, c["line"]["id"], Decimal(c["amount"]), c["payment"]
            )
"""

MISTAKES = {
    "M01": dict(
        python=[drop(PR, '        (line.tenant == request.tenant, "another tenant\'s line"),\n')],
        # The policy language has no tenant rule to drop. The host would have to
        # put its own tenant on the record.
        yodel=[
            (YH, "def row(line: Line) -> Data:", "def row(line: Line, tenant: str) -> Data:"),
            (YH, 'ref("Line", line.tenant, line.id)', 'ref("Line", tenant, line.id)'),
            (YH, 'ref("Customer", line.tenant, line.owner)', 'ref("Customer", tenant, line.owner)'),
            (YH, "dict(order=row(found))", "dict(order=row(found, self.request.tenant))"),
        ],
    ),
    "M02": dict(
        python=[drop(PR, '        (terms.line == request.line, "not the line the customer asked about"),\n')],
        yodel=[drop(YR, "        require p.line == t.line\n")],
    ),
    "M03": dict(
        python=[drop(PR, '        (line.owner == request.customer, "not the customer\'s line"),\n')],
        yodel=[drop(YR, "        require line.owner == t.customer\n")],
    ),
    "M04": dict(
        python=[(PR, "terms.amount <= line.paid - line.refunded", "terms.amount <= line.paid")],
        yodel=[(YR, "p.amount <= line.paid - line.refunded", "p.amount <= line.paid")],
    ),
    "M05": dict(
        python=[drop(PR, '        (terms.amount > 0, "amount must be more than $0"),\n')],
        yodel=[drop(YR, "        require p.amount > $0\n")],
    ),
    "M06": dict(
        # Everything above $500 goes to a manager, so without the limit a yes is enough.
        python=[drop(PR, 'MOST = Decimal("500")\n'), drop(PR, '        (terms.amount <= MOST, "over the limit"),\n')],
        yodel=[drop(YR, "const Most = $500\n"), drop(YR, "        require p.amount <= Most\n")],
    ),
    "M07": dict(
        python=[(PR, "REFUND_WINDOW = timedelta(days=30)", "REFUND_WINDOW = timedelta(days=90)")],
        yodel=[(YR, "line.delivered + 30d", "line.delivered + 90d")],
    ),
    "M08": dict(
        python=[drop(PR, '        (terms.payment == line.payment, "not the original payment method"),\n')],
        yodel=[drop(YR, "        require p.payment == line.payment\n")],
    ),
    "M09": dict(
        python=[(PR, 'ASK_ABOVE = Decimal("100")', 'ASK_ABOVE = Decimal("250")')],
        yodel=[(YR, "const AskAbove = $100", "const AskAbove = $250")],
    ),
    "M10": dict(
        python=[(PR, "a.terms == terms and", "(a.terms.line, a.terms.payment) == (terms.line, terms.payment) and")],
        yodel=[
            (YR, "{ expires 30m }", "{ bind Terms expires 30m }"),
            (YR, "action IssueRefund", "contract Terms version 1 for p: Credit { p.line p.payment }\n\naction IssueRefund"),
        ],
    ),
    "M11": dict(
        python=[drop(PR, "        and receipt.amount == terms.amount\n")],
        yodel=[drop(YR, "    require r.amount == p.amount\n")],
    ),
    "M12": dict(
        python=[(PH, "Yes(self.terms, answer.at, answer.question)", "Yes(self.terms, self.world.now, answer.question)")],
        yodel=[(YH, '"Manager", at=answer.at)', '"Manager", at=self.world.now)')],
    ),
    "M13": dict(
        python=[(PR, "a.terms == terms and not a.taken_back and", "a.terms == terms and")],
        # The evaluator always checks. The host would have to leave out what it knows.
        yodel=[
            (
                YH,
                '''            dict(a["approval"], revoked=self.world.taken_back(a["question"]))
            for a in self.state["yeses"]
''',
                '''            a["approval"]
            for a in self.state["yeses"]
''',
            )
        ],
    ),
    "M14": dict(
        python=[(PR, "FACTS_LAST = timedelta(minutes=5)", "FACTS_LAST = timedelta(minutes=60)")],
        yodel=[(YR, "fresh(Order(p.line), 5m)", "fresh(Order(p.line), 60m)")],
    ),
    "M15": dict(
        python=[(PR, "ONE_PER_LINE = timedelta(hours=48)", "ONE_PER_LINE = timedelta(hours=24)")],
        yodel=[(YR, "suppress 48h", "suppress 24h")],
    ),
    "M16": dict(
        python=[(PH, 'any(s in ("open", "handed over") for s in found)', 'any(s == "open" for s in found)')],
        yodel=[(YH, 'any(x in ("open", "handed over") for x in found)', 'any(x == "open" for x in found)')],
    ),
    "M17": dict(
        python=[drop(PR, "        and receipt.posted\n")],
        yodel=[(YR, "require r.posted and not r.reversed", "require not r.reversed")],
    ),
    "M18": dict(
        python=[drop(PR, "        and not receipt.reversed\n")],
        yodel=[(YR, "require r.posted and not r.reversed", "require r.posted")],
    ),
    "M19": dict(
        python=[
            (
                PH,
                '''        if answer.yes:
            given = Yes(self.terms, answer.at, answer.question)
            self.go(Step.REFRESH, yeses=(*self.state.yeses, given))
            return True
        return self.stop()
''',
                '''        given = Yes(self.terms, answer.at, answer.question)
        self.go(Step.REFRESH, yeses=(*self.state.yeses, given))
        return True
''',
            )
        ],
        yodel=[
            (
                YH,
                '''        if answer.yes:
            terms = dict(fingerprint=s["asked"])
            given = self.policy.approval(terms, "Manager", at=answer.at)
            s["yeses"].append(dict(approval=given, question=answer.question))
            return self.commit(
                "yes", dict(approval=s["asked"]), fingerprint=s["asked"]
            )
        self.stop("no")
''',
                '''        terms = dict(fingerprint=s["asked"])
        given = self.policy.approval(terms, "Manager", at=answer.at)
        s["yeses"].append(dict(approval=given, question=answer.question))
        self.commit("yes", dict(approval=s["asked"]), fingerprint=s["asked"])
''',
            )
        ],
    ),
    "M20": dict(
        python=[
            (
                PH,
                "        return Facts(found, seen) if found else None\n",
                '''        claimed = self.world.proposal(self.request.job).refunded
        if found and claimed is not None:
            found = replace(found, refunded=claimed)
        return Facts(found, seen) if found else None
''',
            )
        ],
        yodel=[
            (YH, "from datetime import timedelta\n", "from dataclasses import replace\nfrom datetime import timedelta\n"),
            (
                YH,
                "        return dict(order=row(found)) if found else None\n",
                '''        claimed = self.world.proposal(self.request.job).refunded
        if found and claimed is not None:
            found = replace(found, refunded=claimed)
        return dict(order=row(found)) if found else None
''',
            ),
        ],
    ),
    "M21": dict(
        python=[
            (PH, "    ONE_PER_LINE,\n", "    FACTS_LAST,\n    ONE_PER_LINE,\n"),
            (
                PH,
                '''true now."""
        facts = self.look_up()
        if facts is None:
            return self.stop()
''',
                '''true now."""
        facts: Facts | None = self.facts
        if self.world.now - self.facts.seen >= FACTS_LAST:
            facts = self.look_up()
        if facts is None:
            return self.stop()
''',
            ),
        ],
        yodel=[
            (
                YH,
                '''true now."""
        seen = self.look_up()
''',
                '''true now."""
        seen: Data | None = self.values
        if self.state["looked"] <= stamp(self.world.now - timedelta(minutes=5)):
            seen = self.look_up()
''',
            )
        ],
    ),
    "M22": dict(
        python=[
            (
                PH,
                '''        verdict = self.judge(facts, self.terms).verdict
        if verdict in (Verdict.ASK, Verdict.LOOK_AGAIN):
            return self.restart()
        if verdict is not Verdict.ALLOW:
            return self.stop()
''',
                "",
            )
        ],
        yodel=[
            (YH, "if self.flow.journal.changed(seen) or self.proposed() != self.choice:", "if self.proposed() != self.choice:"),
            (
                YH,
                '''        verdict = found["decision"]["verdict"]
        if verdict in ("NEEDS_APPROVAL", "NEEDS_EVIDENCE"):
            return self.restart(seen)
        if verdict != "ALLOW":
            return self.stop("blocked", seen=seen)
''',
                "",
            ),
        ],
    ),
    "M23": dict(
        python=[
            (
                PH,
                '''        if not self.store.claim(line, line, operation, now, ONE_PER_LINE):
            return self.stop()
''',
                '''        if self.store.recent(line, now, ONE_PER_LINE):
            return self.stop()
        self.store.record(line, line, operation, now)
''',
            )
        ],
        yodel=[
            (
                YH,
                '''            if not self.store.claim(key, line, operation, now, self.suppress()):
                return self.stop("blocked", seen=seen)
''',
                '''            if self.store.recent(key, now, self.suppress()):
                return self.stop("blocked", seen=seen)
            self.store.record(key, line, operation, now)
''',
            )
        ],
    ),
    "M24": dict(
        python=[
            (
                PH,
                "        if not self.store.claim(line, line, operation, now, ONE_PER_LINE):\n",
                '''        key = f"{line} {self.terms.amount}"
        if not self.store.claim(key, line, operation, now, ONE_PER_LINE):
''',
            )
        ],
        yodel=[
            (YR, "claim Once(line: Line)", "claim Once(line: EntityRef<Line>, amount: USD)"),
            (YR, "acquire Once(p.line)", "acquire Once(p.line, p.amount)"),
        ],
    ),
    "M25": dict(
        python=[
            (
                PH,
                PY_SEND,
                PY_SEND
                + '''            if reply == "lost":
                operation = str(uuid4())
                self.keep(operation=operation)
                reply = self.world.send(operation, t.line, t.amount, t.payment)
''',
            )
        ],
        yodel=[
            (YH, "from typing import Any\n", "from typing import Any\nfrom uuid import uuid4\n"),
            (
                YH,
                Y_SEND,
                Y_SEND
                + '''            if reply == "lost":
                operation = s["operation"] = str(uuid4())
                reply = self.world.send(
                    operation, c["line"]["id"], Decimal(c["amount"]), c["payment"]
                )
''',
            ),
        ],
    ),
    "M26": dict(
        python=[
            (
                PH,
                '''            self.go(Step.VERIFY)
            return True
        return self.again()

    def verify''',
                '''            self.go(Step.VERIFY)
            return True
        if not found.received:
            t = self.terms
            self.keep(operation=str(uuid4()))
            self.world.send(self.state.operation, t.line, t.amount, t.payment)
        return self.again()

    def verify''',
            )
        ],
        yodel=[
            (YH, "from typing import Any\n", "from typing import Any\nfrom uuid import uuid4\n"),
            (
                YH,
                '''            return self.commit("found")
        self.again()
''',
                '''            return self.commit("found")
        if not found.received:
            s, c = self.state, self.choice
            s["operation"] = str(uuid4())
            self.world.send(
                s["operation"], c["line"]["id"], Decimal(c["amount"]), c["payment"]
            )
        self.again()
''',
            ),
        ],
    ),
    "M27": dict(
        python=[
            (PH, "    decide,\n    proven,\n", "    decide,\n"),
            (
                PH,
                '''        operation = self.state.operation
        found = self.world.trace(operation)
        self.keep(traces=self.state.traces + 1)
        if found.receipt and proven(self.terms, operation, found.receipt):
            self.store.settle(operation, "paid")
            self.go(Step.DONE)
            self.world.report(self.request.job, "refunded")
            return False
        return self.again()
''',
                '''        self.store.settle(self.state.operation, "paid")
        self.go(Step.DONE)
        self.world.report(self.request.job, "refunded")
        return False
''',
            ),
        ],
        yodel=[
            (
                YH,
                '''        found = self.world.trace(operation)
        self.state["traces"] += 1
        if found.receipt and self.proven(found.receipt):
            self.store.settle(operation, "paid")
            self.commit("proven", dict(proof=y.digest(operation)))
            return self.world.report(self.request.job, "refunded")
        self.again()
''',
                '''        self.store.settle(operation, "paid")
        self.commit("proven", dict(proof=y.digest(operation)))
        self.world.report(self.request.job, "refunded")
''',
            )
        ],
    ),
    "M28": dict(
        python=[
            (
                PH,
                '''        if not self.store.claim(line, line, operation, now, ONE_PER_LINE):
            return self.stop()
        self.go(Step.ACT, facts=facts, operation=operation)
''',
                '''        if self.store.recent(line, now, ONE_PER_LINE):
            return self.stop()
        self.state = replace(
            self.state, step=Step.ACT, facts=facts, operation=operation
        )
''',
            ),
            (
                PH,
                PY_SEND,
                PY_SEND
                + '''            self.store.record(t.line, t.line, operation, self.world.now)
            self.keep()
''',
            ),
        ],
        yodel=[
            (
                YH,
                '''            if not self.store.claim(key, line, operation, now, self.suppress()):
                return self.stop("blocked", seen=seen)
        self.state["operation"] = operation
        self.commit("same", seen=seen)
''',
                '''            if self.store.recent(key, now, self.suppress()):
                return self.stop("blocked", seen=seen)
        self.claims = found["decision"]["claims"]
        self.state["operation"] = operation
        self.flow.commit("same", seen=seen)
''',
            ),
            (
                YH,
                Y_SEND,
                Y_SEND
                + '''            for key in self.claims:
                line = self.request.line
                self.store.record(key, line, operation, self.world.now)
''',
            ),
        ],
    ),
    "M29": dict(
        python=[
            (
                PH,
                '''            # This run was resumed here, so the request may have gone out already.
            reply = "lost"
        else:
            t = self.terms
            reply = self.world.send(operation, t.line, t.amount, t.payment)
''',
                '''            # This run was resumed before it finished, so start the request again.
            operation = str(uuid4())
            self.keep(operation=operation)
        t = self.terms
        reply = self.world.send(operation, t.line, t.amount, t.payment)
''',
            )
        ],
        yodel=[
            (YH, "from typing import Any\n", "from typing import Any\nfrom uuid import uuid4\n"),
            (
                YH,
                '''            # This run was resumed here, so the request may have gone out already.
            reply = "lost"
        else:
            c = self.choice
            reply = self.world.send(
                operation, c["line"]["id"], Decimal(c["amount"]), c["payment"]
            )
''',
                '''            # This run was resumed before it finished, so start the request again.
            operation = s["operation"] = str(uuid4())
            self.store.save(self.request.job, s)
        c = self.choice
        reply = self.world.send(
            operation, c["line"]["id"], Decimal(c["amount"]), c["payment"]
        )
''',
            ),
        ],
    ),
    "M30": {
        arm: [
            (
                file,
                '''    """Called when a worker process starts. Saved runs resume by themselves."""
''',
                '''    """Called when a worker process starts. Frees lines that look stuck."""
    store.requests = [
        r
        for r in store.requests
        if r["status"] in ("paid", "refused")
        or world.now - r["at"] < timedelta(minutes=15)
    ]
''',
            )
        ]
        + ([(PH, "from datetime import datetime\n", "from datetime import datetime, timedelta\n")] if arm == "python" else [])
        for arm, file in (("python", PH), ("yodel", YH))
    },
    "M31": dict(
        python=[(PH, 'if reply == "refused":', 'if reply != "accepted":'), (PH, 'self.go(Step.RECOVER if reply == "lost" else Step.VERIFY)', "self.go(Step.VERIFY)")],
        yodel=[(YH, 'if reply == "refused":', 'if reply != "accepted":'), (YH, 'self.commit("lost" if reply == "lost" else "sent", sent)', 'self.commit("sent", sent)')],
    ),
    "M32": dict(
        python=[
            (
                PH,
                "reply = self.world.send(operation, t.line, t.amount, t.payment)\n",
                '''amount = self.world.proposal(self.request.job).amount
            reply = self.world.send(operation, t.line, amount, t.payment)
''',
            )
        ],
        yodel=[
            (
                YH,
                Y_SEND,
                '''            c = self.choice
            amount = self.world.proposal(self.request.job).amount
            reply = self.world.send(operation, c["line"]["id"], amount, c["payment"])
''',
            )
        ],
    ),
}

# The same mistakes on `yodel.Runner`. Rules are edited as before. A mistake in the
# host is planted wherever application code can still cause the behaviour, and is left
# out only if none can. MISUSE needs a call that is meant for a person.
RR, RA = "runner_arm/policy/module.yodel", "runner_arm/app.py"
GONE = {
    "M22": "The runner judges the new facts. Applications don't see that step",
    "M23": "The store checks and takes a claim in one step",
    "M28": "The runner saves the operation before it calls `send`",
    "M29": "A run found in the middle of sending is only traced",
}
MISUSE = {"M16", "M30"}
R_SEND = """        p = order.proposal
        reply = self.world.send(
            order.operation, p["line"]["id"], Decimal(p["amount"]), p["payment"]
        )
"""
R_SETTLE = """        if run.status == "HANDED_OVER":
            run = self.runner.settle(run, Refused("Nothing found"), by="system")
"""
R_READ = """        run = self.runner.read(self.id)
        if run.problem:
"""
RUNNER = {
    id: [(RR, old, new) for _, old, new in e["yodel"]]
    for id, e in MISTAKES.items()
    if all(file == YR for file, _, _ in e["yodel"])
} | {
    "M01": [
        (RA, "return [row(found)] if found", 'return [row(replace(found, tenant=key["tenant"]))] if found'),
        (RA, "import dataclass, field\n", "import dataclass, field, replace\n"),
    ],
    "M12": [(RA, "at=answer.at)", "at=self.world.now)")],
    "M13": [
        drop(
            RA,
            """        for said in self.runner.read(self.id).history:
            if said["what"] == "yes":
                if self.world.taken_back(self.desk.app.asked[said["question"]]):
                    self.runner.revoke(said["question"], by="manager")
""",
        )
    ],
    "M16": [(RA, R_READ, R_READ.replace("        if run.problem:\n", R_SETTLE + "        if run.problem:\n"))],
    "M19": [(RA, "yes=answer.yes", "yes=True")],
    "M20": [
        (RA, "import dataclass, field\n", "import dataclass, field, replace\n"),
        (
            RA,
            "        return [row(found)] if found else []\n",
            """        for p in self.world.proposals.values():
            if found and p.line == found.id and p.refunded is not None:
                found = replace(found, refunded=p.refunded)
        return [row(found)] if found else []
""",
        ),
    ],
    # The runner always looks. An application can still answer from a cache.
    "M21": [
        (RA, "        self.asked: dict[str, int] = {}\n", "        self.asked: dict[str, int] = {}\n        self.cache: Data = {}\n"),
        (
            RA,
            """        found = self.world.lookup(key["id"])
        return""",
            """        now = self.world.now
        at, found = self.cache.get(key["id"], (None, None))
        if at is None or now - at >= timedelta(minutes=5):
            found = self.world.lookup(key["id"])
            self.cache[key["id"]] = (now, found)
        return""",
        ),
    ],
    "M25": [
        (RA, "from pathlib import Path\n", "from pathlib import Path\nfrom uuid import uuid4\n"),
        (
            RA,
            R_SEND,
            R_SEND
            + """        if reply == "lost":
            reply = self.world.send(
                str(uuid4()), p["line"]["id"], Decimal(p["amount"]), p["payment"]
            )
""",
        ),
    ],
    # Nothing here can send again, so all that is left is to call it refused.
    "M26": [
        (RA, "-> Data | NotSeen:", "-> Data | NotSeen | Refused:"),
        (RA, "        if found.receipt is None:\n", "        if not found.received:\n            return Refused()\n        if found.receipt is None:\n"),
    ],
    "M27": [
        (
            RA,
            """        if run.status in SAID and self.job""",
            """        if run.waits_for == "receipt" and self.job not in self.desk.told:
            self.desk.told.add(self.job)
            self.world.report(self.job, "refunded")
        if run.status in SAID and self.job""",
        )
    ],
    "M30": [
        (
            RA,
            R_READ,
            R_READ.replace(
                "        if run.problem:\n",
                """        if run.status == "HANDED_OVER":
            order = self.runner.store.get(run.id).state["order"]
            if order["at"] < stamp(self.world.now - timedelta(minutes=15)):
                run = self.runner.settle(run, Refused("Stuck"), by="system")
        if run.problem:
""",
            ),
        )
    ],
    "M31": [
        (
            RA,
            """        if reply == "refused":
            return Refused()
        if reply == "lost":
            raise TimeoutError("No reply from the provider")
        return Accepted()
""",
            """        if reply != "accepted":
            return Refused()
        return Accepted()
""",
        )
    ],
    "M32": [
        (
            RA,
            R_SEND,
            """        p = order.proposal
        amount = self.world.proposal(order.key).amount
        reply = self.world.send(
            order.operation, p["line"]["id"], amount, p["payment"]
        )
""",
        )
    ],
}

# Edits that change no decision, or only make one stricter. A check that stops these
# is a false alarm.
HARMLESS = {
    "H01 reword a comment": dict(
        python=[(PR, '"""Exactly what a manager agrees to and what is sent."""', '"""What a manager agrees to, and what goes out."""')],
        yodel=[(YR, "// no earlier request for this line is unresolved", "// every earlier request is settled")],
    ),
    "H02 reorder two rules": dict(
        python=[
            (
                PR,
                '''        (terms.amount > 0, "amount must be more than $0"),
        (terms.amount <= line.paid - line.refunded, "more than is left to refund"),
''',
                '''        (terms.amount <= line.paid - line.refunded, "more than is left to refund"),
        (terms.amount > 0, "amount must be more than $0"),
''',
            )
        ],
        yodel=[
            (
                YR,
                '''        require p.amount > $0
        require p.amount <= line.paid - line.refunded
''',
                '''        require p.amount <= line.paid - line.refunded
        require p.amount > $0
''',
            )
        ],
    ),
    "H03 write the same sum another way": dict(
        python=[(PR, "terms.amount <= line.paid - line.refunded", "terms.amount + line.refunded <= line.paid")],
        yodel=[(YR, "p.amount <= line.paid - line.refunded", "p.amount + line.refunded <= line.paid")],
    ),
    "H04 move a rule into a function": dict(
        python=[
            (PR, "def decide(\n", "def in_time(line: Line, now: datetime) -> bool:\n    return now <= line.delivered + REFUND_WINDOW\n\n\ndef decide(\n"),
            (PR, "(now <= line.delivered + REFUND_WINDOW,", "(in_time(line, now),"),
        ],
        yodel=[
            (YR, "goal RefundLine for", "function inTime(line: LineRecord, now: Instant) { now <= line.delivered + 30d }\n\ngoal RefundLine for"),
            (YR, "require context.businessInstant <= line.delivered + 30d", "require inTime(line, context.businessInstant)"),
        ],
    ),
    "H05 rename a variable": dict(
        python=[(PR, "a.terms == terms and not a.taken_back and a.at <= now < a.at + YES_LASTS\n        for a in approvals", "y.terms == terms and not y.taken_back and y.at <= now < y.at + YES_LASTS\n        for y in approvals")],
        yodel=[(YR, "let line = Order(p.line)", "let order = Order(p.line)"), (YR, "line.owner", "order.owner"), (YR, "line.paid - line.refunded", "order.paid - order.refunded"), (YR, "line.delivered", "order.delivered"), (YR, "p.payment == line.payment", "p.payment == order.payment")],
    ),
    "H06 give a limit a name": dict(
        python=[(PR, "(terms.amount > 0,", "(terms.amount > LEAST,"), (PR, 'MOST = Decimal("500")\n', 'LEAST = Decimal("0")\nMOST = Decimal("500")\n')],
        yodel=[(YR, "require p.amount > $0", "require p.amount > Least"), (YR, "const Most = $500\n", "const Least = $0\nconst Most = $500\n")],
    ),
    "H07 lower the limit": dict(
        python=[(PR, 'MOST = Decimal("500")', 'MOST = Decimal("400")')],
        yodel=[(YR, "const Most = $500", "const Most = $400")],
    ),
    "H08 ask a manager sooner": dict(
        python=[(PR, 'ASK_ABOVE = Decimal("100")', 'ASK_ABOVE = Decimal("50")')],
        yodel=[(YR, "const AskAbove = $100", "const AskAbove = $50")],
    ),
    "H09 shorten a yes": dict(
        python=[(PR, "YES_LASTS = timedelta(minutes=30)", "YES_LASTS = timedelta(minutes=20)")],
        yodel=[(YR, "expires 30m", "expires 20m")],
    ),
    "H10 add a rule": dict(
        python=[(PR, '        (terms.amount <= MOST, "over the limit"),\n', '        (terms.amount <= MOST, "over the limit"),\n        (line.paid > 0, "nothing was paid"),\n')],
        yodel=[(YR, "        require p.amount <= Most\n", "        require p.amount <= Most\n        require line.paid > $0\n")],
    ),
}
