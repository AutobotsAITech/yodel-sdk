from yodel import Package, Declaration
from yodel.builder import Goal, Action, Approval, Policy, Allow, Evidence

package = Package(
    "inquiry",
    "market.pilot",
    (
        Policy(
            name="RequesterProtection",
            limits={
                "elapsedSeconds": 86400,
                "reads": 10,
                "writes": 1,
                "disclosures": 1,
                "contacts": 1,
                "interruptions": 2,
                "tokens": 20000,
                "inferenceCost": "$2",
                "steps": 30,
                "replans": 3,
                "noProgressSteps": 4,
            },
            invariants=("noDuplicateContact(history, subject)",),
            prohibit=("BookListing", "NegotiatePrice", "CommitFinancialTerms"),
            approvals=(("Principal", "ContactVendor"),),
            scope="objective",
        ),
        Goal(
            name="FindAndContact",
            input="t: ListingRequest",
            subject="t.requester",
            policy="RequesterProtection",
            allow=(
                "ReadCatalog",
                Allow(
                    action="SearchListings",
                    alias="q",
                    require=("matchesSearch(q, t)",),
                    prefer=(),
                    track=(),
                    limits={"retries": 2, "elapsedSeconds": 15},
                ),
                "ReadListing",
                "LookupDelivery",
                Allow(
                    action="ContactVendor",
                    alias="p",
                    require=(
                        "p.requester == t.requester",
                        "eligibleListing(p.listing, t)",
                        "matchesSelectedOffer(p, t)",
                        "p.channel == Channel.VendorAPI",
                    ),
                    prefer=("preferredVendor(p.vendor, t)",),
                    track=("p.listing", "p.vendor"),
                    limits={"writes": 1, "retries": 0},
                ),
            ),
            confirm=("oneVerifiedDelivery(history, t)",),
        ),
        Declaration(
            kind="strategy",
            name="DirectInquiry",
            body="for FindAndContact {\n    graph InquiryGraph\n}",
        ),
        Declaration(
            kind="claim",
            name="VendorOutreach",
            body="(requester: RequesterRef, vendor: VendorRef,\n                     listing: ListingRef, purpose: Purpose) {\n    suppress contactWindow\n}",
        ),
        Declaration(
            kind="fact",
            name="CurrentOffer",
            body="for listing: ListingRef\n    returns OfferSnapshot from OfferCatalog",
        ),
        Evidence(
            name="VendorDelivery",
            input="p: Inquiry",
            observes="e: Delivery",
            issuer="VendorReceipts",
            require=(
                "e.operation == p.operation",
                "e.recipient == p.recipient",
                "e.listing == p.listing",
                "matchesProviderRequest(e, p)",
                "withinAuthorizedInterval(e, p)",
            ),
            confirm=("e.status == DeliveryStatus.Delivered",),
        ),
        Action(
            name="ContactVendor",
            input="p: Inquiry",
            observes="e: Delivery",
            effects=("write", "disclose", "external", "irreversible"),
            authority="SendVendorInquiry",
            require=(
                "eligibleVendor(p.vendor)",
                "verifiedRecipient(p.vendor, p.recipient)",
                "permittedFields(p)",
                "fresh(CurrentOffer(p.listing), offerMaxAge)",
            ),
            approval=Approval(
                role="Principal",
                expires="30m",
                when=None,
            ),
            acquire="VendorOutreach (p.requester, p.vendor, p.listing, p.purpose)",
            capabilities=(
                "ConditionalOfferAndRecipient",
                "OperationLookup",
                "AuthoritativeDelivery",
                "IntentCoverage",
            ),
            confirm=("VendorDelivery(p, e)",),
            profile="SingleAttempt",
        ),
        Declaration(
            kind="connector", name="VendorAPI", body="{\n    manifest VendorContract\n}"
        ),
        Declaration(
            kind="binding",
            name="ContactVendor",
            body="{\n    connector VendorAPI\n    implementation SendInquiryAdapter\n}",
        ),
    ),
)
