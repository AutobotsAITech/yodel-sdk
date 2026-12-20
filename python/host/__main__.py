"""Run a single protected booking or checkout using only sandbox identities."""

import argparse
import json
from .sandbox import sandbox, credential
from .controller import Host
from .gateway import Gateway
from .policy import require


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow", choices=["dinner", "shopping"])
    parser.add_argument("--lose-reply", action="store_true")
    args = parser.parse_args()
    with sandbox(1) as labs:
        lab = labs[0]
        dep, ep = lab.dep, lab.endpoints
        principal = credential(dep)
        worker = credential(dep, actor="adapter", role="Gateway")
        app = Host(dep)
        gateway = Gateway(dep, ep.gateway, ep.reader, ep.evidence)
        try:
            kind = args.workflow
            key, amount = ("D17", 2501) if kind == "dinner" else ("P17", 25001)
            item = lab.publish(key, kind, amount)
            proposal = app.submit(
                principal, dict(id="submit", expected=0, objective=key, subject=key), 0
            )
            op = proposal["operation"]
            approved = app.approve(
                principal,
                dict(
                    id="decision",
                    operation=op,
                    expected=proposal["sequence"],
                    review=proposal["review"],
                ),
                1,
            )
            held = app.enforce(
                principal,
                dict(id="reserve", operation=op, expected=approved["sequence"]),
                2,
            )
            require(held.get("phase") == "RESERVED", "RESERVATION")
            claim = item["claims"][0]
            if args.lose_reply:
                ep.fixture.request("fault", claim=claim, name="drop")
            stages = [proposal, approved, held, *gateway.work(worker, 3)]
            if args.lose_reply:
                gateway.close()
                gateway = Gateway(dep, ep.gateway, ep.reader, ep.evidence)
                stages.extend(gateway.work(worker, 63))
                ep.fixture.request("fault", claim=claim, name="clear")
                stages.extend(gateway.work(worker, 303))
            view = app.inspect(principal, op, 304)
            history = lab.history()
            require(
                view["phase"] == "VERIFIED"
                and len(history["calls"]) == len(history["effects"]) == 1,
                "PROOF",
            )
            print(
                json.dumps(
                    dict(
                        simulationOnly=True, stages=stages, view=view, history=history
                    ),
                    indent=2,
                )
            )
        finally:
            app.close()
            gateway.close()


if __name__ == "__main__":
    main()
