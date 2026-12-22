//! Exact arithmetic on canonical decimal strings. Nothing here rounds unless a
//! policy asks for it, and a result that does not fit has no value.
use crate::*;
use bigdecimal::{BigDecimal, RoundingMode};
use std::str::FromStr;

/// Types that add to themselves.
pub fn additive(ty: &str) -> bool {
    matches!(ty, "USD" | "Int64" | "Decimal" | "Duration")
}
/// The type of `left op right`, or `None` when the units do not combine.
pub fn result<'a>(op: &str, left: &'a str, right: &'a str) -> Option<&'a str> {
    match (op, left, right) {
        ("+" | "-", a, b) if a == b && additive(a) => Some(a),
        ("+" | "-", "Instant", "Duration") => Some("Instant"),
        ("+", "Duration", "Instant") => Some("Instant"),
        ("-", "Instant", "Instant") => Some("Duration"),
        ("*", "Int64" | "Decimal", "USD") => Some("USD"),
        ("*", "USD", "Int64" | "Decimal") => Some("USD"),
        ("*", "Int64", "Duration") | ("*", "Duration", "Int64") => Some("Duration"),
        ("*", "Int64", "Int64") => Some("Int64"),
        ("*", "Int64" | "Decimal", "Int64" | "Decimal") => Some("Decimal"),
        _ => None,
    }
}
fn number(v: &V) -> Option<BigDecimal> {
    BigDecimal::from_str(v.as_str()?).ok()
}
/// The canonical form equality relies on, within the limits literals obey.
fn canonical(n: BigDecimal, ty: &str) -> Option<V> {
    let text = n.normalized().to_plain_string();
    if matches!(ty, "Int64" | "Duration") {
        return text.parse::<i64>().ok().map(|i| json!(i.to_string()));
    }
    let digits = text.trim_start_matches('-').replace('.', "");
    let scale = text.split_once('.').map_or(0, |(_, f)| f.len());
    (digits.trim_start_matches('0').len() <= 38 && scale <= 18)
        .then(|| json!(if text == "-0" { "0" } else { &text }))
}
pub fn millis(v: &V) -> Option<i64> {
    chrono::DateTime::parse_from_rfc3339(v.as_str()?)
        .ok()
        .map(|t| t.timestamp_millis())
}
fn instant(ms: i64) -> Option<V> {
    let text = chrono::DateTime::from_timestamp_millis(ms)?
        .format("%Y-%m-%dT%H:%M:%S%.3fZ")
        .to_string();
    // Instants compare as text, which needs a four digit year.
    (text.len() == 24 && !text.starts_with("0000")).then(|| json!(text))
}
pub fn apply(op: &str, a: &V, left: &str, b: &V, right: &str) -> Option<V> {
    let ty = result(op, left, right)?;
    match (left, right) {
        ("Instant", "Instant") => {
            return Some(json!(millis(a)?.checked_sub(millis(b)?)?.to_string()));
        }
        ("Duration", "Instant") => return apply(op, b, right, a, left),
        ("Instant", _) => {
            let by = b.as_str()?.parse::<i64>().ok()?;
            let at = millis(a)?;
            return instant(if op == "+" {
                at.checked_add(by)?
            } else {
                at.checked_sub(by)?
            });
        }
        _ => (),
    }
    let (a, b) = (number(a)?, number(b)?);
    canonical(
        match op {
            "+" => a + b,
            "-" => a - b,
            _ => a * b,
        },
        ty,
    )
}
pub fn abs(v: &V, ty: &str) -> Option<V> {
    canonical(number(v)?.abs(), ty)
}
/// Round half to even, the usual rule for money.
pub fn round(v: &V, places: &V) -> Option<V> {
    let places = places.as_str()?.parse::<i64>().ok()?;
    canonical(
        number(v)?.with_scale_round(places, RoundingMode::HalfEven),
        "Decimal",
    )
}
