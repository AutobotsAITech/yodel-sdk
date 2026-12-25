"""Use the retail benchmark's JSON-lines transport and one fresh intent per proposal."""

import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "taubench"))
from native_retail import Core, contract, digest, ROOT  # noqa: E402

INTS = "passengers certificates cards gifts bags paid price warranty balance days quantity started stopped echoStart echoStop".split()
TEXT = "status tier cabin device".split()


class Native(Core):
    def __init__(self):
        binary = os.environ.get("YODEL_CORE", ROOT / "target/release/yodel-core")
        self.proc = subprocess.Popen(
            [binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={}
        )
        self.exports = contract()
        self.exports["records"]["Offer"] = dict(
            intent="EntityRef<Intent>",
            id="Text",
            kind="Text",
            reserve="Bool",
            stock="Bool",
            roaming="Bool",
            over="Bool",
            empty="Bool",
            reported="Bool",
            **dict.fromkeys(INTS, "Int64"),
            **dict.fromkeys(TEXT, "Text"),
        )
        lock = {"retail.core": dict(version="1.0", semanticDigest=digest(self.exports))}
        bundle = self.call(
            "compile",
            module="guard",
            file="guard.yodel",
            source=(HERE / "guard.yodel").read_text(),
            lock=lock,
        )
        self.bundle = bundle
        self.prefix = json.dumps(
            dict(exports=self.exports, program=bundle["semantic"]),
            separators=(",", ":"),
        ).encode()[:-1]

    @staticmethod
    def snapshot(kind, **facts):
        subject = dict(id="proposal", type="Intent", tenant="store", catalog="session")
        offer = dict(
            intent=subject,
            id="one",
            kind=kind,
            reserve=False,
            stock=False,
            roaming=False,
            over=False,
            empty=False,
            reported=False,
            **dict.fromkeys(TEXT, ""),
            **dict.fromkeys(INTS, "0"),
        )
        offer.update({k: str(v) if k in INTS else v for k, v in facts.items()})
        stamp = "2027-01-01T00:00:00.000Z"
        return dict(
            request=dict(subject=subject, kind=kind, user="u", authenticated=True),
            subject=subject,
            tenant="store",
            instant=stamp,
            cutoff=stamp,
            principal="u",
            epoch="1",
            deadline="2027-01-02T00:00:00.000Z",
            trusted=True,
            evidence=[],
            candidates=[offer],
            facts=dict(
                Current=dict(
                    issuer="retail.core.Inventory", observed=stamp, rows=[offer]
                )
            ),
            usage=dict(writes="0"),
            history=dict(active=True, verified=False, entitled=True),
        )

    def allow(self, kind, **facts):
        decision = self.call("authorize", snapshot=self.snapshot(kind, **facts))[
            "decision"
        ]
        if decision["verdict"] not in ("ALLOW", "DENY"):
            raise ValueError(decision)
        return decision["verdict"] == "ALLOW"
