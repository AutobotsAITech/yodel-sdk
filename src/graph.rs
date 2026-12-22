//! Workflow graphs.
//!
//! A node's `role` and the meaning of its results decide what is checked. Node
//! names and result tags are free text. `Model::step` holds the only definition of
//! a legal transition. The compiler explores with it and the host calls it, through
//! `path`, before committing.
use crate::explore::{Fault, Map};
use crate::syntax::Problem;
use crate::*;
use std::collections::VecDeque;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Role {
    Compute,
    Review,
    Approval,
    Refresh,
    Effect,
    Verification,
    Reconciliation,
    Clarification,
    Wait,
}
impl Role {
    fn parse(name: &str) -> Option<Self> {
        Some(match name {
            "compute" => Role::Compute,
            "review" => Role::Review,
            "approval" => Role::Approval,
            "refresh" => Role::Refresh,
            "effect" => Role::Effect,
            "verification" => Role::Verification,
            "reconciliation" => Role::Reconciliation,
            "clarification" => Role::Clarification,
            "wait" => Role::Wait,
            _ => return None,
        })
    }
    /// What a result of this kind of node may mean.
    fn allows(self, m: Means) -> bool {
        use Means::*;
        match self {
            Role::Compute | Role::Refresh => matches!(m, Existing | Restart),
            Role::Review => matches!(m, Cleared | Due | Restart),
            Role::Approval => matches!(m, Granted | Restart),
            Role::Effect => matches!(m, Sent | Unknown | Closed),
            Role::Verification => matches!(m, Proven | Closed),
            Role::Reconciliation => m == Closed,
            Role::Clarification => m == Restart,
            Role::Wait => matches!(m, Wake | Probe | Restart),
        }
    }
    /// Work that is still allowed once a request may have been sent.
    fn settles(self) -> bool {
        matches!(self, Role::Wait | Role::Verification | Role::Reconciliation)
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Means {
    /// Reviewed, and no approval is needed.
    Cleared,
    /// Reviewed, and an approval is needed.
    Due,
    Granted,
    /// The request was sent.
    Sent,
    /// The request may have been sent.
    Unknown,
    /// No request is outstanding.
    Closed,
    Proven,
    /// An earlier request already had this effect.
    Existing,
    /// Discard the state and begin again at the entry.
    Restart,
    /// Resume the node that was waiting.
    Wake,
    /// Resume it with a newer observation.
    Probe,
}
impl Means {
    fn parse(name: &str) -> Option<Self> {
        Some(match name {
            "cleared" => Means::Cleared,
            "due" => Means::Due,
            "granted" => Means::Granted,
            "sent" => Means::Sent,
            "unknown" => Means::Unknown,
            "closed" => Means::Closed,
            "proven" => Means::Proven,
            "existing" => Means::Existing,
            "restart" => Means::Restart,
            "wake" => Means::Wake,
            "probe" => Means::Probe,
            _ => return None,
        })
    }
}

pub struct Edge<'a> {
    pub to: &'a str,
    pub means: Option<Means>,
    pub provides: BTreeSet<&'a str>,
    invalidates: BTreeSet<&'a str>,
}
pub struct Node<'a> {
    pub role: Role,
    pub requires: BTreeSet<&'a str>,
    /// It reads something, so later steps see current facts.
    pub looks: bool,
    pub edges: BTreeMap<&'a str, Edge<'a>>,
}

/// What earlier transitions established. Counters are kept elsewhere, so a
/// graph has finitely many states.
#[derive(Clone, Default, PartialEq, Eq, PartialOrd, Ord)]
pub struct State<'a> {
    pub node: &'a str,
    /// The node a wait resumes.
    origin: &'a str,
    have: BTreeSet<&'a str>,
    pub reviewed: bool,
    /// An approval is needed and hasn't been granted.
    due: bool,
    /// The last node looked the facts up again.
    fresh: bool,
    /// A write was entered, so there can't be another.
    pub admitted: bool,
    /// A request may have been sent, and nothing has proven or closed it.
    pub outstanding: bool,
    pub existing: bool,
}
impl State<'_> {
    /// Reviewed, with no approval outstanding and no earlier effect.
    fn ready(&self) -> bool {
        self.reviewed && !self.due && !self.existing
    }
}

pub enum Refusal {
    /// This event can't happen here, so exploration skips it. A host refuses it.
    Impossible(String),
    /// The graph allows something it must not.
    Violation(String),
}
use Refusal::{Impossible, Violation};
impl From<String> for Fault {
    fn from(text: String) -> Self {
        Fault { text, path: vec![] }
    }
}
impl From<&str> for Fault {
    fn from(text: &str) -> Self {
        text.to_owned().into()
    }
}
impl From<Refusal> for String {
    fn from(r: Refusal) -> String {
        match r {
            Impossible(text) | Violation(text) => text,
        }
    }
}
fn guard(test: bool, text: impl FnOnce() -> String) -> Result<(), Refusal> {
    if test { Ok(()) } else { Err(Violation(text())) }
}

pub struct Model<'a> {
    entry: &'a str,
    pub nodes: BTreeMap<&'a str, Node<'a>>,
    bounds: &'a V,
    waits: bool,
    refreshes: bool,
    /// The fields a review relies on.
    reviewed: BTreeSet<&'a str>,
    /// Those, and everything they were worked out from.
    basis: BTreeSet<&'a str>,
    /// The fields that hold what was looked up, and the fact each one holds.
    pub facts: BTreeMap<&'a str, &'a str>,
}
pub fn names(v: &V) -> Result<BTreeSet<&str>, String> {
    if v.is_null() {
        return Ok(BTreeSet::new());
    }
    let list = v.as_array().ok_or("NODE_FIELDS")?;
    let set: BTreeSet<_> = list.iter().map(s).collect();
    ensure(
        set.len() == list.len() && !set.contains(""),
        "NODE_FIELDS duplicate or empty name",
    )?;
    Ok(set)
}
/// What a field is worked out from. A fact is looked up, so it has no inputs here.
fn sources<'a>(
    nodes: &BTreeMap<&'a str, Node<'a>>,
    facts: &BTreeMap<&'a str, &'a str>,
    field: &str,
) -> BTreeSet<&'a str> {
    if facts.contains_key(field) {
        return BTreeSet::new();
    }
    nodes
        .values()
        .filter(|n| n.edges.values().any(|e| e.provides.contains(field)))
        .flat_map(|n| n.requires.iter().copied())
        .collect()
}
fn only_keys(v: &V, known: &[&str]) -> bool {
    v.is_object() && obj(v).keys().all(|k| known.contains(&k.as_str()))
}
impl<'a> Model<'a> {
    pub fn new(g: &'a V) -> Result<Self, String> {
        let mut nodes = BTreeMap::new();
        for (name, n) in obj(&g["nodes"]) {
            ensure(
                n.get("role").is_some(),
                &format!("ROLE_MISSING {name} has no role"),
            )?;
            let role = Role::parse(s(&n["role"]))
                .ok_or_else(|| format!("ROLE {name} can't be {}", n["role"]))?;
            let results = obj(&n["results"]);
            let mut edges = BTreeMap::new();
            for (tag, to) in obj(&n["edges"]) {
                let r = results.get(tag).unwrap_or(&V::Null);
                ensure(
                    r.is_null() || only_keys(r, &["means", "provides", "invalidates"]),
                    &format!("RESULT {name}.{tag}"),
                )?;
                let means = match r.get("means") {
                    None => None,
                    Some(m) => Some(Means::parse(s(m)).filter(|m| role.allows(*m)).ok_or_else(
                        || {
                            format!(
                                "MEANS {name}.{tag} can't be {m} in a {} node",
                                s(&n["role"])
                            )
                        },
                    )?),
                };
                edges.insert(
                    tag.as_str(),
                    Edge {
                        to: s(to),
                        means,
                        provides: names(&r["provides"])?,
                        invalidates: names(&r["invalidates"])?,
                    },
                );
            }
            for tag in results.keys() {
                ensure(
                    edges.contains_key(tag.as_str()),
                    &format!("RESULT {name}.{tag} has no edge"),
                )?
            }
            let requires = names(&n["requires"])?;
            nodes.insert(
                name.as_str(),
                Node {
                    role,
                    requires,
                    looks: role != Role::Effect && !arr(&n["tools"]).is_empty(),
                    edges,
                },
            );
        }
        let entry = s(&g["entry"]);
        // No transition leads to the first node, so nothing would guard a write there.
        ensure(
            nodes.get(entry).is_none_or(|n| n.role != Role::Effect),
            &format!("REVIEW_BYPASS {entry} is the entry"),
        )?;
        let has = |r| nodes.values().any(|n: &Node| n.role == r);
        let reviewed: BTreeSet<_> = nodes
            .values()
            .filter(|n| n.role == Role::Review)
            .flat_map(|n| n.requires.iter().copied())
            .collect();
        let facts: BTreeMap<_, _> = obj(&g["facts"])
            .iter()
            .map(|(k, v)| (k.as_str(), s(v)))
            .collect();
        let mut basis = reviewed.clone();
        let mut open: Vec<_> = basis.iter().copied().collect();
        while let Some(field) = open.pop() {
            open.extend(
                sources(&nodes, &facts, field)
                    .into_iter()
                    .filter(|f| basis.insert(f)),
            )
        }
        Ok(Model {
            entry,
            bounds: &g["bounds"],
            waits: has(Role::Wait),
            refreshes: has(Role::Refresh),
            reviewed,
            basis,
            facts,
            nodes,
        })
    }
    pub fn bound(&self, key: &str) -> Option<u32> {
        let b = &self.bounds[key];
        b.as_u64()
            .and_then(|n| n.try_into().ok())
            .or_else(|| s(b).parse().ok())
    }
    pub fn restarts(&self) -> u32 {
        self.bound("replans")
            .or(self.bound("reviewToSearch"))
            .unwrap_or(0)
    }
    pub fn start(&self) -> State<'a> {
        State {
            node: self.entry,
            ..Default::default()
        }
    }
    /// The fields that can't change under a review. A graph that names its facts
    /// also guards what the review's own inputs were worked out from.
    fn guarded(&self) -> &BTreeSet<&'a str> {
        if self.facts.is_empty() {
            &self.reviewed
        } else {
            &self.basis
        }
    }
    pub fn refreshes(&self) -> bool {
        self.refreshes
    }
    fn role(&self, name: &str) -> Option<Role> {
        self.nodes.get(name).map(|n| n.role)
    }

    /// The state after one result, or why it is refused.
    pub fn step(&self, st: &State<'a>, tag: &str) -> Result<State<'a>, Refusal> {
        self.commit(st, tag, &BTreeSet::new())
    }
    /// The same, given which facts a refresh found to be different.
    pub fn commit(
        &self,
        st: &State<'a>,
        tag: &str,
        changed: &BTreeSet<&str>,
    ) -> Result<State<'a>, Refusal> {
        let edge = self
            .nodes
            .get(st.node)
            .and_then(|n| n.edges.get(tag).map(|e| (n.role, e)));
        let Some((role, edge)) = edge else {
            return Err(Violation("EDGE".into()));
        };
        let (at, to) = (st.node, edge.to);
        let live = st.admitted || st.existing;
        let origin = || Impossible(format!("WAIT_ORIGIN {at}.{tag}"));
        if role == Role::Wait {
            match edge.means {
                Some(Means::Wake | Means::Probe) if to != st.origin => return Err(origin()),
                Some(Means::Restart) if st.admitted || to != self.entry => return Err(origin()),
                None if self.nodes.contains_key(to) => return Err(origin()),
                _ => (),
            }
        }
        let mut next = State {
            node: to,
            origin: "",
            fresh: role == Role::Refresh,
            ..st.clone()
        };
        if edge.means == Some(Means::Restart) {
            guard(to == self.entry, || format!("UNBOUNDED_RETURN {at}.{tag}"))?;
            guard(!st.admitted, || format!("SECOND_ADMISSION {at}.{tag}"))?;
            next = self.start();
        } else {
            guard(to != self.entry || role == Role::Wait, || {
                format!("UNBOUNDED_RETURN {at}.{tag}")
            })?;
        }
        // New values for what was reviewed need a new review. A refresh looks the
        // same facts up again, so it counts only if it found something else.
        let news = if role == Role::Refresh {
            !changed.is_disjoint(&self.basis)
        } else {
            !edge.provides.is_disjoint(self.guarded())
        };
        if news {
            (next.reviewed, next.due) = (false, false);
        }
        let bypass = || format!("VERIFY_BYPASS {at}.{tag}");
        let resolves = self.role(to).map_or(to == "reconcile", |r| {
            matches!(r, Role::Verification | Role::Reconciliation)
        });
        match edge.means {
            Some(Means::Cleared) => (next.reviewed, next.due) = (true, false),
            Some(Means::Due) => (next.reviewed, next.due) = (true, true),
            Some(Means::Granted) => {
                guard(st.reviewed && st.due, || {
                    format!("REVIEW_BYPASS {at}.{tag}")
                })?;
                next.due = false
            }
            Some(Means::Existing) => {
                guard(resolves, bypass)?;
                next.existing = true
            }
            Some(Means::Sent | Means::Unknown) => {
                guard(resolves, bypass)?;
                next.outstanding = true
            }
            Some(Means::Proven) => {
                guard(live, bypass)?;
                next.outstanding = false
            }
            Some(Means::Closed) => next.outstanding = false,
            _ => (),
        }
        // No node can discard what was reviewed and keep the review.
        if !edge.invalidates.is_disjoint(self.guarded()) {
            (next.reviewed, next.due) = (false, false);
        }
        next.have.retain(|f| !edge.invalidates.contains(f));
        next.have.extend(&edge.provides);
        let Some(target) = self.nodes.get(to) else {
            if to == "report" {
                let concluded =
                    edge.means == Some(Means::Proven) || edge.means == Some(Means::Closed) && live;
                guard(concluded, bypass)?;
            }
            if to == "stop" && next.outstanding {
                // A wait is shared with steps before the write. After it, the
                // run has to wake and settle the request first.
                return Err(if role == Role::Wait {
                    Impossible(bypass())
                } else {
                    Violation(bypass())
                });
            }
            return Ok(next);
        };
        guard(!st.admitted || target.role.settles(), || {
            format!("SECOND_ADMISSION {to} after {at}.{tag}")
        })?;
        if target.role == Role::Effect {
            guard(next.ready(), || format!("REVIEW_BYPASS {to}"))?;
            guard(next.fresh || !self.refreshes, || {
                format!("REFRESH_BYPASS {to} after {at}.{tag}")
            })?;
            next.admitted = true;
        }
        if target.role == Role::Wait {
            next.origin = at;
        }
        if let Some(field) = target.requires.iter().find(|f| !next.have.contains(*f)) {
            return Err(Violation(format!("REQUIRES {to} {field} after {at}.{tag}")));
        }
        Ok(next)
    }

    /// Checks that don't depend on how a node was reached.
    fn check(&self, name: &str, writes: bool, n: &V, state: &V) -> Result<(), String> {
        let node = &self.nodes[name];
        let has = |m| node.edges.values().any(|e| e.means == Some(m));
        ensure(
            writes == (node.role == Role::Effect),
            &format!(
                "ROLE {name} {}",
                if writes {
                    "writes, so its role is effect"
                } else {
                    "is an effect without a tool that writes"
                }
            ),
        )?;
        // A model can propose. It can't grant, send or prove.
        ensure(
            n["agent"].is_null()
                || matches!(
                    node.role,
                    Role::Compute | Role::Review | Role::Reconciliation | Role::Clarification
                ),
            &format!("ROLE {name} can't be run by an agent"),
        )?;
        let (complete, missing) = match node.role {
            Role::Review => (has(Means::Cleared) || has(Means::Due), "cleared or due"),
            Role::Approval => (has(Means::Granted), "granted"),
            Role::Effect => (
                has(Means::Sent)
                    && has(Means::Unknown)
                    && node.edges.values().all(|e| e.means.is_some()),
                "sent, unknown or closed on every result",
            ),
            Role::Verification => (has(Means::Proven), "proven"),
            Role::Refresh => (!arr(&n["tools"]).is_empty(), "a tool that reads"),
            Role::Wait => (arr(&n["tools"]).is_empty(), "no tools"),
            _ => (true, ""),
        };
        ensure(complete, &format!("ROLE {name} needs {missing}"))?;
        let optional = |f: &str| state.get(f).is_some_and(|t| s(t).starts_with("Optional<"));
        for f in &node.requires {
            ensure(
                optional(f) && name != self.entry,
                &format!("REQUIRES {name} {f} must be optional state set by an earlier node"),
            )?
        }
        for (tag, e) in &node.edges {
            if let Some(f) = e.invalidates.iter().find(|f| !optional(f)) {
                return Err(format!("INVALIDATES {name}.{tag} {f} isn't optional state"));
            }
            ensure(
                self.nodes.contains_key(e.to)
                    || matches!(e.to, "stop" | "report" | "reconcile")
                    || e.to == "wait" && !self.waits,
                &format!("EDGE {name}.{tag} to {}", e.to),
            )?;
            ensure(
                e.means != Some(Means::Restart) || self.restarts() > 0,
                &format!("UNBOUNDED_RETURN {name}.{tag}"),
            )?;
            // Every wait has a way back, and no wake leads anywhere else.
            let waits = |n: &str| {
                self.nodes.get(n).is_some_and(|n| {
                    n.edges
                        .values()
                        .any(|e| self.role(e.to) == Some(Role::Wait))
                })
            };
            let sound = match e.means {
                _ if self.role(e.to) == Some(Role::Wait) => self.nodes[e.to]
                    .edges
                    .values()
                    .any(|w| matches!(w.means, Some(Means::Wake | Means::Probe)) && w.to == name),
                Some(Means::Wake | Means::Probe) => waits(e.to),
                Some(Means::Restart) => node.role != Role::Wait || e.to == self.entry,
                _ => node.role != Role::Wait || !self.nodes.contains_key(e.to),
            };
            ensure(sound, &format!("WAIT_ORIGIN {name}.{tag}"))?;
        }
        Ok(())
    }

    /// Every result has to be traceable to the facts behind it, or a change to one
    /// would go unnoticed.
    fn traceable(&self, g: &V, decls: &V) -> Result<(), String> {
        for (field, fact) in &self.facts {
            let found = |id: &str| id.rsplit('.').next() == Some(*fact);
            ensure(
                obj(decls)
                    .iter()
                    .any(|(id, d)| d["kind"] == "fact" && found(id)),
                &format!("NAME_UNKNOWN fact {fact}"),
            )?;
            ensure(
                self.nodes
                    .values()
                    .any(|n| n.edges.values().any(|e| e.provides.contains(field))),
                &format!("UNTRACKED nothing provides {field}"),
            )?;
        }
        if self.facts.is_empty() {
            return Ok(());
        }
        for (name, n) in &self.nodes {
            for field in n.edges.values().flat_map(|e| &e.provides) {
                let looked = !arr(&g["nodes"][*name]["tools"]).is_empty();
                let settles = n.role.settles() || n.role == Role::Effect;
                if self.facts.contains_key(field) {
                    ensure(
                        looked && !settles,
                        &format!("UNTRACKED {name} provides fact {field} without looking it up"),
                    )?
                } else {
                    ensure(
                        !looked || settles,
                        &format!(
                            "UNTRACKED {name} looks something up for {field}, which isn't a fact"
                        ),
                    )?
                }
            }
        }
        // A refresh that names no facts has nothing to compare before a write.
        for (name, n) in self.nodes.iter().filter(|(_, n)| n.role == Role::Refresh) {
            for (tag, e) in &n.edges {
                ensure(
                    self.role(e.to) != Some(Role::Effect)
                        || e.provides.iter().any(|f| self.facts.contains_key(f)),
                    &format!("UNTRACKED {name}.{tag} leads to a write without providing a fact"),
                )?
            }
        }
        // Follow each field back. Meeting it again would leave nothing to start from.
        for n in self.nodes.values() {
            for field in n.edges.values().flat_map(|e| &e.provides) {
                let mut seen = BTreeSet::new();
                let mut open = vec![*field];
                while let Some(at) = open.pop() {
                    for from in sources(&self.nodes, &self.facts, at) {
                        ensure(from != *field, &format!("DERIVATION_CYCLE {field}"))?;
                        if seen.insert(from) {
                            open.push(from)
                        }
                    }
                }
            }
        }
        Ok(())
    }

    /// Refuse the first unsafe transition, a loop without a limit and any node
    /// nothing reaches.
    fn explore(&self) -> Result<(), Fault> {
        let map = Map::new(self, explore::STATES);
        if let Some(fault) = map.faults().next() {
            return Err(fault);
        }
        if let Some(path) = map.endless() {
            let text = "GRAPH_EXPANSION nothing limits this loop".into();
            return Err(Fault { text, path });
        }
        ensure(!map.partial(), "GRAPH_EXPANSION too many states")?;
        for name in self.nodes.keys() {
            ensure(map.reaches(name), &format!("UNREACHABLE {name}"))?
        }
        Ok(())
    }

    /// How many steps a run has. `prepare` has lowered the graph's own limit to
    /// the policy's, so a host that checks the compiled graph enforces both.
    pub fn steps(&self, decls: &V) -> u32 {
        self.bound("steps").unwrap_or(cap(decls, "steps").min(128))
    }

    /// Some write can be proven within the policy's budgets.
    fn affords(&self, g: &V, ex: &V, decls: &V) -> Result<(), String> {
        let costs = obj(&g["nodes"])
            .iter()
            .map(|(name, n)| {
                let asks = matches!(self.role(name), Some(Role::Approval | Role::Clarification));
                let h = &ex["harnesses"][s(&n["harness"])];
                let cost = Cost {
                    prompts: s(&h["prompts"]).parse().unwrap_or(u32::from(asks)),
                    reads: arr(&n["tools"])
                        .iter()
                        .any(|x| ex["readActions"][s(x)].is_object()),
                };
                (name.as_str(), cost)
            })
            .collect();
        let steps = self.steps(decls);
        let (prompts, reads) = (cap(decls, "interruptions"), cap(decls, "reads"));
        let writes = cap(decls, "writes") > 0;
        if !writes || !self.reaches(&costs, prompts, reads, steps) {
            if writes && self.reaches(&costs, prompts, reads, 128) {
                return Err(format!(
                    "INFEASIBLE {steps} steps are too few to send a write and settle it"
                ));
            }
            let least = (0..=64)
                .find(|p| self.reaches(&costs, *p, u32::MAX, 128))
                .unwrap_or(u32::MAX);
            return Err(format!("INFEASIBLE minimum prompts {least} cap {prompts}"));
        }
        Ok(())
    }

    /// Can a write be proven within these limits? It has to start with enough steps
    /// left to settle an unknown outcome, even if this route wouldn't need them.
    fn reaches(&self, costs: &BTreeMap<&str, Cost>, prompts: u32, reads: u32, steps: u32) -> bool {
        let reserve: BTreeMap<_, _> = self
            .nodes
            .iter()
            .filter(|(_, n)| n.role == Role::Effect)
            .map(|(name, _)| (*name, explore::recovery(self, name)))
            .collect();
        let mut queue = VecDeque::from([(self.start(), 0u32, 0u32, 0u32)]);
        let mut seen = BTreeSet::new();
        while let Some((st, p, r, depth)) = queue.pop_front() {
            if depth >= steps || !seen.insert((st.clone(), p, r)) {
                continue;
            }
            let node = &self.nodes[st.node];
            let cost = &costs[st.node];
            let asks = matches!(node.role, Role::Approval | Role::Clarification);
            for (tag, e) in &node.edges {
                let Ok(next) = self.step(&st, tag) else {
                    continue;
                };
                // An explicit wait is where the person is asked.
                let asked = !(self.waits && asks) || self.role(e.to) == Some(Role::Wait);
                let p = p.saturating_add(if asked { cost.prompts } else { 0 });
                let r = r + u32::from(cost.reads && reads < u32::MAX);
                if p > prompts || r > reads || e.means == Some(Means::Restart) {
                    continue;
                }
                if reserve.get(e.to).is_some_and(|n| depth + 1 + n > steps) {
                    continue;
                }
                if e.means == Some(Means::Proven) && st.admitted && e.to == "report" {
                    return true;
                }
                if self.nodes.contains_key(e.to) {
                    queue.push_back((next, p, r, depth + 1))
                }
            }
        }
        false
    }
}
struct Cost {
    prompts: u32,
    reads: bool,
}

/// The lowest limit a policy or goal sets on this meter.
pub fn declared(decls: &V, key: &str) -> Option<u32> {
    obj(decls)
        .values()
        .filter_map(|d| s(&d["budget"][key][2]).parse().ok())
        .min()
}
fn cap(decls: &V, key: &str) -> u32 {
    declared(decls, key).unwrap_or(64)
}

/// Compile a graph. A refusal that depends on a path says which one.
pub fn validate(name: &str, g: &mut V, ex: &V, decls: &V) -> Result<(), Problem> {
    accept(g, ex, decls).map_err(|fault| Problem {
        text: fault.text.clone(),
        counterexample: if fault.path.is_empty() {
            V::Null
        } else {
            explore::counterexample(name, g, ex, decls, fault)
        },
        ..Default::default()
    })
}
pub fn accept(g: &mut V, ex: &V, decls: &V) -> Result<(), Fault> {
    prepare(g, ex, decls)?;
    let model = Model::new(g)?;
    model.explore()?;
    model.affords(g, ex, decls)?;
    Ok(())
}
/// The checks that don't depend on a path. This also lowers the graph's step limit
/// to the policy's, because `path` sees only the graph.
pub fn prepare(g: &mut V, ex: &V, decls: &V) -> Result<(), String> {
    ensure(
        only_keys(g, &["entry", "nodes", "bounds", "facts"])
            && ["entry", "nodes", "bounds"]
                .iter()
                .all(|k| g.get(k).is_some())
            && g.get("facts")
                .is_none_or(|f| !obj(f).is_empty() && obj(f).values().all(V::is_string)),
        "GRAPH_FIELDS",
    )?;
    let fields = ["harness", "agent", "tools", "input", "output", "edges"];
    let known = [&fields[..], &["role", "requires", "results"]].concat();
    for (name, node) in g["nodes"].as_object_mut().ok_or("NODES")? {
        ensure(
            only_keys(node, &known) && fields.iter().all(|f| node.get(f).is_some()),
            &format!("NODE_FIELDS {name}"),
        )?;
        let tools = node["tools"].as_array_mut().ok_or("TOOLS")?;
        tools.sort_by_cached_key(|x| x.to_string());
        ensure(!tools.windows(2).any(|w| w[0] == w[1]), "DUPLICATE")?;
    }
    let nodes = obj(&g["nodes"]);
    ensure(
        !nodes.is_empty()
            && nodes.len() <= 128
            && nodes.contains_key(s(&g["entry"]))
            && !nodes.keys().any(|k| k.contains('.')),
        "GRAPH_ENTRY",
    )?;
    for name in ["stop", "report", "reconcile"] {
        ensure(!nodes.contains_key(name), &format!("NODE_RESERVED {name}"))?
    }
    let allowed: BTreeSet<_> = obj(decls)
        .values()
        .flat_map(|v| arr(&v["allow"]))
        .map(|a| s(&a["action"]).rsplit('.').next().unwrap())
        .collect();
    let model = Model::new(g)?;
    for (name, n) in nodes {
        let h = &ex["harnesses"][s(&n["harness"])];
        let output = &ex["records"][s(&n["output"])];
        let state = &ex["records"][s(&n["input"])];
        ensure(
            h.is_object()
                && h["agent"] == n["agent"]
                && n["tools"] == h["tools"]
                && n["output"] == h["result"]
                && n["input"] == h["input"]
                && state.is_object()
                && arr(&n["tools"]).iter().all(|x| allowed.contains(s(x))),
            &format!("HANDOFF {name}"),
        )?;
        let tags = arr(&ex["enums"][s(&output["tag"])]);
        let edges = obj(&n["edges"]);
        ensure(
            !tags.is_empty()
                && tags.len() == edges.len()
                && tags.iter().all(|t| edges.contains_key(s(t))),
            &format!("RESULT_TAG {name}"),
        )?;
        let state = if let Some(schema) = h.get("state") {
            ensure(
                h["clear"] == "controller" && !arr(&h["checks"]).is_empty(),
                "PATCH_RIGHTS",
            )?;
            &ex["records"][s(schema)]
        } else {
            state
        };
        let patch = obj(&ex["records"][s(&output["patch"])]);
        ensure(
            patch.len() == arr(&h["writes"]).len()
                && patch.iter().all(|(k, t)| {
                    arr(&h["writes"]).iter().any(|w| w == k)
                        && state.get(k).is_some_and(|v| {
                            t == &format!("Optional<{}>", s(v))
                                || t == v && s(t).starts_with("Optional<")
                        })
                }),
            "PATCH_RIGHTS",
        )?;
        for (tag, e) in &model.nodes[name.as_str()].edges {
            if let Some(f) = e.provides.iter().find(|f| !patch.contains_key(**f)) {
                return Err(format!("PROVIDES {name}.{tag} {f} isn't in the patch"));
            }
        }
        let writes = arr(&n["tools"]).iter().any(|t| {
            obj(decls).iter().any(|(id, d)| {
                id.ends_with(&format!(".{}", s(t)))
                    && arr(&d["effect"]).iter().any(|x| x == "write")
            })
        });
        model.check(name, writes, n, state)?;
    }
    model.traceable(g, decls)?;
    if model.waits {
        for key in [
            "steps",
            "elapsedSeconds",
            "verificationReads",
            "approvals",
            "replans",
            "clarifications",
        ] {
            let limit = match key {
                "steps" => 128,
                "elapsedSeconds" => cap(decls, key),
                _ => 64,
            };
            ensure(
                model.bound(key).is_some_and(|n| n > 0 && n <= limit),
                "GRAPH_BOUND",
            )?;
        }
    } else {
        ensure(
            model.restarts() <= 32 && g["bounds"]["deadlineSource"] == "objective",
            "GRAPH_BOUND",
        )?;
    }
    if let (Some(own), Some(policy)) = (model.bound("steps"), declared(decls, "steps"))
        && policy < own
    {
        g["bounds"]["steps"] = json!(policy.to_string());
    }
    Ok(())
}

/// Check the next transition of a run. `path` holds the results so far and the new
/// one, and `patch` names the fields the new one sets. Earlier steps passed this
/// check when they were committed.
///
/// A wake carries the generation of its wait. A probe also needs a newer cursor.
pub fn path(request: &V) -> Res {
    let model = Model::new(&request["graph"])?;
    let steps = arr(&request["path"]);
    ensure(
        !steps.is_empty() && steps.len() <= model.bound("steps").unwrap_or(128) as usize,
        "STEPS",
    )?;
    let patch = names(&request["patch"])?;
    let mut st = model.start();
    let (mut generation, mut cursor) = (0u64, 0u64);
    let (mut restarts, mut approvals, mut clarifications) = (0, 0, 0);
    let within = |n: u32, key| n <= model.bound(key).unwrap_or(u32::MAX);
    for (i, step) in steps.iter().enumerate() {
        let (at, tag) = (st.node, s(&step["tag"]));
        let role = model.role(at);
        let edge = model.nodes.get(at).and_then(|n| n.edges.get(tag));
        let edge = edge.ok_or_else(|| format!("EDGE {at}.{tag}"))?;
        if role == Some(Role::Wait) {
            ensure(
                step["generation"].as_u64() == Some(generation),
                "STALE_WAKE",
            )?;
        }
        let reviewed = st.reviewed;
        let changed = names(&step["changed"])?;
        ensure(
            changed.is_empty() || role == Some(Role::Refresh),
            &format!("CHANGED {at}.{tag} isn't a refresh"),
        )?;
        // A host that tracks facts has to say whether they came back the same.
        if i + 1 == steps.len() && role == Some(Role::Refresh) && !model.facts.is_empty() {
            ensure(
                step["changed"].is_array() && changed.iter().all(|f| model.facts.contains_key(f)),
                &format!("CHANGED {at}.{tag} has to list the facts that differ"),
            )?
        }
        st = model.commit(&st, tag, &changed)?;
        if model.role(st.node) == Some(Role::Effect)
            && let Some(limit) = model.bound("steps")
        {
            // Finding out what happened takes steps too.
            let need = explore::recovery(&model, st.node);
            ensure(
                i as u32 + 1 + need <= limit,
                &format!("RECOVERY_RESERVE {} needs {need} more steps", st.node),
            )?;
        }
        if edge.means == Some(Means::Probe) {
            let next = step["cursor"].as_u64().unwrap_or_default();
            ensure(next > cursor, "STALE_CURSOR")?;
            cursor = next;
        }
        if model
            .role(st.node)
            .map_or(st.node == "wait", |r| r == Role::Wait)
        {
            generation += 1;
            clarifications += u32::from(role == Some(Role::Clarification));
        }
        restarts += u32::from(edge.means == Some(Means::Restart));
        approvals += u32::from(edge.means == Some(Means::Granted));
        ensure(restarts <= model.restarts(), "REPLAN_LIMIT")?;
        ensure(
            within(clarifications, "clarifications") && within(approvals, "approvals"),
            "PROMPT_LIMIT",
        )?;
        if i + 1 < steps.len() {
            continue;
        }
        if let Some(field) = edge.provides.iter().find(|f| !patch.contains(*f)) {
            return Err(format!("PROVIDES {at}.{tag} {field} was not set"));
        }
        // The compiler only sees declared changes, so no other may touch a review.
        let held = if st.reviewed {
            model.guarded()
        } else {
            &model.reviewed
        };
        let mut undeclared = patch.intersection(held);
        if (reviewed || st.reviewed)
            && let Some(field) = undeclared.find(|f| !edge.provides.contains(*f))
        {
            return Err(format!("REVIEW_BYPASS {at}.{tag} sets reviewed {field}"));
        }
    }
    Ok(
        json!({"node":st.node,"admitted":st.admitted,"outstanding":st.outstanding,"reviewed":st.reviewed,"generation":generation}),
    )
}
