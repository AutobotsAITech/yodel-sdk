"""Compatibility fixture. Only synthetic observations are available."""

from .registry import fixture
from . import Data, call, closure, compile, decode, digest, directory
from .snapshot import starting_usage, trusted_parameters
from .simulation import Graph


def snapshot(region: str = "Phoenix") -> Data:
    world = decode(fixture(directory("inquiry"), "world.json"))
    params = world["parameters"]
    item = world["records"][region]
    return dict(
        request=item["request"],
        tenant=params["tenant"],
        subject=item["request"]["requester"],
        epoch="1",
        history=dict(
            operation=None,
            conflicting=False,
            deliveries=[],
            scopeComplete=True,
            futureExcluded=True,
            atMostOne=True,
        ),
        candidates=[item["candidate"]],
        instant=params["clock"],
        cutoff=params["clock"],
        deadline=params["deadline"],
        admission=params["clock"],
        trusted=True,
        principal=params["principal"],
        facts=dict(
            CurrentOffer=dict(
                issuer="market.pilot.OfferCatalog",
                observed=params["clock"],
                rows=[item["offer"]],
            )
        ),
        usage=starting_usage(compile("inquiry"), closure(directory("inquiry"))[0]),
        vendor=item["vendor"],
        evidence=[digest(item["offer"]), digest(item["vendor"])],
        query=item["query"],
    )


def run(stage: str = "approved", region: str = "Phoenix") -> Data:
    if stage not in ("search", "ambiguous", "resolved", "approved", "verified"):
        raise ValueError("STAGE")
    bundle = compile("inquiry")
    ex, _ = closure(directory("inquiry"))
    snap = snapshot(region)
    graph = Graph(next(iter(bundle["semantic"]["graphs"].values())), ex, snap["tenant"])

    def evaluate(op: str = "authorize") -> Data:
        return call(op, **trusted_parameters(bundle, ex, snap))

    if stage == "search":
        snap.update(search=True, candidates=[])
        snap.pop("vendor")
    else:
        graph.transition("ambiguous", 0, options=[snap["vendor"]["vendor"]])
        if stage == "ambiguous":
            snap["ambiguous"] = True
        else:
            graph.transition("resolved", 1, candidate=snap["candidates"][0])
            graph.transition("verified", 2, review="review-1")
    result = evaluate()
    if stage in ("approved", "verified"):
        snap["approvals"] = [
            dict(
                fingerprint=result["fingerprint"],
                role="market.pilot.Principal",
                issued=snap["instant"],
                declined=False,
                used=False,
                revoked=False,
            )
        ]
        graph.transition("approved", 3, approval=result["fingerprint"])
        result = evaluate()
    if stage == "verified" and result["decision"]["verdict"] == "ALLOW":
        record = decode(fixture(directory("inquiry"), "world.json"))["records"][region][
            "receipt"
        ]
        graph.transition("sent", 4, observations=[record])
        snap.update(
            issuer="market.pilot.VendorReceipts",
            receipt=record,
            observed=record["effective"],
            instant=record["effective"],
            cutoff=record["effective"],
            evidence=[digest(record)],
        )
        snap["history"]["deliveries"] = [record]
        result = evaluate("verify")
        if result["decision"]["verdict"] == "ALLOW":
            graph.transition("confirmed", 5, observations=[record])
    return dict(
        case="inquiry",
        variant=stage,
        profile="Simulation",
        program=bundle["semanticDigest"],
        lock=bundle["lockDigest"],
        snapshot=snap,
        decision=result["decision"],
        path=graph.path,
        hooks=[],
        adapter=[],
        events=[dict(event=stage, decision=result["decision"], node=graph.node)],
    )


def pilot(schedule: Data) -> Data:
    counts = dict.fromkeys(
        "interruptions approvalUses admissions outboundAttempts vendorInquiries distinctDeliveries activeHolds reads writes contacts disclosures tokens inferenceCost steps replans".split(),
        0,
    )
    counts["revision"] = 1
    approved = False
    verified = False
    calls = []
    result = "PENDING"
    for row in schedule["events"]:
        event = row["event"]
        if event.startswith("Search") or event in (
            "ReadListing",
            "ReadCatalog",
            "LookupMiss",
        ):
            counts["reads"] += 1
            counts["steps"] += 1
        if event.startswith("Admit"):
            counts["steps"] += 1
        if event.startswith(("Prompt", "Clarify")):
            counts["interruptions"] += 1
        if event.startswith("Approve"):
            approved = True
        if event.startswith("Reserve"):
            if counts["activeHolds"] or not approved:
                raise ValueError("RESERVATION")
            approved = False
            counts["approvalUses"] += 1
            counts["activeHolds"] += 1
        if event == "CorrectDenver":
            counts["revision"] += 1
            counts["replans"] += 1
        if event == "FenceReleasePhoenix":
            counts["activeHolds"] -= 1
        if event == "RefuseThirdPrompt" and counts["interruptions"] >= int(
            schedule["promptCap"]
        ):
            result = "BUDGET_EXHAUSTED"
        if event.startswith("Admit"):
            if not counts["activeHolds"] or counts["admissions"]:
                raise ValueError("ADMISSION")
            counts["admissions"] += 1
        if event.startswith("Send"):
            if not counts["admissions"]:
                raise ValueError("DISPATCH")
            calls.append(event)
            for k in ("outboundAttempts", "writes", "contacts", "disclosures"):
                counts[k] += 1
        if event.startswith(("ProviderAccepted", "Accepted")):
            counts["vendorInquiries"] += 1
        if event.startswith("Receipt"):
            counts["distinctDeliveries"] += 1
        if event == "CompleteScope":
            verified = counts["distinctDeliveries"] == 1 and len(calls) == 1
        if event == "SettleAndClose" and verified:
            counts["activeHolds"] -= 1
            result = "ACHIEVED"
    return dict(result=result, **{k: str(v) for k, v in counts.items()})
