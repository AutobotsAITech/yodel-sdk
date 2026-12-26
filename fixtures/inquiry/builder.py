from yodel import Package, Declaration
from yodel.builder import Goal, Action, Approval, Allow, Evidence

package = Package(
    "inquiry",
    "market.pilot",
    (
        Goal(
            name="FindAndContact",
            input="t: ListingRequest",
            subject="t.requester",
            require=("noDuplicateContact(history, subject)",),
            limits={
                "elapsed": "24h",
                "reads": 10,
                "writes": 1,
                "disclosures": 1,
                "contacts": 1,
                "interruptions": 2,
                "tokens": 20000,
                "inferenceCost": "$2",
                "steps": 30,
            },
            allow=(
                "ReadCatalog",
                Allow(
                    action="SearchListings",
                    alias="q",
                    require=("matchesSearch(q, t)",),
                    limits={"elapsed": "15s"},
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
                    limits={"writes": 1},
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
                "e.status == DeliveryStatus.Delivered",
            ),
        ),
        Action(
            name="ContactVendor",
            input="p: Inquiry",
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
            confirm="VendorDelivery",
        ),
    ),
)
