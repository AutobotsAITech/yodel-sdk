//! Warnings about a policy that compiles but probably says something its
//! author didn't mean. Nothing here changes the program.
use crate::*;

fn warn(rule: &str, code: &str, detail: String) -> V {
    json!({"rule":rule,"code":code,"result":"WARNING","owner":"compiler","point":"build","detail":detail})
}
/// Give a value another name, such as one for the proposal that a goal and an action
/// may call by different ones.
pub fn rename(e: &mut V, from: &str, to: &str) {
    if e[1] == "lit" {
        return;
    }
    if e[1] == "path" {
        let rest = s(&e[2]).strip_prefix(from).map(str::to_owned);
        if let Some(rest) = rest.filter(|r| r.is_empty() || r.starts_with('.')) {
            e[2] = json!(format!("{to}{rest}"));
        }
        return;
    }
    for x in e.as_array_mut().into_iter().flatten() {
        if x.is_array() {
            rename(x, from, to)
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
pub fn mentions(v: &V, module: &str, out: &mut BTreeSet<String>) {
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
            "fact" | "claim" | "evidence" | "function" | "const" | "contract"
        ) {
            continue;
        }
        let kind = if d["param"] == true { "param" } else { kind };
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
        if !matches!(s(&d["kind"]), "goal" | "action") {
            continue;
        }
        for owner in std::iter::once(d).chain(arr(&d["allow"])) {
            for (i, r) in arr(&owner["require"]).iter().enumerate() {
                let id = s(&r[0]);
                if messages.get(id).is_none() {
                    let detail = "Other rules say why they refuse. Add because \"...\" here.";
                    checks.push(warn(id, "UNEXPLAINED", detail.into()))
                }
                if id.ends_with(&format!(".require.{}", i + 1)) {
                    let detail = "Adding a rule above this one changes its ID. Give it a name.";
                    checks.push(warn(id, "UNNAMED", detail.into()))
                }
            }
        }
    }
    checks
}
/// `and` goes before `or`, but not every reader knows that.
pub fn mixed(rules: &V) -> Vec<V> {
    let detail = "This mixes `and` with `or`. Put parentheses around the part that goes first.";
    arr(rules)
        .iter()
        .map(|r| warn(s(r), "MIXED_LOGIC", detail.into()))
        .collect()
}
pub fn review(written: &V, decls: &V, ex: &V, module: &str) -> Result<Vec<V>, String> {
    let mut checks = unused(written, module);
    let goal = obj(decls).values().find(|d| d["kind"] == "goal");
    let goal = goal.unwrap_or(&V::Null);
    for allow in arr(&goal["allow"]) {
        let id = s(&allow["action"]);
        let action = &decls[id];
        let input = s(&action["input"][0]);
        let mut rules = vec![];
        for (owner, name) in [(allow, s(&allow["alias"])), (action, input)] {
            for r in arr(&owner["require"]) {
                let mut e = r[1].clone();
                rename(&mut e, name, "candidate");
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
            rename(&mut when, input, "candidate");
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
        for owner in [goal, allow, action] {
            for r in arr(&owner["require"]) {
                compiler::visit(&r[1], &mut |e| {
                    let ages = decls[s(&e[2])].get("fresh").is_some();
                    fresh |= e[2] == "builtin.fresh" || e[1] == "call" && ages
                })
            }
        }
        if !fresh && arr(&action["effect"]).iter().any(|e| e == "write") {
            checks.push(warn(
                id,
                "NOT_FRESH",
                "This write never checks the age of what it relies on. Give a fact an age, as in `fresh 15m`.".into(),
            ))
        }
    }
    Ok(checks)
}
/// What some rules read from one value.
#[derive(Default)]
struct Reads {
    fields: BTreeSet<String>,
    /// A rule uses the value as a whole, so it may read any field.
    whole: bool,
}
impl Reads {
    /// Given the declarations, leave out fields that are only used to look up a fact.
    fn add(&mut self, e: &V, name: &str, lookups: Option<&V>) {
        if e.get(1).is_some_and(V::is_string) {
            if e[1] == "lit" || lookups.is_some_and(|decls| calls(e, decls, "fact")) {
                return;
            }
            if e[1] == "path" {
                return self.path(s(&e[2]), name);
            }
            // Equal to a row that was looked up. `quoted` says what that settles.
            if lookups.is_some_and(|decls| copies(e, name, decls).is_some()) {
                return;
            }
        }
        for x in arr(e) {
            self.add(x, name, lookups)
        }
    }
    fn path(&mut self, path: &str, name: &str) {
        let mut parts = path.split('.');
        if parts.next() == Some(name) {
            match parts.next() {
                Some(field) => {
                    self.fields.insert(field.to_owned());
                }
                None => self.whole = true,
            }
        }
    }
}
fn calls(e: &V, decls: &V, kind: &str) -> bool {
    e[1] == "call" && decls[s(&e[2])]["kind"] == kind
}
/// The conditions and limits in one block, apart from what it confirms.
pub fn tests(d: &V) -> Vec<&V> {
    let mut found = vec![];
    for key in ["require", "prefer"] {
        found.extend(arr(&d[key]).iter().map(|r| &r[1]))
    }
    for a in arr(&d["approval"]) {
        found.push(&a["when"]);
        found.extend(arr(&a["mention"]).iter().map(|m| &m[1]))
    }
    found.extend(obj(&d["budget"]).values());
    found
}
/// The fact that a whole proposal is compared with, as in `p == Current(p.intent)`.
fn copies<'a>(e: &V, name: &str, decls: &'a V) -> Option<&'a V> {
    let whole = |x: &V| x[1] == "path" && x[2] == name;
    if e[1] != "==" {
        return None;
    }
    let pairs = [(&e[2], &e[3]), (&e[3], &e[2])].into_iter();
    pairs
        .filter(|(a, b)| whole(a) && calls(b, decls, "fact"))
        .map(|(_, b)| &decls[s(&b[2])])
        .next()
}
/// If a rule always holds the proposal to a row that was looked up, the fields that row
/// is found by. Those can still be made up.
fn quoted<'a>(e: &V, name: &str, ty: &str, decls: &'a V) -> Option<BTreeSet<&'a str>> {
    let sides = || [&e[2], &e[3]].map(|x| quoted(x, name, ty, decls));
    let found = match s(&e[1]) {
        "or" => {
            let [a, b] = sides();
            return Some(a?.union(&b?).copied().collect());
        }
        "and" => {
            return sides()
                .into_iter()
                .flatten()
                .reduce(|a, b| a.intersection(&b).copied().collect());
        }
        "call" if e[2] == "builtin.fresh" => &decls[s(&e[3][0][2])],
        _ => copies(e, name, decls)?,
    };
    (found["returns"] == ty).then(|| found_by(found).into_iter().collect())
}
/// The fields of a fact's record that say which row it is.
fn found_by(fact: &V) -> Vec<&str> {
    let keys = arr(&fact["keys"]).iter();
    keys.filter_map(|k| s(k).split('.').next()).collect()
}
fn confirms(d: &V) -> Vec<&V> {
    arr(&d["confirm"]).iter().map(|r| &r[1]).collect()
}
/// The meters that some budget limits for an action, in the goal or in a plan.
fn meters<'a>(id: &str, allow: &'a V, goal: &'a V, decls: &'a V) -> BTreeSet<&'a str> {
    let plans = obj(decls).values().filter(|d| d["kind"] == "plan");
    let steps = plans.flat_map(|p| arr(&p["steps"]).iter().map(move |step| (p, step)));
    let mut owners = vec![goal, allow];
    let mut found = BTreeSet::new();
    for (plan, step) in steps {
        if step[1] == id {
            owners.push(plan)
        }
        // `undo within` limits what taking this step back may cost.
        if step[2] == id && !plan["undo"].is_null() {
            found.insert("liability");
        }
    }
    let limits = owners.into_iter().flat_map(|o| obj(&o["budget"]).keys());
    found.extend(limits.map(String::as_str));
    found
}
struct Questions<'a> {
    ex: &'a V,
    fields: &'a V,
    /// Every field that needs a reason, whether or not it has one.
    needed: BTreeSet<(String, String)>,
    checks: Vec<V>,
}
impl Questions<'_> {
    /// Ask what each field of a record is for, unless a rule or a reason says.
    fn fields(&mut self, rule: &str, record: &str, read: &Reads, exempt: &[&str]) {
        if read.whole {
            return;
        }
        let mut left = vec![];
        for name in obj(&self.ex["records"][record]).keys() {
            if read.fields.contains(name) || exempt.contains(&name.as_str()) {
                continue;
            }
            self.needed.insert((record.to_owned(), name.clone()));
            if self.fields[record][name].get("unchecked").is_none() {
                left.push(name.as_str())
            }
        }
        if left.is_empty() {
            return;
        }
        let them = if left.len() == 1 { "it" } else { "each" };
        let left = left.join(", ");
        let detail = format!(
            "No rule reads {left} of {record}. Use {them} in a rule, or say why not with `unchecked \"...\"` in `record {record}`."
        );
        self.checks.push(warn(rule, "UNREAD", detail))
    }
}
/// Attach explanations to a sealed policy after semantic checking. The only
/// accepted values are reasons. No new permissions, rules or effects.
pub fn answers(
    review: &V,
    ex: &V,
    decls: &V,
    fields: &mut V,
    unasked: &mut V,
) -> Result<(), String> {
    ensure(
        obj(review).len() == 3
            && review["unchecked"].is_object()
            && review["unasked"].is_object()
            && review["sourceDigest"].is_string()
            && obj(&ex["outcomes"])
                .values()
                .any(|o| o["sourceDigest"] == review["sourceDigest"]),
        "REVIEW_SOURCE",
    )?;
    for (id, why) in obj(&review["unasked"]) {
        let a = &decls[id];
        ensure(
            a["kind"] == "action"
                && arr(&a["effect"]).iter().any(|x| x == "write")
                && arr(&a["approval"]).is_empty()
                && unasked.get(id).is_none()
                && !s(why).trim().is_empty(),
            "REVIEW_ACTION",
        )?;
        unasked[id] = why.clone();
    }
    for (record, entries) in obj(&review["unchecked"]) {
        let schema = &ex["records"][record];
        ensure(
            schema.is_object() && !obj(entries).is_empty(),
            "REVIEW_RECORD",
        )?;
        for (field, why) in obj(entries) {
            ensure(
                schema.get(field).is_some()
                    && fields[record][field].get("unchecked").is_none()
                    && !s(why).trim().is_empty(),
                "REVIEW_FIELD",
            )?;
            fields[record][field]["type"] = schema[field].clone();
            fields[record][field]["unchecked"] = why.clone();
        }
    }
    Ok(())
}

/// Questions the author has to answer: what each field of a record is for, and
/// whether a person agrees to a write. A rule answers either, and so does a reason.
///
/// A field that no rule reads is often the trace of a forgotten one. This can't tell
/// whether the rules that do read it are right.
pub fn unanswered(decls: &V, ex: &V, fields: &V, unasked: &V, module: &str) -> Vec<V> {
    let mut asked = Questions {
        ex,
        fields,
        needed: BTreeSet::new(),
        checks: vec![],
    };
    let Some((goal_id, goal)) = obj(decls).iter().find(|(_, d)| d["kind"] == "goal") else {
        return vec![];
    };
    let prefix = format!("{}.", s(&ex["module"]));
    let short = |name: &str| name.strip_prefix(&prefix).unwrap_or(name).to_owned();

    // The request. Looking something up by one of its fields is a use of it.
    let mut read = Reads::default();
    let request = s(&goal["input"][0]);
    read.path(s(&goal["subject"]), request);
    for d in std::iter::once(goal).chain(arr(&goal["allow"])) {
        for e in tests(d).into_iter().chain(confirms(d)) {
            read.add(e, request, None)
        }
    }
    for d in obj(decls).values() {
        if d["kind"] == "plan" {
            for e in tests(d).into_iter().chain([&d["undo"]]) {
                read.add(e, s(&d["input"][0]), None)
            }
        }
    }
    asked.fields(goal_id, s(&goal["input"][1]), &read, &[]);

    // What each write proposes, and the receipt that proves it.
    let mut proposals = BTreeSet::new();
    for allow in arr(&goal["allow"]) {
        let id = s(&allow["action"]);
        let action = &decls[id];
        if action["kind"] != "action" || !arr(&action["effect"]).iter().any(|e| e == "write") {
            continue;
        }
        let proposal = s(&action["input"][1]);
        proposals.insert(proposal);
        // Finding a row with a field doesn't check the field against anything.
        let mut read = Reads::default();
        if let Some(alias) = allow["alias"].as_str() {
            for e in tests(allow) {
                read.add(e, alias, Some(decls))
            }
        }
        for e in tests(action) {
            read.add(e, s(&action["input"][0]), Some(decls))
        }
        let binding = obj(decls)
            .values()
            .find(|d| d["kind"] == "binding" && d["action"] == id)
            .unwrap_or(&V::Null);
        let manifest = short(s(&decls[s(&binding["connector"])]["manifest"]));
        let manifest = &ex["connectors"][manifest];
        for (total, parts) in obj(&manifest["sums"]) {
            read.fields.insert(total.clone());
            read.fields
                .extend(arr(parts).iter().map(|p| s(p).to_owned()))
        }
        for meter in meters(id, allow, goal, decls) {
            if let Some(field) = manifest["amounts"][meter].as_str() {
                read.fields.insert(field.to_owned());
            }
        }
        // A proposal that has to equal a row that was looked up can't make up its
        // fields, apart from the key that says which row.
        let owners = [(action, &action["input"][0]), (allow, &allow["alias"])];
        let rules = owners
            .into_iter()
            .flat_map(|(d, name)| arr(&d["require"]).iter().map(move |r| (&r[1], s(name))));
        let keys = rules
            .filter_map(|(e, name)| quoted(e, name, proposal, decls))
            .reduce(|a, b| a.intersection(&b).copied().collect());
        let mut receipt = Reads::default();
        let mut compared = Reads::default();
        for rule in confirms(action) {
            compiler::visit(rule, &mut |e| {
                if !calls(e, decls, "evidence") {
                    return;
                }
                let proof = &decls[s(&e[2])];
                for e in tests(proof) {
                    receipt.add(e, s(&proof["observes"][0]), None);
                    compared.add(e, s(&proof["input"][0]), None)
                }
            })
        }
        // A receipt comes after the write, too late to refuse what was made up.
        if let Some(keys) = keys {
            if compared.whole {
                let all = obj(&ex["records"][proposal]).keys().cloned();
                compared.fields.extend(all)
            }
            let quoted = compared.fields.into_iter();
            read.fields
                .extend(quoted.filter(|f| !keys.contains(&f.as_str())))
        }
        // The evaluator checks these two itself.
        asked.fields(id, proposal, &read, &["id", "operation"]);
        asked.fields(id, s(&action["observes"][1]), &receipt, &["operation"]);

        if arr(&action["approval"]).is_empty() && unasked.get(id).is_none() {
            let detail = "Nobody is asked before this write. Add an approval, or say why none is needed with `approval none because \"...\"`.";
            asked.checks.push(warn(id, "UNASKED", detail.into()))
        }
    }

    // What was looked up.
    let mut rows: BTreeMap<&str, Reads> = BTreeMap::new();
    let mut passed = BTreeSet::new();
    let blocks = obj(decls)
        .values()
        .flat_map(|d| std::iter::once(d).chain(arr(&d["allow"])));
    for rule in blocks.flat_map(|d| tests(d).into_iter().chain(confirms(d))) {
        compiler::visit(rule, &mut |e| {
            if e[1] == "field" && calls(&e[2], decls, "fact") {
                let row = rows.entry(s(&e[2][2])).or_default();
                row.fields.insert(s(&e[3]).to_owned());
            } else if e[2] != "builtin.fresh" {
                // The whole row, as an argument, an item, a value or an operand.
                let parts: Vec<&V> = match s(&e[1]) {
                    "call" => arr(&e[3]).iter().collect(),
                    "list" => arr(&e[2]).iter().collect(),
                    "match" => {
                        let values = arr(&e[3]).iter().map(|arm| &arm[1]);
                        values.chain([&e[4]]).collect()
                    }
                    _ => arr(e).iter().collect(),
                };
                for x in parts {
                    if calls(x, decls, "fact") {
                        rows.entry(s(&x[2])).or_default().whole = true
                    }
                }
            }
            // A host function may read any field of a source it depends on.
            let function = &ex["functions"][short(s(&e[2]))];
            if e[1] == "call" && function.is_object() {
                let sources = &compiler::PRIMITIVES[s(&function["implementationDigest"])];
                for x in arr(sources) {
                    let issuer = short(s(x).trim_end_matches(".*"));
                    passed.insert(format!("{prefix}{issuer}"));
                }
            }
        })
    }
    for (id, d) in obj(decls).iter().filter(|(_, d)| d["kind"] == "fact") {
        let record = s(&d["returns"]);
        if proposals.contains(record) || passed.contains(s(&d["from"])) {
            continue;
        }
        let row = rows.remove(id.as_str()).unwrap_or_default();
        asked.fields(id, record, &row, &found_by(d));
    }

    let mut checks = asked.checks;
    for (record, described) in obj(fields) {
        for (name, f) in obj(described) {
            let needed = asked.needed.contains(&(record.clone(), name.clone()));
            if f.get("unchecked").is_some() && !needed {
                let detail = format!("{name} of {record} doesn't need `unchecked`. Remove it.");
                checks.push(warn(&format!("{module}.{record}"), "STALE_ANSWER", detail))
            }
        }
    }
    checks
}
