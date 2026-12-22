//! Which results still hold after something they were worked out from changed.
//!
//! A result records the digest of every input its node read. It holds while those
//! inputs do. A result worked out again with the same value stops the change
//! there, because nothing further along read anything different.
use crate::graph::{Means, Model, Role};
use crate::*;

#[derive(Clone, Copy, PartialEq)]
enum Status {
    Valid,
    /// An input is different, so work it out again.
    Stale,
    /// An input has to be worked out first. This may turn out to hold.
    Waiting,
}
struct Plan<'a> {
    model: &'a Model<'a>,
    artifacts: &'a V,
    observed: &'a V,
    fingerprint: &'a V,
    status: BTreeMap<&'a str, Status>,
    /// The input that led to each result that doesn't hold.
    because: BTreeMap<&'a str, &'a str>,
    /// Nodes to run again, inputs first.
    order: Vec<&'a str>,
}
impl<'a> Plan<'a> {
    fn digest(&self, field: &str) -> &'a V {
        let seen = &self.observed[field]["digest"];
        if self.model.facts.contains_key(field) && !seen.is_null() {
            seen
        } else {
            &self.artifacts[field]["digest"]
        }
    }
    fn judge(&mut self, field: &'a str) -> Status {
        if let Some(status) = self.status.get(field) {
            return *status;
        }
        // A fact is looked up, not worked out. Whatever was seen last is current.
        if self.model.facts.contains_key(field) {
            return Status::Valid;
        }
        let made = &self.artifacts[field];
        // A graph that works a field out from itself doesn't compile. If a host
        // sends one anyway, nothing in the loop holds.
        self.status.insert(field, Status::Stale);
        let mut status = Status::Valid;
        for (input, digest) in obj(&made["inputs"]) {
            let above = self.judge(input);
            let next = if above != Status::Valid {
                Status::Waiting
            } else if self.digest(input) != digest {
                Status::Stale
            } else {
                continue;
            };
            // One changed input is enough to know, whatever the others turn out to be.
            if status != Status::Stale {
                status = next;
                self.because.insert(field, input);
            }
        }
        let node = s(&made["node"]);
        // An approval covers terms, not the work behind them. Once the new terms
        // are known, they alone say whether it stands.
        if status != Status::Waiting
            && self.model.nodes[node].role == Role::Approval
            && self.fingerprint.is_string()
        {
            if made["fingerprint"] == *self.fingerprint {
                status = Status::Valid;
                self.because.remove(field);
            } else {
                status = Status::Stale
            }
        }
        self.status.insert(field, status);
        if status != Status::Valid && !self.order.contains(&node) {
            self.order.push(node)
        }
        status
    }
    fn why(&self, field: &'a str) -> Vec<&'a str> {
        let mut path = vec![field];
        while let Some(from) = self.because.get(path.last().unwrap()) {
            if path.contains(from) {
                break;
            }
            path.push(from)
        }
        path.reverse();
        path
    }
}

/// Say what to run again. This decides nothing about the write: the policy judges
/// the new proposal, and the transition check guards the way to it.
pub fn replan(r: &V) -> Res {
    let model = Model::new(&r["graph"])?;
    ensure(
        !model.facts.is_empty(),
        "UNTRACKED the graph doesn't say which fields hold facts",
    )?;
    let artifacts = &r["artifacts"];
    for (field, made) in obj(artifacts) {
        let node = model.nodes.get(s(&made["node"]));
        let node = node.ok_or_else(|| format!("ARTIFACT {field} has no node"))?;
        ensure(
            made["digest"].is_string()
                && node.edges.values().any(|e| e.provides.contains(&**field)),
            &format!("ARTIFACT {field}"),
        )?;
        let inputs = obj(&made["inputs"]);
        ensure(
            model.facts.contains_key(field.as_str())
                || inputs.len() == node.requires.len()
                    && node.requires.iter().all(|i| inputs.contains_key(*i)),
            &format!("INPUTS {field} has to record everything its node requires"),
        )?;
        if let Some(lost) = inputs.keys().find(|i| artifacts[*i].is_null()) {
            return Err(format!(
                "INPUTS {field} was made from {lost}, which is missing"
            ));
        }
    }
    for field in obj(&r["observed"]).keys() {
        ensure(
            model.facts.contains_key(field.as_str()),
            &format!("OBSERVED {field} isn't a fact"),
        )?
    }
    let mut plan = Plan {
        model: &model,
        artifacts,
        observed: &r["observed"],
        fingerprint: &r["fingerprint"],
        status: BTreeMap::new(),
        because: BTreeMap::new(),
        order: vec![],
    };
    let changes: Vec<_> = obj(&r["observed"])
        .iter()
        .filter(|(f, seen)| !artifacts[*f].is_null() && seen["digest"] != artifacts[*f]["digest"])
        .map(|(f, seen)| {
            json!({"field":f,"fact":model.facts[f.as_str()],
                "from":artifacts[f]["version"],"to":seen["version"]})
        })
        .collect();
    let mut results = json!({});
    let mut consent = json!({});
    for (field, made) in obj(artifacts) {
        let status = plan.judge(field);
        if model.nodes[s(&made["node"])].role == Role::Approval {
            consent[field] = json!(match status {
                Status::Valid => "KEEP",
                Status::Waiting => "PENDING",
                Status::Stale => "RENEW",
            });
        }
        let status = match status {
            Status::Valid => "VALID",
            Status::Stale => "STALE",
            Status::Waiting => "WAITING",
        };
        results[field] = json!({"status":status,"node":made["node"],"because":plan.why(field)});
    }
    // Once a request may have gone out, working things out again can't undo it.
    // Nor can it undo an effect that an earlier request already had.
    let mut st = model.start();
    let mut settled = false;
    for step in arr(&r["path"]) {
        let tag = s(&step["tag"]);
        let edge = model.nodes.get(st.node).and_then(|n| n.edges.get(tag));
        match edge.and_then(|e| e.means) {
            Some(Means::Existing) => settled = false,
            Some(Means::Proven | Means::Closed) => settled = true,
            _ => (),
        }
        st = model.commit(&st, tag, &graph::names(&step["changed"])?)?;
    }
    let writing = model.nodes.get(st.node).map(|n| n.role) == Some(Role::Effect);
    let action = if st.outstanding || st.admitted && writing || st.existing && !settled {
        "RECONCILE"
    } else if st.admitted || st.existing {
        "SETTLED"
    } else if plan.order.is_empty() {
        "NONE"
    } else {
        "REPLAN"
    };
    let rerun = if action == "REPLAN" {
        plan.order.clone()
    } else {
        vec![]
    };
    Ok(json!({"action":action,"changes":changes,"results":results,"rerun":rerun,"consent":consent}))
}
