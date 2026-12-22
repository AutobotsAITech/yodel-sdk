//! Warnings about a policy that compiles but probably says something its
//! author didn't mean. Nothing here changes the program.
use crate::*;

fn warn(rule: &str, code: &str, detail: String) -> V {
    json!({"rule":rule,"code":code,"result":"WARNING","owner":"compiler","point":"build","detail":detail})
}
/// Give the proposal one name, whatever a goal or an action calls it.
fn rename(e: &mut V, from: &str) {
    if e[1] == "lit" {
        return;
    }
    if e[1] == "path" {
        let rest = s(&e[2]).strip_prefix(from).map(str::to_owned);
        if let Some(rest) = rest.filter(|r| r.is_empty() || r.starts_with('.')) {
            e[2] = json!(format!("candidate{rest}"));
        }
        return;
    }
    for x in e.as_array_mut().into_iter().flatten() {
        if x.is_array() {
            rename(x, from)
        }
    }
}
/// The fields a rule compares, or `None` if it calls something.
fn fields(e: &V) -> Option<BTreeSet<String>> {
    let mut found = BTreeSet::new();
    let mut simple = true;
    compiler::visit(e, &mut |x| match s(&x[1]) {
        "path" => {
            found.insert(s(&x[2]).to_owned());
        }
        "call" | "any" | "all" | "count" | "sum" | "field" => simple = false,
        _ => (),
    });
    simple.then_some(found)
}
/// Every name an expression, clause or type mentions, up to its first dot.
fn mentions(v: &V, module: &str, out: &mut BTreeSet<String>) {
    match v {
        V::String(text) => {
            let text = text.strip_prefix(&format!("{module}.")).unwrap_or(text);
            out.insert(text.split('.').next().unwrap().to_owned());
        }
        V::Array(a) => a.iter().for_each(|x| mentions(x, module, out)),
        V::Object(o) => o.values().for_each(|x| mentions(x, module, out)),
        _ => (),
    }
}
fn unused(written: &V, module: &str) -> Vec<V> {
    let mut checks = vec![];
    for (id, d) in obj(written) {
        let kind = s(&d["kind"]);
        if !matches!(
            kind,
            "policy" | "fact" | "claim" | "evidence" | "function" | "const" | "contract"
        ) {
            continue;
        }
        let name = id.rsplit('.').next().unwrap();
        let mut used = BTreeSet::new();
        for (other, d) in obj(written) {
            if other != id {
                mentions(d, module, &mut used)
            }
        }
        if !used.contains(name) {
            checks.push(warn(id, "UNUSED", format!("No rule uses this {kind}.")))
        }
    }
    checks
}
/// Once one rule says why it refuses, a customer is reading, so every rule that can
/// refuse needs words. It needs a name too, or an edit elsewhere renumbers it.
pub fn unexplained(messages: &V, decls: &V) -> Vec<V> {
    let mut checks = vec![];
    if obj(messages).is_empty() {
        return checks;
    }
    for d in obj(decls).values() {
        if !matches!(s(&d["kind"]), "goal" | "policy" | "action") {
            continue;
        }
        for owner in std::iter::once(d).chain(arr(&d["allow"])) {
            for key in ["require", "invariant"] {
                for (i, r) in arr(&owner[key]).iter().enumerate() {
                    let id = s(&r[0]);
                    if messages.get(id).is_none() {
                        let detail = "Other rules say why they refuse. Add because \"...\" here.";
                        checks.push(warn(id, "UNEXPLAINED", detail.into()))
                    }
                    if id.ends_with(&format!(".{key}.{}", i + 1)) {
                        let detail = "Adding a rule above this one changes its ID. Give it a name.";
                        checks.push(warn(id, "UNNAMED", detail.into()))
                    }
                }
            }
        }
    }
    checks
}
pub fn review(written: &V, decls: &V, ex: &V, module: &str) -> Result<Vec<V>, String> {
    let mut checks = unused(written, module);
    let goal = obj(decls).values().find(|d| d["kind"] == "goal");
    for allow in goal.into_iter().flat_map(|g| arr(&g["allow"])) {
        let id = s(&allow["action"]);
        let action = &decls[id];
        let input = s(&action["input"][0]);
        let mut rules = vec![];
        for (owner, name) in [(allow, s(&allow["alias"])), (action, input)] {
            for r in arr(&owner["require"]) {
                let mut e = r[1].clone();
                rename(&mut e, name);
                if let Some(f) = fields(&e) {
                    rules.push((s(&r[0]), e, f))
                }
            }
        }
        // Compare only rules about the same fields, which keeps this small.
        let mut seen = BTreeSet::new();
        for (_, _, about) in &rules {
            if !seen.insert(about.clone()) {
                continue;
            }
            let related: Vec<_> = rules.iter().filter(|r| r.2.is_subset(about)).collect();
            let tests: Vec<_> = related.iter().map(|r| &r.1).collect();
            if decision::satisfiable(&tests, ex)? == Some(false) {
                let names: Vec<_> = related.iter().map(|r| r.0).collect();
                checks.push(warn(
                    names[names.len() - 1],
                    "NEVER_ALLOWED",
                    format!("No proposal can satisfy {} together.", names.join(", ")),
                ));
                break;
            }
        }
        for (i, a) in arr(&action["approval"]).iter().enumerate() {
            let mut when = a["when"].clone();
            rename(&mut when, input);
            let Some(about) = fields(&when) else { continue };
            let mut tests: Vec<_> = rules
                .iter()
                .filter(|r| r.2.is_subset(&about))
                .map(|r| &r.1)
                .collect();
            if decision::satisfiable(&tests, ex)? != Some(true) {
                continue;
            }
            tests.push(&when);
            if decision::satisfiable(&tests, ex)? == Some(false) {
                checks.push(warn(
                    &engine::approval_id(id, i, a),
                    "APPROVAL_NEVER_ASKED",
                    "The requirements already refuse everything that needs this approval.".into(),
                ))
            }
        }
        let mut fresh = false;
        for r in arr(&action["require"]).iter().chain(arr(&allow["require"])) {
            compiler::visit(&r[1], &mut |e| fresh |= e[2] == "builtin.fresh")
        }
        if !fresh && arr(&action["effect"]).iter().any(|e| e == "write") {
            checks.push(warn(
                id,
                "NOT_FRESH",
                "This write never checks the age of what it relies on. Require fresh(...).".into(),
            ))
        }
    }
    Ok(checks)
}
