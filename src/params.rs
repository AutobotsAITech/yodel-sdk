//! Values a policy lets its project set. They are settled once, before anything else
//! is compiled, and every rule then reads the plain literal.
use crate::syntax::{LANGUAGE, Problem, SCALARS};
use crate::*;

fn ordered(ty: &str) -> bool {
    matches!(ty, "Int64" | "Decimal" | "USD" | "Duration")
}
fn below(a: &V, b: &V, ty: &str) -> bool {
    engine::order(a, b, ty).is_ok_and(|x| x.is_lt())
}
/// Whether a value may stand in for a literal of this type.
fn fits(ty: &str, v: &V) -> Result<(), String> {
    ensure(
        types::valid(ty, v),
        &format!("PARAM_TYPE {v} is not a {ty}"),
    )?;
    // The language has no way to write a length of time that isn't positive.
    ensure(
        ty != "Duration" || below(&json!("0"), v, ty),
        &format!("PARAM_RANGE {v} is not a positive Duration"),
    )
}
fn within(v: &V, d: &V, what: &str) -> Result<(), String> {
    let (ty, bounds) = (s(&d["type"]), arr(&d["bounds"]));
    let [low, high] = bounds else { return Ok(()) };
    ensure(
        !below(v, &low[2], ty) && !below(&high[2], v, ty),
        &format!(
            "PARAM_RANGE {what} {} is outside {} .. {}",
            s(v),
            s(&low[2]),
            s(&high[2])
        ),
    )
}
/// The declaration by itself. A bad default is an error even if it is never used.
fn declared(d: &V) -> Result<(), (&'static str, String)> {
    let ty = s(&d["type"]);
    let typed = |v: &V| {
        ensure(
            v[0] == ty,
            &format!("PARAM_TYPE expected {ty} got {}", s(&v[0])),
        )
    };
    typed(&d["default"]).map_err(|e| ("default", e))?;
    if let [low, high] = arr(&d["bounds"]) {
        let bad = |e| ("bounds", e);
        ensure(ordered(ty), &format!("PARAM_RANGE {ty} has no order")).map_err(bad)?;
        typed(low).and_then(|_| typed(high)).map_err(bad)?;
        ensure(
            !below(&high[2], &low[2], ty),
            "PARAM_RANGE the first bound is above the second",
        )
        .map_err(bad)?;
    }
    within(&d["default"][2], d, "the default").map_err(|e| ("default", e))
}
/// What the parameters come to: the part that the program's digest covers, and where
/// each value came from. Each declaration becomes the constant it stands for.
pub fn resolve(ast: &mut V, given: &V, module: &str) -> Result<Option<(V, V)>, Vec<Problem>> {
    let about = |rule: String, text: String| Problem {
        text,
        rule,
        ..Default::default()
    };
    let fail = |text: &str| vec![about(module.into(), text.into())];
    let empty = given.is_null() || given.as_object().is_some_and(|m| m.is_empty());
    if !given.is_null() && !given.is_object() {
        return Err(fail("PARAM_TYPE parameters is not a table"));
    }
    let language = ast["language"].as_str().unwrap_or(LANGUAGE);
    if language == LANGUAGE && !empty {
        return Err(fail("PARAM_LANGUAGE"));
    }
    let mut problems = vec![];
    let mut values = json!({});
    let mut sources = json!({});
    let mut names = BTreeSet::new();
    for (id, d) in ast["decls"].as_object_mut().into_iter().flatten() {
        if d["kind"] != "param" {
            continue;
        }
        let name = id.rsplit('.').next().unwrap();
        names.insert(name.to_owned());
        if let Err((part, text)) = declared(d) {
            problems.push(about(format!("{id}.{part}"), text));
            continue;
        }
        let ty = s(&d["type"]);
        let set = given.get(name);
        let value = set.unwrap_or(&d["default"][2]).clone();
        let checked = fits(ty, &value).and_then(|_| within(&value, d, "the value in yodel.toml"));
        if let Err(text) = checked {
            problems.push(about(id.clone(), text));
            continue;
        }
        let bounds = match arr(&d["bounds"]) {
            [low, high] => json!([low[2], high[2]]),
            _ => V::Null,
        };
        values[id] = json!({"type":ty,"value":value,"bounds":bounds});
        sources[id] = json!({"default":d["default"][2],"source":if set.is_some() {"override"} else {"default"},"rules":[]});
        *d = json!({"kind":"const","param":true,"body":[ty,"lit",value]});
    }
    for name in obj(given).keys().filter(|n| !names.contains(*n)) {
        problems.push(about(module.into(), format!("PARAM_UNKNOWN {name}")));
    }
    if !problems.is_empty() {
        return Err(problems);
    }
    Ok((!names.is_empty()).then_some((values, sources)))
}
/// Refuse a program whose parameters aren't what a compiler would have written.
pub fn check(values: &V) -> Result<(), String> {
    ensure(!obj(values).is_empty(), "PROGRAM_PARAMETERS")?;
    for (id, p) in obj(values) {
        let ty = s(&p["type"]);
        let bounds = &p["bounds"];
        let shaped = obj(p).len() == 3
            && SCALARS.split_whitespace().any(|k| k == ty)
            && fits(ty, &p["value"]).is_ok()
            && match bounds.as_array().map(Vec::as_slice) {
                None => bounds.is_null() && p.get("bounds").is_some(),
                Some([low, high]) => {
                    ordered(ty)
                        && fits(ty, low).is_ok()
                        && fits(ty, high).is_ok()
                        && !below(&p["value"], low, ty)
                        && !below(high, &p["value"], ty)
                }
                _ => false,
            };
        ensure(shaped, &format!("PROGRAM_PARAMETERS {id}"))?
    }
    Ok(())
}
