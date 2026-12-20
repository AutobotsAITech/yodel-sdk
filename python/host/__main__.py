"""Run a protected synthetic workflow using only sandbox identities."""

import argparse
import asyncio
import json
from .sandbox import sandbox, credential, Lab
from .runtime import Runtime
from .temporal import Relay, server
from yodel.world import registry
from .controller import Host
from .gateway import Gateway
from .policy import require


async def durable(lab: Lab, case: str, variant: str, seed: int) -> None:
    key = case + "." + variant
    runtime = Runtime(lab)
    runtime.start(key, case, variant, seed)
    async with server() as client:
        relay = Relay(lab, client)
        async with relay.worker():
            handle = await relay.start(key)
            while await relay.deliver(key, handle) == "ACTIVE":
                pass
            await handle.result()
            print(
                json.dumps(
                    dict(
                        events=runtime.result(key)["events"],
                        view=runtime.inspect(key, credential(lab.dep, expires=2000000)),
                        provider=lab.history(),
                        historyEvents=len((await handle.fetch_history()).events),
                    ),
                    indent=2,
                )
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow", choices=["dinner", "shopping", "returns"])
    parser.add_argument("--lose-reply", action="store_true")
    parser.add_argument(
        "--case", choices=sorted(registry()), help="Run with PostgreSQL and Temporal"
    )
    parser.add_argument("--variant")
    parser.add_argument("--seed", type=int, default=1729)
    args = parser.parse_args()
    if args.case or args.workflow == "returns":
        case = args.case or ("RET05" if args.lose_reply else "RET01")
        entry = registry()[case]
        variant = args.variant or next(iter(entry["variants"]))
        if (
            args.workflow != entry["name"]
            or variant not in entry["variants"]
            or not 0 <= args.seed < 2**63
        ):
            parser.error("Invalid package, variant or seed")
        with sandbox(1) as labs:
            asyncio.run(durable(labs[0], case, variant, args.seed))
        return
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
