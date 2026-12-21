"""Compile and evaluate the retail policy with the native YODEL core."""

import hashlib
import json
import os
import subprocess
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def digest(obj):
    return hashlib.sha256(
        json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def contract():
    import sys

    sys.path.insert(0, str(ROOT / "benchmarks/airline"))
    from bench.arms.native import contract as airline

    c = deepcopy(airline())
    intent = "EntityRef<Intent>"
    c["module"] = "retail.core"
    c["records"]["Request"] = dict(
        subject=intent, kind="Text", user="Text", authenticated="Bool"
    )
    c["records"]["Offer"] = dict(
        intent=intent,
        id="Text",
        kind="Text",
        order="Text",
        owner="Text",
        status="Text",
        reason="Text",
    )
    c["records"]["Record"] = dict(intent=intent, id="Text", kind="Text", ok="Bool")
    c["graphs"]["Flow"]["nodes"]["submit"]["tools"] = ["Write"]
    c["harnesses"]["submit"]["tools"] = ["Write"]
    c["connectors"]["Contract"]["requires"] = [
        x.replace("airline.core", "retail.core") for x in c["connectors"]["Contract"]["requires"]
    ]
    c["outcomes"] = dict(Serve=dict(order=["id"]))
    return c


class Core:
    def __init__(self):
        path = Path(os.environ.get("YODEL_CORE", ROOT / "target/release/yodel-core"))
        self.proc = subprocess.Popen(
            [str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={}
        )
        self.exports = contract()
        source = Path(__file__).with_name("retail.yodel").read_text()
        lock = {"retail.core": dict(version="1.0", semanticDigest=digest(self.exports))}
        bundle = self.call("compile", module="retail", source=source, file="retail.yodel", lock=lock)
        self.program = bundle["semantic"]
        self.prefix = json.dumps(
            dict(exports=self.exports, program=self.program), separators=(",", ":")
        ).encode()[:-1]

    def call(self, op, **args):
        if op == "compile":
            payload = json.dumps(dict(exports=self.exports, op=op, **args)).encode()
        else:
            payload = json.dumps(dict(op=op, **args), separators=(",", ":")).encode()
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
