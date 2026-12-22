//! What a value of each type looks like when it crosses a boundary. Python and
//! the model schemas read the same table, and its examples test all of them.
use crate::*;
use chrono::{Datelike, NaiveDate};
use regex::Regex;
use std::sync::LazyLock;

struct Primitive {
    json: String,
    pattern: Option<LazyLock<Regex, Box<dyn FnOnce() -> Regex + Send>>>,
    range: Option<(i64, i64)>,
    digits: usize,
    calendar: bool,
}
static TABLE: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("../schemas/primitives.json")).unwrap());
static TYPES: LazyLock<BTreeMap<&str, Primitive>> = LazyLock::new(|| {
    let read = |d: &'static V| Primitive {
        json: s(&d["schema"]["type"]).to_owned(),
        // Compiled on first use, since one request reads only a few types.
        pattern: d["schema"]["pattern"].as_str().map(|p| {
            let make: Box<dyn FnOnce() -> Regex + Send> = Box::new(move || Regex::new(p).unwrap());
            LazyLock::new(make)
        }),
        range: d["range"].as_array().map(|r| {
            let end = |i: usize| s(&r[i]).parse().unwrap();
            (end(0), end(1))
        }),
        digits: d["digits"].as_u64().map_or(usize::MAX, |n| n as usize),
        calendar: d["calendar"] == true,
    };
    obj(&TABLE)
        .iter()
        .map(|(n, d)| (n.as_str(), read(d)))
        .collect()
});

pub fn primitive(ty: &str) -> bool {
    TYPES.contains_key(ty)
}
/// Whether this is the one accepted spelling of a value of a primitive type.
pub fn valid(ty: &str, v: &V) -> bool {
    let Some(p) = TYPES.get(ty) else {
        return false;
    };
    if p.json == "boolean" {
        return v.is_boolean();
    }
    let Some(text) = v.as_str() else {
        return false;
    };
    p.pattern.as_ref().is_none_or(|r| r.is_match(text))
        && p.range
            .is_none_or(|(low, high)| text.parse::<i64>().is_ok_and(|n| (low..=high).contains(&n)))
        && (p.digits == usize::MAX || {
            let digits = text.trim_start_matches('-').replace('.', "");
            digits.trim_start_matches('0').len() <= p.digits
        })
        && (!p.calendar
            || NaiveDate::parse_from_str(&text[..10], "%Y-%m-%d").is_ok_and(|d| d.year() > 0))
}
/// The type a name stands for, without its package prefix or any alias.
pub fn resolve(ty: &str, ex: &V, depth: u8) -> Result<String, String> {
    ensure(depth < 24, "TYPE_CYCLE")?;
    let local = ty.strip_prefix(s(&ex["module"]));
    let n = local.and_then(|t| t.strip_prefix('.')).unwrap_or(ty);
    if let Some((base, arg)) = n.strip_suffix('>').and_then(|x| x.split_once('<')) {
        return Ok(if base == "EntityRef" {
            n.to_owned()
        } else {
            format!("{base}<{}>", resolve(arg, ex, depth + 1)?)
        });
    }
    match ex["aliases"][n].as_str() {
        Some(target) => resolve(target, ex, depth + 1),
        None => Ok(n.to_owned()),
    }
}
/// The type of a budget's limit, if the language has that budget.
pub fn meter(name: &str) -> Option<&'static str> {
    match name {
        "inferenceCost" | "spend" | "liability" => Some("USD"),
        "elapsedSeconds" | "reads" | "writes" | "disclosures" | "contacts" | "interruptions"
        | "tokens" | "steps" | "replans" | "noProgressSteps" | "retries" | "lookups"
        | "refreshes" | "candidateChecks" | "updates" | "clarifications" | "activeSeconds" => {
            Some("Int64")
        }
        _ => None,
    }
}
/// Check what a host says it has used of one budget.
pub fn check_usage(name: &str, used: &V) -> Result<(), String> {
    let ty = match name {
        // Token costs can be fractions of a cent.
        "inferenceCost" => Some("Decimal"),
        _ => meter(name),
    };
    let fits = ty.is_some_and(|ty| valid(ty, used)) && !s(used).starts_with('-');
    ensure(fits, &format!("USAGE {name}"))
}
/// Check a value against any type the exports declare. Records are closed.
pub fn check(v: &V, ty: &str, ex: &V, tenant: &V) -> Result<(), String> {
    let ty = &*resolve(ty, ex, 0)?;
    let inner = |name: &str| ty.strip_prefix(name).and_then(|t| t.strip_suffix('>'));
    if let Some(item) = inner("Optional<") {
        return if v.is_null() {
            Ok(())
        } else {
            check(v, item, ex, tenant)
        };
    }
    if let (Some(item), Some(list)) = (inner("List<"), v.as_array()) {
        return list.iter().try_for_each(|x| check(x, item, ex, tenant));
    }
    if let Some(fields) = ex["records"][ty].as_object() {
        let closed = v
            .as_object()
            .is_some_and(|r| r.len() == fields.len() && fields.keys().all(|k| r.contains_key(k)));
        ensure(closed, &format!("CLOSED_RECORD {ty}"))?;
        return fields
            .iter()
            .try_for_each(|(k, t)| check(&v[k], s(t), ex, tenant));
    }
    let fits = if let Some(kind) = inner("EntityRef<") {
        obj(v).len() == 4
            && v["type"] == kind
            && v["tenant"] == *tenant
            && ["id", "tenant", "catalog"]
                .iter()
                .all(|k| !s(&v[*k]).is_empty())
    } else if arr(&ex["nominalIds"]).iter().any(|n| n == ty) {
        v.is_string()
    } else if let Some(members) = ex["enums"][ty].as_array() {
        v.is_string() && members.contains(v)
    } else {
        valid(ty, v)
    };
    ensure(fits, &format!("TYPE {ty}"))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn every_primitive_accepts_and_rejects_its_examples() {
        for (ty, d) in obj(&TABLE) {
            for v in arr(&d["accept"]) {
                assert!(valid(ty, v), "{ty} refused {v}")
            }
            for v in arr(&d["reject"]) {
                assert!(!valid(ty, v), "{ty} accepted {v}")
            }
        }
    }
}
