"""Cross-read records with each build's own locked core."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile

import yodel as y
from host.policy import guarantee, require
from host.sandbox import attest, contracts
from yodel.replay import write
from candidate import PRIOR, sha

# Runs in an isolated interpreter in each checkout. Only captured decisions
# cross versions. No activities, models, adapters, exporters or timers run.
READER = """
import sys
sys.path.insert(0,"python")
import yodel as y
from yodel import inquiry
from yodel.world import reference,instant
from yodel.simulation import simulate
from yodel.replay import seal,replay
from pathlib import Path

path=Path(sys.argv[1])
if not path.exists():
    runs=[simulate(c,v,int(sys.argv[2])) for c,v in [("DIN06","lost"),("BUY03","decline"),("RET01","base")]]
    runs.extend(inquiry.run(stage) for stage in ["resolved","verified"])
    ref=reference("Line","L1","lab_0")
    credit=dict(line=ref,amount="80",operation="one")
    snap=dict(tenant="lab_0",subject=ref,request=dict(subject=ref),epoch="1",principal="guest",
        instant=instant(0),cutoff=instant(0),observed=instant(0),deadline=instant(3600),
        history=dict(clear=True,complete=True,verified=False),trusted=True,evidence=[],candidates=[credit],current=[credit])
    if sys.argv[3]=="1.0":
        from yodel.vectors import run
        runs.extend(run(name) for name in ("AP03","AP05","AP12"))
    path.write_bytes(y.canonical(dict(runs=list(map(seal,runs)),refund=snap)))
data=y.decode(path.read_bytes())
out=dict(bundles={k:y.compile(k)["semanticDigest"] for k in ["inquiry","refund","shopping","dinner","returns"]},
    records=[y.digest(replay(r)) for r in data["runs"]],refund=y.evaluate("refund",data["refund"])["decision"])
if sys.argv[3]=="1.0":
    out["bundles"]["accounting.ap"]=y.compile("accounting.ap")["semanticDigest"]
print(y.canonical(out).decode())
"""


def compatibility(root, seed, prior=PRIOR):
    with tempfile.TemporaryDirectory() as tmp:
        old = Path(tmp) / "prior"
        old.mkdir()
        tar = old.parent / "src.tar"
        subprocess.run(["git", "archive", prior, "-o", tar], check=True)
        subprocess.run(["tar", "xf", tar, "-C", old], check=True)
        subprocess.run(
            ["cargo", "build", "--release", "--offline", "--locked"],
            cwd=old,
            check=True,
        )
        for direction, sender, reader in [
            ("upgrade", old, y.ROOT),
            ("rollback", y.ROOT, old),
        ]:
            path = root / (direction + "-fixture.json")

            def execute(folder):
                return y.decode(
                    subprocess.check_output(
                        [
                            sys.executable,
                            "-I",
                            "-c",
                            READER,
                            path,
                            str(seed),
                            "0.9" if prior == PRIOR else "1.0",
                        ],
                        cwd=folder,
                        env={"PATH": os.environ["PATH"]},
                    )
                )

            original = execute(sender)
            require(execute(reader) == original, "REPLAY_DRIFT")
            write(
                root / (direction + ".json"),
                dict(
                    original,
                    prior=prior,
                    priorCore=sha(old / "target/release/yodel-core"),
                    currentCore=sha(y.CORE),
                    fixture=sha(path),
                ),
            )
    diffs = {}
    for name, contract in contracts().items():
        installed = attest(contract, "review")
        before = guarantee(contract, installed, "review", 1, 86400)
        after = guarantee(contract, installed, "review", 86400, 86400)
        require(
            before["eligible"] and (not contract["requires"] or not after["eligible"]),
            "EXPIRY",
        )
        diffs[name] = dict(before=before, expired=after)
    write(root / "guarantees.json", diffs)
