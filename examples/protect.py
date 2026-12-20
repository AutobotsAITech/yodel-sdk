"""Minimal sandbox integration. Same command identities as a graph delivery."""

from yodel import Data, digest
from host.gateway import Gateway


def protect(
    gateway: Gateway, principal: Data, worker: Data, key: str, now: int
) -> Data:
    proposal = gateway.submit(
        principal,
        dict(id=digest([key, "start"]), objective=key, subject=key, expected=0),
        now,
    )
    if proposal.get("roles") or "operation" not in proposal:
        return proposal
    op = proposal["operation"]
    held = gateway.enforce(
        principal,
        dict(id=digest([key, "hold"]), operation=op, expected=proposal["sequence"]),
        now,
    )
    if held.get("phase") != "RESERVED":
        return held
    return gateway.dispatch(worker, op, now)
