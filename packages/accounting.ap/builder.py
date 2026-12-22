"""Trusted accounting build, using the public descriptors and attached graph."""

from pathlib import Path
import yodel as y

ROOT = Path(__file__).resolve().parent
NAME = "accounting.ap"
CAPABILITIES = "BusinessKeyUniqueness ConditionalAppend FinalReceipt IntentCoverage OperationLookup".split()
SLOTS = dict(
    packet="PacketView",
    index="LedgerView",
    extraction="Extraction",
    investigation="Investigation",
    disposition="Disposition",
    review="Text",
    approval="Text",
    wait="Text",
    observation="Text",
    proof="Text",
    blocker="Text",
    correction="Text",
    event="Text",
)
PATCHES = dict(
    load="packet index",
    extract="extraction",
    match="disposition proof",
    investigate="investigation",
    clarify="wait correction",
    review="review",
    approve="approval wait",
    refresh="packet index",
    draft="observation",
    file="observation",
    verify="proof",
    recover="observation blocker",
    wait="event",
)


def build():
    pkg = y.Package(NAME, root=ROOT)
    pkg.module("module.yodel")
    pkg.include("agents", "graphs", "tests")
    ex = pkg.exports
    for entity in "Invoice Vendor Organization PO GoodsReceipt Period".split():
        pkg.entity(entity)
        ex["aliases"][entity + "Ref"] = f"EntityRef<{entity}>"
    ex.update(
        nominalIds=["Id", "OperationId"],
        roles=["Accountant"],
        authorities=["ReadAP", "VerifyAP", "CreateAPDraft", "FileException"],
        excluded=["InitiatePayment", "PostEntry", "ChangeBankDetails"],
    )
    ex["enums"].update(
        Reason=["MATCH", "REFERENCE", "QUANTITY", "AMOUNT"],
        Kind=["DRAFT", "CASE"],
        ReceiptStatus=["Pending", "Committed", "Rejected"],
    )
    pkg.define("Request", dict(organization="OrganizationRef", invoice="InvoiceRef"))
    pkg.define("Query", dict(request="Request", operation="Optional<OperationId>"))
    pkg.define(
        "Key", dict(organization="OrganizationRef", vendor="VendorRef", number="Text")
    )
    pkg.define(
        "Versions",
        dict.fromkeys(
            "organization invoice document vendor po receipt period account rules".split(),
            "Id",
        ),
    )
    pkg.define("DocumentView", dict(document="List<Text>", pageRefs="List<Id>"))
    pkg.define("Extraction", dict(values="List<Text>", citations="List<Int64>"))
    pkg.define(
        "MismatchView", dict(reason="Reason", po="PORef", receipt="GoodsReceiptRef")
    )
    pkg.define("Investigation", dict(code="Reason", citations="List<Id>"))
    common = dict(
        key="Key",
        po="PORef",
        receipt="GoodsReceiptRef",
        period="PeriodRef",
        amount="USD",
    )
    line = dict(common, account="Text", currency="Text", qty="Int64", price="USD")
    pkg.define(
        "PacketView",
        dict(
            line,
            request="Request",
            versions="Versions",
            document="DocumentView",
            ordered="Int64",
            received="Int64",
            approvedPrice="USD",
            approvedTotal="USD",
            recomputedTotal="USD",
            poVendor="VendorRef",
            receiptPO="PORef",
            active="Bool",
            opened="Bool",
            approved="Bool",
            supported="Bool",
            complete="Bool",
        ),
    )
    pkg.define("Payload", dict(line, kind="Kind", reason="Reason"))
    pkg.define(
        "Disposition",
        dict(
            common,
            request="Request",
            operation="OperationId",
            vendor="VendorRef",
            number="Text",
            kind="Kind",
            payload="Payload",
            versions="Versions",
        ),
    )
    pkg.define(
        "Receipt",
        dict(
            operation="OperationId",
            key="Key",
            kind="Kind",
            payload="Payload",
            status="ReceiptStatus",
            record="Id",
            effectiveAt="Instant",
        ),
    )
    pkg.define(
        "LedgerView",
        dict(
            request="Request",
            key="Key",
            records="List<Receipt>",
            pending="Bool",
            cursor="Id",
            final="Bool",
            complete="Bool",
        ),
    )
    pkg.define(
        "History",
        dict(
            clear="Bool",
            verified="Bool",
            vacant="Bool",
            matched="Bool",
            supported="Bool",
            frozen="Disposition",
            timely="Bool",
        ),
    )
    pkg.define(
        "APState",
        dict(
            {k: f"Optional<{v}>" for k, v in SLOTS.items()},
            request="Request",
            revision="Int64",
            plan="Int64",
            sequence="Int64",
            remaining="List<Int64>",
            deadline="Instant",
        ),
    )
    for issuer, ty in dict(
        Catalog="PacketView", LedgerIndex="LedgerView", Ledger="Receipt"
    ).items():
        pkg.fact(issuer, ty)

    def pred(name, args, *tests):
        pkg.predicate(name, y.Expr(tuple(args.split()), tests))

    pred("noConflictingDisposition", "History InvoiceRef", ("arg0.clear", True))
    pred(
        "dispositionVerified",
        "History Request",
        ("arg0.verified", True),
        ("arg0.clear", True),
        ("arg0.timely", True),
    )
    pred("scopedRead", "Query InvoiceRef", ("arg0.request.invoice", "arg1"))
    pred(
        "validSource",
        "PacketView Query",
        ("arg0.request", "arg1.request"),
        ("arg0.complete", True),
    )
    pred("validIndex", "LedgerView Query", ("arg0.request", "arg1.request"))
    pred(
        "exactCandidate",
        "Disposition",
        ("arg0", "history.frozen"),
        ("history.supported", True),
    )
    pred("vacant", "Disposition", ("history.vacant", True))
    pred(
        "verifiedMatch",
        "Disposition",
        ("history.matched", True),
        ("arg0.kind", "arg0.payload.kind"),
    )
    pred(
        "verifiedMismatch",
        "Disposition",
        ("history.matched", False),
        ("arg0.kind", "arg0.payload.kind"),
    )
    pred(
        "acceptedInWindow",
        "Receipt Disposition",
        ("arg0.operation", "arg1.operation"),
        ("arg0.key", "arg1.key"),
    )
    pkg.outcome("DispositionProof", ())
    for write in (False, True):
        bindings = (
            {"AppendDraft": "CreateDraftBill", "AppendCase": "CreateReviewCase"}
            if write
            else {"ReadPacket": "LoadPacket", "ReadIndex": "InspectLedger"}
        )
        pkg.manifest(
            "APWriteContract" if write else "APReadContract",
            dict(
                mode="SIMULATION_ONLY",
                profile="SingleAttempt" if write else "ReadOnly",
                effect=["disclose", "external", "irreversible", "write"]
                if write
                else ["internal", "read"],
                requires=["accounting.core." + c for c in CAPABILITIES]
                if write
                else [],
                implementations={k: NAME + "." + v for k, v in bindings.items()},
                verificationReads="2" if write else "0",
                costs=dict(writes="1", steps="1", disclosures="1")
                if write
                else dict(reads="1", steps="1"),
                permittedFields=["reference"] if write else ["request"],
            ),
        )
    for id, model, view, out, tokens in [
        ("ExtractInvoice", "extract", "DocumentView", "Extraction", 3000),
        ("Investigate", "review", "MismatchView", "Investigation", 1000),
    ]:
        pkg.agent(
            y.AgentSpec(
                id,
                "1.0.0",
                "StructuredRunner",
                f"ap.{model}.v1",
                f"agents/{model}.txt",
                {"temperature": "0"},
                view,
                out,
                tuple(ex["records"][view]),
                y.Limits(1, tokens, 30),
            )
        )
    descriptor = y.decode(y.read(ROOT, "graphs/InvoiceReconciliationGraph.json"))
    graph = y.Graph("InvoiceReconciliationGraph", descriptor["entry"])
    for k, n in descriptor["nodes"].items():
        pkg.harness(
            y.Harness(
                n["harness"],
                ("Check" + k.title(),),
                tuple(PATCHES[k].split()),
                tuple(sorted(n["edges"])),
                agent=n["agent"],
                handler=None if n["agent"] else k,
            )
        )
        graph.node(
            k,
            **{
                field: n[field]
                for field in ["role", "harness", "agent", "tools", "input", "output"]
            },
            requires=tuple(n.get("requires", ())),
        )
        graph.route(k, **n["edges"])
        for tag, result in n.get("results", {}).items():
            graph.result(k, tag, **result)
    for field, fact in descriptor["facts"].items():
        graph.fact(field, fact)
    for k, v in descriptor["bounds"].items():
        graph.bound(k, v)
    pkg.graph(graph, state="APState")
    return pkg.seal()


if __name__ == "__main__":
    sources, lock = build()
    (ROOT / "exports.json").write_bytes(y.canonical(sources["exports"]))
    (ROOT / "yodel.lock").write_bytes(y.canonical(lock))
    print(y.compile(sources, lock)["semanticDigest"])
