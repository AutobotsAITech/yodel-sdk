//! Bounded exploration of a workflow graph.
//!
//! The explorer walks `Model::step`, the transition a host runs, and keeps the
//! shortest way into every state. A property is judged on the states it finds, so
//! each failure comes with a path that can be replayed.
//!
//! `PROVEN` covers every path of the graph, given that each result means what the
//! graph declares. What the host or a provider has to do is reported separately.
use crate::graph::{Means, Model, Refusal, Role, State};
use crate::*;
use std::collections::VecDeque;

pub const STATES: usize = 8192;

/// A graph state with the history some properties need.
#[derive(Clone, Default, PartialEq, Eq, PartialOrd, Ord)]
struct Trace<'a> {
    st: State<'a>,
    /// A person approved this plan.
    granted: bool,
    /// The run asked or waited after its last lookup.
    aged: bool,
    restarts: u32,
}
struct Visit<'a> {
    at: Trace<'a>,
    from: Option<(usize, &'a str)>,
}
/// A transition the graph allows and must not.
pub struct Fault {
    pub text: String,
    pub path: Vec<String>,
}
pub struct Map<'a, 'm> {
    model: &'m Model<'a>,
    visits: Vec<Visit<'a>>,
    next: Vec<Vec<usize>>,
    faults: Vec<(usize, &'a str, String)>,
    /// States with a result that was left out because of the limit.
    cut: BTreeSet<usize>,
}

/// The state after one result. A host refuses a restart beyond the limit too.
fn advance<'a>(m: &Model<'a>, t: &Trace<'a>, tag: &str) -> Result<Trace<'a>, Refusal> {
    let edge = m.nodes.get(t.st.node).and_then(|n| n.edges.get(tag));
    if edge.is_some_and(|e| e.means == Some(Means::Restart)) && t.restarts >= m.restarts() {
        return Err(Refusal::Impossible("REPLAN_LIMIT".into()));
    }
    let st = m.step(&t.st, tag)?;
    // The step succeeded, so the node and its edge exist.
    let node = &m.nodes[t.st.node];
    let means = node.edges[tag].means;
    let restart = means == Some(Means::Restart);
    let pauses = matches!(node.role, Role::Approval | Role::Clarification | Role::Wait);
    // A new review replaces the plan the approval was for.
    let replaced = matches!(means, Some(Means::Cleared | Means::Due)) || !st.reviewed;
    Ok(Trace {
        st,
        granted: !replaced && (t.granted || means == Some(Means::Granted)),
        aged: !restart && (pauses || t.aged && !node.looks),
        restarts: t.restarts + u32::from(restart),
    })
}

impl<'a, 'm> Map<'a, 'm> {
    pub fn new(model: &'m Model<'a>, limit: usize) -> Self {
        let start = Trace {
            st: model.start(),
            ..Default::default()
        };
        Map::from(model, start, limit)
    }
    /// Everything that can follow one state.
    fn from(model: &'m Model<'a>, start: Trace<'a>, limit: usize) -> Self {
        let mut map = Map {
            model,
            visits: vec![Visit {
                at: start.clone(),
                from: None,
            }],
            next: vec![vec![]],
            faults: vec![],
            cut: BTreeSet::new(),
        };
        let mut index = BTreeMap::from([(start, 0usize)]);
        let mut i = 0;
        while i < map.visits.len() {
            let at = map.visits[i].at.clone();
            let edges = model.nodes.get(at.st.node).map(|n| &n.edges);
            for tag in edges.into_iter().flat_map(|e| e.keys()) {
                match advance(model, &at, tag) {
                    Ok(next) => {
                        let j = if let Some(j) = index.get(&next) {
                            *j
                        } else if map.visits.len() >= limit {
                            map.cut.insert(i);
                            continue;
                        } else {
                            let j = map.visits.len();
                            index.insert(next.clone(), j);
                            map.visits.push(Visit {
                                at: next,
                                from: Some((i, tag)),
                            });
                            map.next.push(vec![]);
                            j
                        };
                        map.next[i].push(j);
                    }
                    Err(Refusal::Impossible(_)) => (),
                    Err(Refusal::Violation(text)) => map.faults.push((i, tag, text)),
                }
            }
            i += 1;
        }
        map
    }
    /// Some states were left out.
    pub fn partial(&self) -> bool {
        !self.cut.is_empty()
    }
    fn ended(&self, i: usize) -> bool {
        !self.model.nodes.contains_key(self.visits[i].at.st.node)
    }
    fn path(&self, mut i: usize) -> Vec<String> {
        let mut path = vec![];
        while let Some((j, tag)) = self.visits[i].from {
            path.push(format!("{}.{tag}", self.visits[j].at.st.node));
            i = j;
        }
        path.reverse();
        path
    }
    pub fn faults(&self) -> impl Iterator<Item = Fault> {
        self.faults.iter().map(|(i, tag, text)| {
            let mut path = self.path(*i);
            path.push(format!("{}.{tag}", self.visits[*i].at.st.node));
            Fault {
                text: text.clone(),
                path,
            }
        })
    }
    pub fn reaches(&self, node: &str) -> bool {
        self.visits.iter().any(|v| v.at.st.node == node)
    }
    /// The shortest path that comes back to a state, when nothing limits it.
    pub fn endless(&self) -> Option<Vec<String>> {
        if self.model.bound("steps").is_some() {
            return None;
        }
        // Drop states with nowhere left to go. What remains leads into a loop.
        let mut left: Vec<_> = self.next.iter().map(Vec::len).collect();
        let mut into = vec![vec![]; self.next.len()];
        for (i, next) in self.next.iter().enumerate() {
            next.iter().for_each(|j| into[*j].push(i))
        }
        let mut done: Vec<_> = (0..left.len()).filter(|i| left[*i] == 0).collect();
        while let Some(j) = done.pop() {
            for i in &into[j] {
                left[*i] -= 1;
                if left[*i] == 0 {
                    done.push(*i)
                }
            }
        }
        (0..left.len()).filter(|i| left[*i] > 0).find_map(|i| {
            let mut path = self.path(i);
            path.extend(self.back(i)?);
            Some(path)
        })
    }
    /// The shortest way from a state back to itself.
    fn back(&self, start: usize) -> Option<Vec<String>> {
        let mut queue = VecDeque::from([(start, vec![])]);
        let mut seen = BTreeSet::new();
        while let Some((i, path)) = queue.pop_front() {
            let at = &self.visits[i].at;
            for tag in self.model.nodes.get(at.st.node)?.edges.keys() {
                let Ok(next) = advance(self.model, at, tag) else {
                    continue;
                };
                let Some(j) = self.next[i].iter().find(|j| self.visits[**j].at == next) else {
                    continue;
                };
                let mut path = path.clone();
                path.push(format!("{}.{tag}", at.st.node));
                if *j == start {
                    return Some(path);
                }
                if !self.ended(*j) && seen.insert(*j) {
                    queue.push_back((*j, path))
                }
            }
        }
        None
    }
    /// A state from which the run can never end. What follows a cut is unknown, so
    /// this only finds states whose every continuation was visited.
    fn trapped(&self) -> Option<usize> {
        let mut into = vec![vec![]; self.next.len()];
        for (i, next) in self.next.iter().enumerate() {
            next.iter().for_each(|j| into[*j].push(i))
        }
        let mut free: BTreeSet<_> = (0..self.next.len()).filter(|i| self.ended(*i)).collect();
        // A refused transition is reported on its own.
        free.extend(self.faults.iter().map(|(i, ..)| *i));
        free.extend(&self.cut);
        let mut queue: Vec<_> = free.iter().copied().collect();
        while let Some(j) = queue.pop() {
            for i in &into[j] {
                if free.insert(*i) {
                    queue.push(*i)
                }
            }
        }
        (0..self.next.len()).find(|i| !free.contains(i))
    }
}

/// Which property a refused transition breaks.
fn property(text: &str) -> &'static str {
    match text.split(' ').next().unwrap() {
        "REVIEW_BYPASS" | "NOT_ASKED" => "approval",
        "REFRESH_BYPASS" | "STALE_WRITE" => "freshness",
        "VERIFY_BYPASS" => "evidence",
        "SECOND_ADMISSION" => "recovery",
        "REQUIRES" => "dataFlow",
        "RECOVERY_RESERVE" => "budget",
        "OPEN_REQUEST" => "cancellation",
        _ => "progress",
    }
}
fn example(graph: &str, code: &str, path: Vec<String>, assign: V) -> V {
    let body =
        json!({"graph":graph,"code":code,"property":property(code),"path":path,"assign":assign});
    let mut out = body.clone();
    out["id"] = json!(format!("CE-{}", &digest(&body)[..10]));
    out
}

/// Other routes for the last step that pass every check. If one of them does
/// what was missing, only those are listed.
fn repairs(g: &V, ex: &V, decls: &V, fault: &Fault) -> Vec<V> {
    let Some((node, tag)) = fault.path.last().and_then(|p| p.split_once('.')) else {
        return vec![];
    };
    let mut words = fault.text.split(' ');
    let wanted: &[&str] = match words.next().unwrap() {
        "REVIEW_BYPASS" => &["review", "approval"],
        "REFRESH_BYPASS" => &["refresh"],
        "VERIFY_BYPASS" | "SECOND_ADMISSION" => &["verification", "reconciliation"],
        _ => &[],
    };
    let mut found = vec![];
    let names = obj(&g["nodes"]).keys().map(String::as_str);
    for to in names.chain(["reconcile", "stop"]) {
        let mut changed = g.clone();
        changed["nodes"][node]["edges"][tag] = json!(to);
        let new = to != node && g["nodes"][node]["edges"][tag] != to;
        if new && graph::accept(&mut changed, ex, decls).is_ok() {
            let fits = wanted.contains(&s(&g["nodes"][to]["role"]));
            found.push((fits, json!({"edge":format!("{node}.{tag}"),"to":to})));
        }
    }
    let best = found.iter().any(|(fits, _)| *fits);
    found.retain(|(fits, _)| *fits || !best);
    found.truncate(3);
    found.into_iter().map(|(_, v)| v).collect()
}
/// A refused graph, as data that can be saved and replayed.
pub fn counterexample(name: &str, g: &V, ex: &V, decls: &V, fault: Fault) -> V {
    let tries = repairs(g, ex, decls, &fault);
    let mut out = example(name, &fault.text, fault.path, json!({}));
    if !tries.is_empty() {
        out["try"] = json!(tries);
    }
    out
}

/// Results needed after a send until its outcome is known, if the graph can tell.
pub fn recovery(m: &Model, effect: &str) -> u32 {
    let settles = |from: &str| {
        let mut queue = VecDeque::from([(from, 1u32)]);
        let mut seen = BTreeSet::new();
        while let Some((at, steps)) = queue.pop_front() {
            let Some(node) = m.nodes.get(at).filter(|_| seen.insert(at)) else {
                continue;
            };
            for e in node.edges.values() {
                if matches!(e.means, Some(Means::Proven | Means::Closed)) {
                    return steps + 1;
                }
                queue.push_back((e.to, steps + 1))
            }
        }
        1
    };
    let edges = m.nodes[effect].edges.values();
    edges
        .filter(|e| matches!(e.means, Some(Means::Sent | Means::Unknown)))
        .map(|e| settles(e.to))
        .max()
        .unwrap_or(1)
}

/// One write the graph can make.
struct Write<'a> {
    node: &'a str,
    id: &'a str,
    action: &'a V,
}
struct Report<'a, 'm> {
    name: &'a str,
    g: &'a V,
    ex: &'a V,
    decls: &'a V,
    map: Map<'a, 'm>,
    rows: Vec<V>,
}
const TOKEN: &str = "The gateway checks the caller's token";
const HOLD: &str = "The gateway holds the operation until it is settled";
fn short(id: &str) -> &str {
    id.rsplit('.').next().unwrap()
}
impl<'a> Report<'a, '_> {
    fn row(&mut self, property: &str, verdict: &str, claim: String, more: V) {
        // Every state was needed for a proof. An example stands on its own.
        let verdict = if verdict == "PROVEN" && self.map.partial() {
            "BOUNDED"
        } else {
            verdict
        };
        let mut row =
            json!({"graph":self.name,"property":property,"verdict":verdict,"claim":claim});
        if verdict == "BOUNDED" {
            row["bound"] = json!(format!("{} states", self.map.visits.len()));
        }
        for (k, v) in obj(&more) {
            row[k] = v.clone();
        }
        self.rows.push(row);
    }
    /// The shortest path to a write whose state satisfies the test.
    fn arrives(&self, w: &Write, test: impl Fn(&Trace) -> bool) -> Option<Vec<String>> {
        let visits = &self.map.visits;
        (0..visits.len())
            .find(|i| visits[*i].at.st.node == w.node && test(&visits[*i].at))
            .map(|i| self.map.path(i))
    }
    fn structure(&mut self) {
        let mut faults: Vec<_> = self.map.faults().collect();
        if let Some(path) = self.map.endless() {
            faults.push(Fault {
                text: "GRAPH_EXPANSION nothing limits this loop".into(),
                path,
            });
        }
        if let Some(i) = self.map.trapped() {
            faults.push(Fault {
                text: format!("NO_EXIT {}", self.map.visits[i].at.st.node),
                path: self.map.path(i),
            });
        }
        let required = obj(&self.g["nodes"])
            .values()
            .any(|n| !arr(&n["requires"]).is_empty());
        for (name, claim) in [
            (
                "approval",
                "Nothing is written before a review, or while an approval it asked for is open",
            ),
            (
                "evidence",
                "A run reports success only after its proof is accepted",
            ),
            ("dataFlow", "Every step finds the state it requires"),
            ("recovery", "A run sends at most one request"),
            ("progress", "Every state can go on, wait or end"),
        ] {
            let mut open = false;
            // One path per distinct problem is enough.
            let mut seen = BTreeSet::new();
            for f in faults.iter().filter(|f| property(&f.text) == name) {
                open = true;
                if seen.insert(f.text.split(" after ").next()) {
                    let fault = Fault {
                        text: f.text.clone(),
                        path: f.path.clone(),
                    };
                    let ce = counterexample(self.name, self.g, self.ex, self.decls, fault);
                    let more = json!({"detail":f.text,"example":ce});
                    self.row(name, "COUNTEREXAMPLE", claim.into(), more);
                }
            }
            if name == "dataFlow" && !required {
                let more = json!({"detail":"No step declares what it requires"});
                self.row(name, "NOT_CHECKED", claim.into(), more);
            } else if !open {
                self.row(name, "PROVEN", claim.into(), json!({}));
            }
        }
        for f in faults {
            if f.text.starts_with("REFRESH_BYPASS") {
                let claim = "Every write follows a refresh".into();
                let ce = counterexample(self.name, self.g, self.ex, self.decls, f);
                self.row("freshness", "COUNTEREXAMPLE", claim, json!({"example":ce}));
                break;
            }
        }
    }
    fn write(&mut self, w: &Write) -> Result<(), String> {
        let name = short(w.id);
        if self.arrives(w, |_| true).is_none() {
            if self.map.partial() {
                let claim = format!("No unsafe way to {name} was found");
                self.row("approval", "BOUNDED", claim, json!({}));
            }
            return Ok(());
        }
        let a = w.action;
        self.row(
            "authorization",
            "RUNTIME_CHECK",
            format!("Only an authenticated caller can start {name}"),
            json!({"guard":TOKEN,"rule":w.id}),
        );
        self.approvals(w)?;

        // Freshness. A pause can outlast any lookup made before it.
        let (_, goal) = engine::only(self.decls, "goal")?;
        let limits = ages(w.id, goal, self.ex, self.decls);
        let claim = format!("Nothing pauses between the last lookup and {name}");
        match self.arrives(w, |t| t.aged) {
            None => self.row("freshness", "PROVEN", claim, json!({})),
            Some(path) if limits.is_empty() => {
                let ce = example(
                    self.name,
                    &format!("STALE_WRITE {}", w.node),
                    path,
                    json!({}),
                );
                self.row(
                    "freshness",
                    "COUNTEREXAMPLE",
                    claim,
                    json!({"detail":"No rule is sure to refuse an old fact either","example":ce}),
                );
            }
            Some(path) => {
                let ce = example(
                    self.name,
                    &format!("STALE_WRITE {}", w.node),
                    path,
                    json!({}),
                );
                let more = json!({"guard":"The evaluator refuses facts older than the policy allows","rule":limits[0],"example":ce});
                self.row("freshness", "RUNTIME_CHECK", claim, more);
            }
        }

        if self.map.model.refreshes() {
            let claim = format!("No {name} goes out on facts that changed after its review");
            if self.map.model.facts.is_empty() {
                let more = json!({"detail":"The graph doesn't say which fields hold facts"});
                self.row("derivedState", "NOT_CHECKED", claim, more);
            } else {
                let more = json!({"guard":"The transition check refuses it once the host lists what changed"});
                self.row("derivedState", "RUNTIME_CHECK", claim, more);
            }
        }

        // The compiler requires a claim on every write.
        let claim = format!("Two runs can't both do the same {name}");
        let rule = &arr(&a["acquire"])[0][2];
        let more = json!({"guard":"The gateway gives a claim to one run at a time","rule":rule});
        self.row("exclusivity", "RUNTIME_CHECK", claim, more);
        let depends: Vec<_> = arr(&a["requires"]).iter().map(|c| short(s(c))).collect();
        self.row(
            "recovery",
            "EXTERNAL",
            format!("The provider can say what happened to a lost {name}"),
            json!({"depends":depends}),
        );
        let mut issuers = BTreeSet::new();
        for rule in arr(&a["confirm"]) {
            compiler::visit(&rule[1], &mut |e| {
                if e[1] == "call" && self.decls[s(&e[2])]["kind"] == "evidence" {
                    issuers.insert(short(s(&self.decls[s(&e[2])]["issuer"])).to_owned());
                }
            });
        }
        self.row(
            "evidence",
            "EXTERNAL",
            format!("Receipts for {name} are true"),
            json!({"depends":issuers}),
        );
        self.reserve(w);
        self.interrupted(w);
        Ok(())
    }
    /// Results don't say why they were chosen, so a graph alone can't tell that
    /// `cleared` was right. Find a proposal for which it would not be.
    fn approvals(&mut self, w: &Write) -> Result<(), String> {
        let name = short(w.id);
        let unasked = self.arrives(w, |t| !t.granted);
        let alias = s(&w.action["input"][0]);
        for (i, a) in arr(&w.action["approval"]).iter().enumerate() {
            let role = short(s(&a["role"]));
            let rule = &engine::approval_id(w.id, i, a);
            let when = &a["when"];
            let limits: Vec<_> = arr(&w.action["require"]).iter().map(|r| &r[1]).collect();
            let found = decision::witness(when, &limits, self.ex)?;
            let claim = if *when == json!(["Bool", "lit", true]) {
                format!("{name} always has {role}'s approval")
            } else {
                format!(
                    "{name} has {role}'s approval when {}",
                    decision::label(when)
                )
            };
            let Some(path) = &unasked else {
                self.row("approval", "PROVEN", claim, json!({"rule":rule}));
                continue;
            };
            let Some(cases) = found else {
                let detail = "The action's requirements refuse every such proposal";
                let more = json!({"rule":rule,"detail":detail});
                self.row("approval", "PROVEN", claim, more);
                continue;
            };
            let ce = example(
                self.name,
                &format!("NOT_ASKED {}", w.node),
                path.clone(),
                cases.assign,
            );
            let mut more =
                json!({"guard":"The evaluator answers NEEDS_APPROVAL","rule":rule,"example":ce});
            // Only claim what the evaluator itself confirms.
            if engine::holds(when, alias, &cases.proposal, self.ex) {
                more["replayed"] = json!(true)
            }
            self.row("approval", "RUNTIME_CHECK", claim, more);
        }
        Ok(())
    }
    /// Can a run use up its steps before it learns what happened to a request?
    fn reserve(&mut self, w: &Write) {
        let m = self.map.model;
        let need = recovery(m, w.node);
        let limited = m.bound("steps");
        let cap = m.steps(self.decls);
        let claim = format!("{need} steps are left to settle {}", short(w.id));
        match late(m, w.node, cap.saturating_sub(need), cap) {
            Err(()) => {
                let more = json!({"bound":"262144 paths"});
                self.row("budget", "BOUNDED", claim, more)
            }
            Ok(None) => {
                let detail = format!("The run has {cap} steps");
                self.row("budget", "PROVEN", claim, json!({"detail":detail}))
            }
            Ok(Some(path)) => {
                let detail = format!("This path has used {} of {cap} steps", path.len());
                let ce = example(
                    self.name,
                    &format!("RECOVERY_RESERVE {}", w.node),
                    path,
                    json!({}),
                );
                let mut more = json!({"detail":detail,"example":ce});
                let verdict = if limited.is_some() {
                    more["guard"] = json!("The host refuses to start this write");
                    "RUNTIME_CHECK"
                } else {
                    "COUNTEREXAMPLE"
                };
                self.row("budget", verdict, claim, more)
            }
        }
    }
    /// A run can be cancelled or blocked at any point after it sent something.
    fn interrupted(&mut self, w: &Write) {
        let claim = format!("Stopping after {} keeps its open request", short(w.id));
        let visits = &self.map.visits;
        // Show a run that hands the request over by itself, if there is one.
        let ended = (0..visits.len())
            .find(|i| {
                self.map.ended(*i) && visits[*i].at.st.outstanding && {
                    let path = self.map.path(*i);
                    path.iter().any(|p| p.starts_with(&format!("{}.", w.node)))
                }
            })
            .map(|i| self.map.path(i));
        let mut more = json!({"guard":HOLD});
        if let Some(path) = ended {
            more["example"] = example(
                self.name,
                &format!("OPEN_REQUEST {}", w.node),
                path,
                json!({}),
            );
        }
        self.row("cancellation", "RUNTIME_CHECK", claim, more);
    }
}

/// The rules that refuse a fact once it is too old. Mentioning an age is not enough:
/// the action must have no way to pass once everything that has one is out of date.
fn ages<'a>(id: &str, goal: &'a V, ex: &V, decls: &'a V) -> Vec<&'a V> {
    let allow = arr(&goal["allow"]).iter().find(|a| a["action"] == id);
    let owners = [Some(&decls[id]), allow, Some(goal)].into_iter().flatten();
    let rules: Vec<_> = owners.flat_map(|d| arr(&d["require"])).collect();
    let late: Vec<V> = rules.iter().map(|r| expired(&r[1], true, decls)).collect();
    let all: Vec<_> = late.iter().collect();
    let refuses = |rules: &[&V]| decision::satisfiable(rules, ex) == Ok(Some(false));
    let together = refuses(&all);
    let aged = rules.iter().zip(&late).filter(|(r, late)| r[1] != **late);
    aged.filter(|(_, late)| together || refuses(&[late]))
        .map(|(r, _)| &r[0])
        .collect()
}
/// A condition once every fact with an age limit is too old. Reading one then settles
/// nothing, so whatever depends on it counts against the condition as a whole.
fn expired(e: &V, wanted: bool, decls: &V) -> V {
    let mut aged = false;
    compiler::visit(e, &mut |x| {
        aged |=
            x[1] == "call" && (x[2] == "builtin.fresh" || decls[s(&x[2])].get("fresh").is_some())
    });
    match s(&e[1]) {
        _ if !aged => e.clone(),
        op @ ("and" | "or") => {
            let [a, b] = [&e[2], &e[3]].map(|x| expired(x, wanted, decls));
            json!(["Bool", op, a, b])
        }
        "not" => json!(["Bool", "not", expired(&e[2], !wanted, decls)]),
        "match" if e[0] == "Bool" && e[2] == expired(&e[2], wanted, decls) => {
            let arms = arr(&e[3]).iter();
            let arms: V = arms
                .map(|arm| json!([arm[0], expired(&arm[1], wanted, decls)]))
                .collect();
            let rest = match &e[4] {
                V::Null => V::Null,
                rest => expired(rest, wanted, decls),
            };
            json!(["Bool", "match", e[2], arms, rest])
        }
        _ => json!(["Bool", "lit", !wanted]),
    }
}

/// The shortest path that reaches a write after more than `limit` results. An
/// error means there were too many to try.
fn late(m: &Model, effect: &str, limit: u32, cap: u32) -> Result<Option<Vec<String>>, ()> {
    let start = Trace {
        st: m.start(),
        ..Default::default()
    };
    let mut layer = BTreeMap::from([(start, 0usize)]);
    let mut from: Vec<(usize, String)> = vec![(0, String::new())];
    for depth in 1..=cap {
        let mut next = BTreeMap::new();
        for (at, i) in &layer {
            let Some(node) = m.nodes.get(at.st.node).filter(|_| !at.st.admitted) else {
                continue;
            };
            for tag in node.edges.keys() {
                let Ok(t) = advance(m, at, tag) else {
                    continue;
                };
                if next.contains_key(&t) {
                    continue;
                }
                from.push((*i, format!("{}.{tag}", at.st.node)));
                let j = from.len() - 1;
                if t.st.node == effect && depth > limit {
                    let mut path = vec![];
                    let mut k = j;
                    while k > 0 {
                        path.push(from[k].1.clone());
                        k = from[k].0;
                    }
                    path.reverse();
                    return Ok(Some(path));
                }
                next.insert(t, j);
            }
        }
        layer = next;
        if from.len() > 1 << 18 {
            return Err(());
        }
    }
    Ok(None)
}

const ASSUMES: &str = "Results mean what the graph declares, and the host commits each one through the transition check.";

/// Judge every property of each graph a compiled program uses.
pub fn report(r: &V, ex: &V, bundle: &V) -> Res {
    let decls = &bundle["semantic"]["decls"];
    let graphs = obj(&bundle["semantic"]["graphs"]);
    ensure(
        !graphs.is_empty(),
        "GRAPH_ABSENT This policy has no strategy, so there is no graph to verify",
    )?;
    let ce = &r["counterexample"];
    if ce.is_object() {
        let name = s(&ce["graph"]);
        let Some(g) = graphs.get(name) else {
            let detail =
                format!("The policy no longer uses {name}. Verify again and save the result.");
            return Ok(outcome(ce, "obsolete", detail));
        };
        let model = Model::new(g)?;
        return replay(ce, &model, &writes(&model, g, decls), ex, decls);
    }
    let limit = r["states"].as_u64().unwrap_or(STATES as u64);
    let limit = limit.clamp(1, 1 << 16) as usize;
    let mut sizes = vec![];
    let mut rows = vec![];
    let mut complete = true;
    for (name, g) in graphs {
        let model = Model::new(g)?;
        let map = Map::new(&model, limit);
        complete &= !map.partial();
        sizes.push(json!({"graph":name,"states":map.visits.len(),"complete":!map.partial()}));
        rows.extend(judge(name, g, ex, decls, map)?);
    }
    let rank = |v: &V| {
        let order = [
            "COUNTEREXAMPLE",
            "BOUNDED",
            "RUNTIME_CHECK",
            "EXTERNAL",
            "NOT_CHECKED",
            "PROVEN",
        ];
        order.iter().position(|x| v["verdict"] == *x)
    };
    rows.sort_by_key(rank);
    Ok(
        json!({"program":bundle["semanticDigest"],"graphs":sizes,"complete":complete,"assumes":ASSUMES,"properties":rows}),
    )
}
fn judge(name: &str, g: &V, ex: &V, decls: &V, map: Map) -> Result<Vec<V>, String> {
    let writes = writes(map.model, g, decls);
    let mut report = Report {
        name,
        g,
        ex,
        decls,
        map,
        rows: vec![],
    };
    report.structure();
    for w in &writes {
        report.write(w)?;
    }
    for (id, plan) in obj(decls).iter().filter(|(_, d)| d["kind"] == "plan") {
        for (verdict, claim, more) in plan::claims(id, plan, decls) {
            report.row("compensation", verdict, claim, more);
        }
    }
    // These boundaries are enforced outside graph traversal. Never report
    // either as proven by reachability alone.
    report.row(
        "privacy",
        "RUNTIME_CHECK",
        "Only permitted fields reach models and providers".into(),
        json!({"guard":"Use model projections and enforce the bound connector’s permittedFields at handoff. Custom adapters must enforce the same boundary."}),
    );
    report.row(
        "composition",
        "RUNTIME_CHECK",
        "Delegation never adds authority".into(),
        json!({"guard":"Authenticate the actor and reload grants before dispatch. The evaluator checks each link, action, subject, tenant, expiry and revocation."}),
    );
    Ok(report.rows)
}
fn writes<'a>(m: &Model<'a>, g: &'a V, decls: &'a V) -> Vec<Write<'a>> {
    let mut found = vec![];
    for (node, n) in obj(&g["nodes"]) {
        if m.nodes[node.as_str()].role != Role::Effect {
            continue;
        }
        for tool in arr(&n["tools"]) {
            for (id, action) in obj(decls) {
                if short(id) == s(tool) && arr(&action["effect"]).iter().any(|x| x == "write") {
                    found.push(Write { node, id, action });
                }
            }
        }
    }
    found
}

fn outcome(ce: &V, status: &str, detail: String) -> V {
    json!({"id":ce["id"],"code":ce["code"],"status":status,"detail":detail})
}
/// Follow a saved path through the graph as it is now.
fn replay(ce: &V, m: &Model, writes: &[Write], ex: &V, decls: &V) -> Res {
    let code = s(&ce["code"]);
    let kind = code.split(' ').next().unwrap();
    let steps: Vec<_> = arr(&ce["path"]).iter().map(s).collect();
    // A run can be stuck from the start. Anything else takes a step.
    ensure(
        (!steps.is_empty() || kind == "NO_EXIT") && steps.len() <= 128,
        "COUNTEREXAMPLE",
    )?;
    let answer = |status: &str, detail: String| Ok(outcome(ce, status, detail));
    for step in &steps {
        let (node, tag) = step.split_once('.').ok_or("COUNTEREXAMPLE")?;
        if !m.nodes.get(node).is_some_and(|n| n.edges.contains_key(tag)) {
            let detail =
                format!("The graph no longer has {step}. Verify again and save the result.");
            return answer("obsolete", detail);
        }
    }
    let mut at = Trace {
        st: m.start(),
        ..Default::default()
    };
    let mut seen = vec![at.clone()];
    for (i, step) in steps.iter().enumerate() {
        let (node, tag) = step.split_once('.').ok_or("COUNTEREXAMPLE")?;
        if at.st.node != node {
            let detail = format!("The path now goes to {} instead of {node}", at.st.node);
            return answer("fixed", detail);
        }
        at = match advance(m, &at, tag) {
            Ok(next) => next,
            Err(r) => {
                let text = String::from(r);
                let same = text.split(' ').next() == Some(kind);
                return if i + 1 == steps.len() && same {
                    answer("open", text)
                } else {
                    answer("fixed", format!("{step} is refused with {text}"))
                };
            }
        };
        seen.push(at.clone());
    }
    let write = writes.iter().find(|w| w.node == at.st.node);
    let open = match kind {
        "NO_EXIT" => stuck(m, &at),
        "GRAPH_EXPANSION" => m.bound("steps").is_none() && seen[..seen.len() - 1].contains(&at),
        "STALE_WRITE" => {
            at.aged
                && write.is_some_and(|w| {
                    let goal = engine::only(decls, "goal").map_or(&V::Null, |g| g.1);
                    ages(w.id, goal, ex, decls).is_empty()
                })
        }
        "RECOVERY_RESERVE" => {
            m.bound("steps").is_none()
                && write.is_some_and(|w| steps.len() as u32 + recovery(m, w.node) > m.steps(decls))
        }
        _ => false,
    };
    if open {
        answer("open", format!("The path still ends in {}", at.st.node))
    } else {
        answer("fixed", "The path no longer breaks this property".into())
    }
}
/// Can no run end from here? If there is too much to visit to be sure, say so: a
/// saved path only counts as fixed once a way out is found.
fn stuck(m: &Model, at: &Trace) -> bool {
    let map = Map::from(m, at.clone(), 1 << 16);
    // A refused transition is reported on its own.
    map.faults.is_empty() && !(0..map.visits.len()).any(|i| map.ended(i))
}
