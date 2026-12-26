//! Standard workflows.
//!
//! `use LookAskAct version 1 { ... }` stands for a whole graph and everything its
//! steps need in the exports. Both are filled in here, before anything is checked,
//! so a standard workflow gets the same checks as a graph written by hand.
use crate::syntax::Problem;
use crate::*;

/// A published version never changes, because a run in progress may be using it.
/// Add another version instead.
const TEMPLATES: [(&str, &str, &str); 2] = [
    (
        "LookAskAct",
        "1",
        include_str!("workflows/LookAskAct.1.json"),
    ),
    (
        "SearchReviewSubmit",
        "1",
        include_str!("workflows/SearchReviewSubmit.1.json"),
    ),
];
/// The type of a run's state, and of the input of each step no agent runs.
const STATE: &str = "State";

/// Every workflow there is, as `LookAskAct version 1`.
pub fn known() -> String {
    TEMPLATES
        .map(|(name, version, _)| format!("{name} version {version}"))
        .join(" or ")
}
/// What is wrong, after the clause it is in.
type Fault = (String, String);
fn fault(clause: &str, text: String) -> Fault {
    (clause.to_owned(), text)
}
fn last(id: &str) -> &str {
    id.rsplit('.').next().unwrap()
}
/// `LookResult` for the step `look`.
fn output(step: &str) -> String {
    format!("{}{}Result", step[..1].to_ascii_uppercase(), &step[1..])
}

/// Write out the workflow a strategy uses. Returns the exports with its graph and
/// types added, or `None` if every strategy names a graph of its own. The digest and
/// the lock still cover only what the package exports.
pub fn install(decls: &mut V, ex: &V) -> Result<Option<V>, Problem> {
    let found: Vec<(String, V)> = obj(decls)
        .iter()
        .filter(|(_, d)| d["use"].is_object())
        .map(|(id, d)| (id.clone(), d["use"].clone()))
        .collect();
    let Some((id, written)) = found.first() else {
        return Ok(None);
    };
    if let Some((second, _)) = found.get(1) {
        return Err(Problem {
            text: "WORKFLOW_MULTIPLE".into(),
            rule: second.clone(),
            ..Default::default()
        });
    }
    imply(decls, written, ex);
    let full = expand(last(id), written, ex, decls).map_err(|(clause, text)| Problem {
        text,
        rule: format!("{id}.{clause}"),
        ..Default::default()
    })?;
    let strategy = decls[id.as_str()].as_object_mut().unwrap();
    strategy.remove("use");
    strategy.insert("graph".into(), json!(last(id)));
    Ok(Some(full))
}

fn template(written: &V) -> Option<&'static str> {
    let (_, _, source) = TEMPLATES
        .into_iter()
        .find(|t| written["name"] == t.0 && written["version"] == t.1)?;
    Some(source)
}
/// Allow the reads a workflow makes by itself, so that no goal has to list them. They
/// go last, because a rule without a name is known by the place of its block.
fn imply(decls: &mut V, written: &V, ex: &V) {
    let found = template(written).and_then(|t| serde_json::from_str::<V>(t).ok());
    let found = found.unwrap_or(V::Null);
    let tools: BTreeSet<&str> = obj(&found["graph"]["nodes"])
        .values()
        .flat_map(|n| arr(&n["tools"]))
        .map(s)
        .filter(|t| ex["readActions"][*t].is_object())
        .collect();
    for goal in decls
        .as_object_mut()
        .into_iter()
        .flat_map(|d| d.values_mut())
    {
        if goal["kind"] != "goal" {
            continue;
        }
        for tool in &tools {
            let known = arr(&goal["allow"])
                .iter()
                .any(|a| last(s(&a["action"])) == *tool);
            if !known && let Some(list) = goal["allow"].as_array_mut() {
                list.push(json!({"action":tool,"alias":null,"require":[],"prefer":[],"budget":{}}))
            }
        }
    }
}

/// Put each list in place of the marker that stands for it, such as `@facts`.
fn fill(v: &mut V, lists: &BTreeMap<&str, Vec<V>>) {
    match v {
        V::Array(items) => {
            let mut filled = vec![];
            for x in items.drain(..) {
                match x.as_str().and_then(|name| lists.get(name)) {
                    Some(list) => filled.extend(list.iter().cloned()),
                    None => filled.push(x),
                }
            }
            *items = filled;
        }
        V::Object(fields) => fields.values_mut().for_each(|x| fill(x, lists)),
        _ => (),
    }
}
/// Add a generated definition. It may not replace one of the package's own.
fn add(full: &mut V, group: &str, name: &str, value: V) -> Result<(), Fault> {
    if full[group].get(name).is_some() {
        return Err(fault("use", format!("WORKFLOW_NAME {name}")));
    }
    full[group][name] = value;
    Ok(())
}

/// Fill in the limits that are for the policy to say, such as how long a run may
/// take. This waits until the policy's own constants have been replaced.
pub fn budget(g: &mut V, decls: &V) -> Result<(), String> {
    for (limit, n) in g["bounds"].as_object_mut().into_iter().flatten() {
        if n.is_null() {
            let most =
                graph::declared(decls, limit).ok_or_else(|| format!("WORKFLOW_BUDGET {limit}"))?;
            *n = json!(most.to_string());
        }
    }
    Ok(())
}

/// The names of the declarations of a kind that pass a test.
fn every(decls: &V, kind: &str, test: impl Fn(&str) -> bool) -> Vec<String> {
    let found = obj(decls).iter().filter(|(_, d)| d["kind"] == kind);
    let names = found.map(|(id, _)| last(id)).filter(|n| test(n));
    names.map(str::to_owned).collect()
}
fn expand(graph: &str, written: &V, ex: &V, decls: &V) -> Result<V, Fault> {
    let (name, version) = (s(&written["name"]), s(&written["version"]));
    let source = template(written)
        .ok_or_else(|| fault("use", format!("WORKFLOW_UNKNOWN {name} version {version}")))?;
    let template: V =
        serde_json::from_str(source).map_err(|e| fault("use", format!("WORKFLOW {e}")))?;
    let clauses = obj(&template["clauses"]);
    let given = obj(&written["clauses"]);
    if let Some(other) = given.keys().find(|k| !clauses.contains_key(*k)) {
        let known: Vec<_> = clauses.keys().map(String::as_str).collect();
        let text = format!("WORKFLOW_CLAUSE {other} {name} {}", known.join(", "));
        return Err(fault(other, text));
    }
    let allowed: BTreeSet<&str> = obj(decls)
        .values()
        .filter(|d| d["kind"] == "goal")
        .flat_map(|d| arr(&d["allow"]))
        .map(|a| last(s(&a["action"])))
        .collect();

    let mut state = json!({});
    for field in arr(&template["state"]) {
        state[s(field)] = json!("Optional<Text>");
    }
    let mut facts = json!({});
    let mut agents: BTreeMap<&str, &V> = BTreeMap::new();
    let mut lists: BTreeMap<&str, Vec<V>> = BTreeMap::new();
    for (clause, kind) in clauses {
        let kind = s(kind);
        // Without an agent, the host does this step. Without a list, a step takes every
        // fact, or every action declared here that the goal allows.
        let every = json!({"with":false,"names":match kind {
            "facts" => every(decls, "fact", |_| true),
            _ => every(decls, "action", |n| allowed.contains(n)),
        }});
        let part = match given.get(clause) {
            Some(part) => part,
            None if kind == "agent" => continue,
            None if arr(&every["names"]).is_empty() => {
                return Err(fault("use", format!("WORKFLOW_MISSING {clause} {name}")));
            }
            None => &every,
        };
        // The order they are written in means nothing, so it can't change the digest.
        let mut names: Vec<&str> = arr(&part["names"]).iter().map(s).collect();
        names.sort_unstable();
        if let Some(pair) = names.windows(2).find(|w| w[0] == w[1]) {
            return Err(fault(clause, format!("WORKFLOW_TWICE {}", pair[0])));
        }
        if (kind == "agent") != (part["with"] == true) || kind == "agent" && names.len() > 1 {
            return Err(fault(clause, format!("WORKFLOW_FORM {clause} {kind}")));
        }
        match kind {
            "agent" => {
                let staffed = &ex["harnesses"][names[0]];
                if staffed["agent"] != names[0] || !staffed["input"].is_string() {
                    return Err(fault(clause, format!("WORKFLOW_AGENT {}", names[0])));
                }
                agents.insert(clause.as_str(), staffed);
            }
            "facts" => {
                let mut fields = vec![];
                for fact in names {
                    let declared = obj(decls)
                        .iter()
                        .find(|(id, d)| d["kind"] == "fact" && last(id) == fact)
                        .ok_or_else(|| fault(clause, format!("NAME_UNKNOWN fact {fact}")))?;
                    // The fact `Fares` is kept in the field `fares`.
                    let field = format!("{}{}", fact[..1].to_ascii_lowercase(), &fact[1..]);
                    if state.get(&field).is_some() {
                        return Err(fault(clause, format!("WORKFLOW_FIELD {field} {fact}")));
                    }
                    state[&field] = json!(format!("Optional<List<{}>>", s(&declared.1["returns"])));
                    facts[&field] = json!(fact);
                    fields.push(json!(field));
                }
                lists.insert("@facts", fields);
            }
            _ => {
                if let Some(other) = names.iter().find(|n| !allowed.contains(*n)) {
                    return Err(fault(clause, format!("WORKFLOW_ACTION {other}")));
                }
                lists.insert("@actions", names.iter().map(|n| json!(n)).collect());
            }
        }
    }

    let mut g = template["graph"].clone();
    fill(&mut g, &lists);
    if !obj(&facts).is_empty() {
        g["facts"] = facts;
    }
    for (limit, n) in obj(&written["limits"]) {
        // A bound that isn't a number says how the workflow works.
        let settable = g["bounds"]
            .get(limit)
            .is_some_and(|b| b.is_null() || s(b).parse::<u32>().is_ok());
        if !settable {
            let text = format!("WORKFLOW_LIMIT {limit} {name}");
            return Err(fault(&format!("limit.{limit}"), text));
        }
        g["bounds"][limit] = n.clone();
    }

    let mut full = ex.clone();
    for group in ["enums", "records", "harnesses", "graphs"] {
        if !full[group].is_null() && !full[group].is_object() {
            return Err(fault("use", format!("WORKFLOW_EXPORTS {group}")));
        }
    }
    for (step, n) in g["nodes"].as_object_mut().unwrap() {
        let agent = agents.get(step.as_str()).copied().unwrap_or(&V::Null);
        let input = agent["input"].as_str().unwrap_or(STATE);
        let result = output(step);
        n["harness"] = json!(step);
        n["agent"] = agent["agent"].clone();
        n["input"] = json!(input);
        n["output"] = json!(result);
        if n["tools"].is_null() {
            n["tools"] = json!([]);
        }
        if let Some(tool) = arr(&n["tools"]).iter().find(|t| !allowed.contains(s(t))) {
            return Err(fault("use", format!("WORKFLOW_TOOL {} {name}", s(tool))));
        }
        // A step may write whatever one of its results provides.
        let writes: BTreeSet<&str> = obj(&n["results"])
            .values()
            .flat_map(|r| arr(&r["provides"]))
            .map(s)
            .collect();
        let mut patch = json!({});
        for field in &writes {
            patch[*field] = state[*field].clone();
        }
        let tags: Vec<_> = obj(&n["edges"]).keys().collect();
        let mut harness = if agent.is_null() {
            json!({})
        } else {
            agent.clone()
        };
        for (key, value) in [
            ("agent", n["agent"].clone()),
            ("tools", n["tools"].clone()),
            ("input", json!(input)),
            ("result", json!(result)),
            ("writes", json!(writes)),
            ("state", json!(STATE)),
            ("checks", json!(["Check"])),
            ("clear", json!("controller")),
        ] {
            harness[key] = value;
        }
        add(&mut full, "enums", &format!("{result}Tag"), json!(tags))?;
        add(&mut full, "records", &format!("{result}Patch"), patch)?;
        let record = json!({"tag":format!("{result}Tag"),"patch":format!("{result}Patch")});
        add(&mut full, "records", &result, record)?;
        add(&mut full, "harnesses", step, harness)?;
    }
    add(&mut full, "records", STATE, state)?;
    full["graphs"][graph] = g;
    Ok(full)
}
