//! Engine-owned primitives. No implementation is imported from a bundle.
//! Dispatch uses the unqualified function name, so no package name is built in.
//! The compiler only admits a function whose implementation digest over
//! name, arguments and behavior is listed in `primitive_dependencies.json`.
use crate::*;

/// Whether a predicate needs the current offer for the listing it is given.
pub fn reads_offer(name: &str) -> bool {
    matches!(
        name.rsplit('.').next(),
        Some("eligibleListing" | "matchesSelectedOffer")
    )
}
pub fn predicate(name: &str, args: &[V], snap: &V, offer: &V) -> Option<bool> {
    let first = args.first()?;
    let second = args.get(1).unwrap_or(&V::Null);
    let selection = &snap["selection"];
    let vendor = &snap["vendor"];
    let (_, local) = name.rsplit_once('.')?;
    Some(match local {
        "matchesSearch" => obj(first).iter().all(|(k, v)| second[k] == *v),
        "noDuplicateContact" => first["scopeComplete"] == true && first["conflicting"] == false,
        "eligibleListing" => {
            offer["available"] == true
                && offer["listing"] == *first
                && ["location", "region", "category"]
                    .iter()
                    .all(|k| offer[*k] == second[*k])
                && s(&second["start"]) <= s(&offer["availableAt"])
                && s(&offer["availableAt"]) < s(&second["end"])
        }
        "matchesSelectedOffer" => selection["candidate"] == *first && selection["offer"] == *offer,
        "preferredVendor" => arr(&second["preferred"]).contains(first),
        "eligibleVendor" => vendor["eligible"] == true && vendor["vendor"] == *first,
        "verifiedRecipient" => vendor["vendor"] == *first && vendor["recipient"] == *second,
        "permittedFields" => first["purpose"] == "Inquiry" && first["channel"] == "VendorAPI",
        "matchesProviderRequest" => {
            first["payloadDigest"] == digest(second)
                && first["request"] == format!("provider-{}", s(&second["operation"]))
        }
        "withinAuthorizedInterval" => {
            s(&snap["admission"]) <= s(&first["effective"])
                && s(&first["effective"]) < s(&snap["deadline"])
                && s(&first["effective"]) <= s(&snap["instant"])
        }
        "oneVerifiedDelivery" => {
            let deliveries = arr(&first["deliveries"]);
            first["scopeComplete"] == true
                && first["futureExcluded"] == true
                && first["atMostOne"] == true
                && deliveries.contains(&snap["receipt"])
                && deliveries.iter().all(|d| d == &snap["receipt"])
        }
        _ => return None,
    })
}
