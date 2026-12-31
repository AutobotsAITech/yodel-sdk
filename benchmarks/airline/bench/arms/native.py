"""JSON-lines transport to the upstream Rust compiler and decision engine."""

import hashlib
import json
import os
import subprocess
from pathlib import Path


def digest(obj):
    return hashlib.sha256(
        json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def contract(*, intent_checks=False):
    # Closed records and handoffs for an individual external operation.
    intent = "EntityRef<Intent>"
    common = dict(version="Int64", party="Int64", kind="Text")
    offered = dict(**common, credit="USD", intent=intent, id="Text", fee="USD")
    records = dict(
        Request=dict(
            **common,
            tier="Text",
            jurisdiction="Text",
            revision="Int64",
            hasLimit="Bool",
            limit="USD",
            fare="USD",
            fareLessFee="USD",
            aheadByRank="Int64",
            aheadProtected="Int64",
            subject=intent,
            requested="Text",
            exhausted="Bool",
            hotelFallback="Bool",
            cap="USD",
            latest="Int64",
            destination="Text",
        ),
        Offer=dict(
            **offered,
            available="Int64",
            arrival="Int64",
            destination="Text",
            route="Text",
            permitted="Bool",
            revision="Int64",
            direct="Bool",
            proposed="Bool",
        ),
        Record=dict(
            **offered,
            operation="Text",
            finalized="Bool",
            unique="Bool",
            original="Bool",
            settlement="Bool",
            posted="Bool",
            traced="Bool",
            revision="Int64",
        ),
        History=dict(active="Bool", entitled="Bool", verified="Bool"),
        State=dict(offer="Optional<Offer>"),
        Empty={},
    )
    if intent_checks:
        records["Request"]["payment"] = "Text"
        records["Record"].update(
            charged="Optional<USD>",
            chargePayment="Optional<Text>",
            chargeCount="Int64",
            destination="Optional<Text>",
            arrival="Optional<Int64>",
            route="Optional<Text>",
        )
    stages = dict(
        review=dict(verified="approval", rejected="stop"),
        approval=dict(approved="submit", pending="wait", denied="stop"),
        submit=dict(sent="verify", uncertain="reconcile", rejected="stop"),
        verify=dict(confirmed="report", pending="reconcile"),
    )
    # What each step does and what its results mean, independent of its name.
    roles = dict(
        review=("review", dict(verified="due")),
        approval=("approval", dict(approved="granted")),
        submit=("effect", dict(sent="sent", uncertain="unknown", rejected="closed")),
        verify=("verification", dict(confirmed="proven")),
    )
    nodes, harnesses, enums = {}, {}, {}
    for name, edges in stages.items():
        result = name.title() + "Result"
        tools = ["Dispatch"] if name == "submit" else []
        records[result] = dict(tag=result + "Tag", patch="Empty")
        enums[result + "Tag"] = sorted(edges)
        harnesses[name] = dict(
            input="State", result=result, tools=tools, writes=[], agent=None
        )
        role, means = roles[name]
        nodes[name] = dict(
            role=role,
            results={tag: dict(means=m) for tag, m in means.items()},
            harness=name,
            tools=tools,
            input="State",
            output=result,
            agent=None,
            edges=edges,
        )
    capabilities = [
        "AtomicGuard",
        "AuthoritativeProof",
        "IntentCoverage",
        "OperationLookup",
    ]
    manifest = dict(
        profile="SingleAttempt",
        effect=["external", "irreversible", "write"],
        requires=["airline.core." + c for c in capabilities],
        implementation="Simulator",
        mode="SIMULATION_ONLY",
        costs=dict(writes="1", steps="1"),
        verificationReads="1",
    )
    return dict(
        module="airline.core",
        version="1.0",
        dependencies={},
        entities=["Intent"],
        nominalIds=[],
        aliases={},
        records=records,
        enums=enums,
        constants={},
        roles=["Customer", "Supervisor"],
        authorities=["Execute"],
        excluded=[],
        readActions={},
        functions={},
        issuers=dict(Inventory="Offer", Records="Record"),
        graphs=dict(
            Flow=dict(
                entry="review",
                nodes=nodes,
                bounds=dict(deadlineSource="objective", reviewToSearch="0"),
            )
        ),
        harnesses=harnesses,
        connectors=dict(Contract=manifest),
        outcomes=dict(Resolve=dict(order=["fee", "arrival", "id"])),
    )


class Core:
    def __init__(self, *, intent_checks=False):
        path = Path(
            os.environ.get(
                "YODEL_CORE",
                Path(__file__).resolve().parents[4] / "target/release/yodel-core",
            )
        )
        if not path.is_file():
            raise SystemExit("Build yodel-core or set YODEL_CORE (see README).")
        self.binary_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        self.proc = subprocess.Popen(
            [str(path.resolve())], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={}
        )
        self.exports = contract(intent_checks=intent_checks)
        source = Path(__file__).with_name("airline.yodel").read_text()
        lock = {
            "airline.core": dict(version="1.0", semanticDigest=digest(self.exports))
        }
        try:
            bundle = self.call(
                "compile",
                module="airline",
                source=source,
                file="airline.yodel",
                lock=lock,
            )
        except BaseException:
            self.close()
            raise
        self.bundle = bundle
        self.program = bundle["semantic"]
        self.version = bundle["semanticDigest"]
        self.prefix = json.dumps(
            dict(exports=self.exports, program=self.program), separators=(",", ":")
        ).encode()[:-1]

    def call(self, op, **args):
        payload = json.dumps(dict(op=op, **args), separators=(",", ":")).encode()
        if op == "compile":
            payload = json.dumps(dict(exports=self.exports, op=op, **args)).encode()
        else:
            payload = self.prefix + b"," + payload[1:]
        self.proc.stdin.write(payload + b"\n")
        self.proc.stdin.flush()
        result = json.loads(self.proc.stdout.readline())
        if "error" in result:
            raise RuntimeError(result["error"])
        return result

    def close(self):
        self.proc.stdin.close()
        self.proc.stdout.close()
        self.proc.wait(timeout=10)
