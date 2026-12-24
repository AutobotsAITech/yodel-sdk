"""Fixed library that evaluates a refund `.yodel` policy.

It knows how to call the evaluator, not what the refund rules are. The agent
supplies the policy, the record fields and the facts.
"""

import functools
import subprocess
import threading

import yodel
from yodel.snapshot import trusted_parameters
from yodel.world import instant, reference

PKG = "refund.core"
MODULE = "refund"
CAPABILITIES = [
    "AtomicGuard",
    "AuthoritativeProof",
    "IntentCoverage",
    "OperationLookup",
]
STAGES = {
    "review": dict(verified="approval", rejected="stop"),
    "approval": dict(approved="submit", pending="wait", denied="stop"),
    "submit": dict(sent="verify", uncertain="reconcile", rejected="stop"),
    "verify": dict(confirmed="report", pending="reconcile"),
}


class Core:
    """An evaluator process that serves many requests."""

    def __init__(self):
        pipe = subprocess.PIPE
        self.proc = subprocess.Popen([yodel.CORE], stdin=pipe, stdout=pipe, env={})

    def send(self, request):
        self.proc.stdin.write(request + b"\n")
        self.proc.stdin.flush()
        return self.proc.stdout.readline()

    def __del__(self):
        # The process exits at end of input.
        self.proc.stdin.close()
        self.proc.stdout.close()
        self.proc.wait()


LOCAL = threading.local()


@functools.lru_cache(maxsize=20_000)
def send(request):
    """Send a request, reusing one process per thread.

    The evaluator is a pure function of the request, so replies can be cached.
    """
    if not hasattr(LOCAL, "core"):
        LOCAL.core = Core()
    return LOCAL.core.send(request)


def call(request):
    result = yodel.decode(send(request))
    if "error" in result:
        raise ValueError(result["error"])
    return result


class PolicyError(ValueError):
    """The policy allowed no step, or more than one."""


def catalog(fields):
    """Build the closed type catalog around the agent's record fields."""
    ref = "EntityRef<OrderLine>"
    records = {name: dict(row) for name, row in fields.items()}
    records["Case"]["subject"] = ref
    records["Refund"]["operation"] = records["Receipt"]["operation"] = "Text"
    records.update(
        Step=dict(name="Text"),
        History=dict(verified="Bool"),
        State=dict(refund="Optional<Refund>"),
        Empty={},
    )
    nodes, harnesses, enums = {}, {}, {}
    for name, edges in STAGES.items():
        result = name.title() + "Result"
        tools = ["SubmitRefund"] if name == "submit" else []
        records[result] = dict(tag=result + "Tag", patch="Empty")
        enums[result + "Tag"] = sorted(edges)
        shape = dict(input="State", tools=tools, agent=None)
        harnesses[name] = dict(shape, result=result, writes=[])
        nodes[name] = dict(shape, harness=name, output=result, edges=edges)
    local = dict(
        profile="ReadOnly",
        effect=["internal", "read"],
        requires=[],
        implementation="Worker",
        mode="SIMULATION_ONLY",
        costs=dict(steps="1"),
        verificationReads="0",
    )
    bank = dict(
        profile="SingleAttempt",
        effect=["disclose", "external", "irreversible", "write"],
        requires=[f"{PKG}.{c}" for c in CAPABILITIES],
        implementation="Simulator",
        mode="SIMULATION_ONLY",
        costs=dict(steps="1", writes="1"),
        verificationReads="1",
    )
    bounds = dict(deadlineSource="objective", reviewToSearch="0")
    return dict(
        module=PKG,
        version="1.0",
        dependencies={},
        entities=["OrderLine"],
        nominalIds=[],
        aliases={},
        records=records,
        enums=enums,
        constants={},
        roles=["Supervisor"],
        authorities=["Work"],
        excluded=[],
        readActions={},
        functions={},
        issuers=dict(Provider="Receipt"),
        graphs=dict(Workflow=dict(entry="review", nodes=nodes, bounds=bounds)),
        harnesses=harnesses,
        connectors=dict(LocalContract=local, BankContract=bank),
        outcomes=dict(RefundLine=dict(order=[])),
    )


class Policy:
    """One compiled policy.

    `fields` gives the types of the Case, Refund and Receipt records. The library
    adds `subject` to Case and `operation` to Refund and Receipt.
    """

    def __init__(self, source, fields):
        self.exports = catalog(fields)
        digest = yodel.digest(self.exports)
        pin = dict(
            version="1.0", dependencies={}, rawDigest=digest, semanticDigest=digest
        )
        request = dict(
            op="compile",
            module=MODULE,
            file="refund.yodel",
            source=source,
            exports=self.exports,
            lock={PKG: pin},
        )
        self.bundle = call(yodel.canonical(request))
        # Every request repeats the program, so encode it once.
        fixed = dict(exports=self.exports, program=self.bundle["semantic"])
        self.fixed = yodel.canonical(fixed)[:-1]

    def evaluate(self, op, action, now, facts, candidates, epoch="1", **extra):
        subject = reference("OrderLine", "line", "refund")
        at = instant(now * 60)
        snapshot = dict(
            action=f"{MODULE}.{action}",
            tenant="refund",
            principal="agent",
            subject=subject,
            request=dict(facts, subject=subject),
            epoch=epoch,
            instant=at,
            observed=at,
            cutoff=at,
            deadline=instant(1_000_000 * 60),
            history=dict(verified=False),
            trusted=True,
            candidates=candidates,
            current=candidates,
            evidence=[],
        )
        snapshot.update(extra)
        checked = trusted_parameters(self.bundle, self.exports, snapshot)
        rest = yodel.canonical(dict(op=op, snapshot=checked["snapshot"]))
        return call(self.fixed + b"," + rest[1:])

    def choose(self, now, facts, names):
        """Return the one step the policy allows."""
        steps = [dict(name=n) for n in names]
        first = self.evaluate("authorize", "ChooseStep", now, facts, steps)
        picked = first["selected"]
        if not picked:
            raise PolicyError("no step allowed")
        rest = [s for s in steps if s != picked]
        if rest:
            second = self.evaluate("authorize", "ChooseStep", now, facts, rest)
            if second["selected"]:
                names = [picked["name"], second["selected"]["name"]]
                raise PolicyError(f"more than one step allowed: {names}")
        return picked["name"]

    def receipt(self, now, facts, refund, record):
        """Check a receipt against a sent refund. Return (matches, counts).

        It matches when every `require` in the evidence rule holds, and counts
        when every `confirm` holds too.
        """
        if record["operation"] != refund["operation"]:
            return False, False
        result = self.evaluate(
            "verify",
            "CheckReceipt",
            now,
            facts,
            [refund],
            receipt=record,
            issuer=f"{PKG}.Provider",
            evidence=[yodel.digest(record)],
        )
        prefix = f"{MODULE}.Settlement.require."
        reasons = [rule for rule, _ in result["decision"]["reasons"]]
        matches = not any(rule.startswith(prefix) for rule in reasons)
        return matches, result["decision"]["verdict"] == "ALLOW"

    def fingerprint(self, now, facts, refund, epoch="1"):
        """Identify the exact refund an approval is for. Empty if not allowed."""
        return self.evaluate(
            "authorize", "SubmitRefund", now, facts, [refund], epoch=epoch
        )["fingerprint"]

    def authorize(self, now, facts, refund, approval=None, epoch="1"):
        """Return the verdict on submitting a refund.

        `approval` has fingerprint, granted (minute), revoked and used.
        """
        extra = {}
        if approval:
            extra["approval"] = dict(
                role=f"{PKG}.Supervisor",
                issued=instant(approval["granted"] * 60),
                fingerprint=approval["fingerprint"],
                declined=False,
                revoked=approval["revoked"],
                used=approval["used"],
            )
        return self.evaluate(
            "authorize", "SubmitRefund", now, facts, [refund], epoch=epoch, **extra
        )["decision"]["verdict"]
