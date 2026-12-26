//! Judge the evidence requirements of an action. Every branch reads the same snapshot,
//! and only what a group rests on, or can't do without, reaches the rest of a decision.
use super::*;

/// How deep the blocks of a requirement may nest, and how many facts all of an action's
/// requirements may ask for once they are written out.
pub const DEPTH: usize = 16;
pub const LEAVES: usize = 256;
pub const GROUPS: [&str; 3] = ["SATISFIED", "UNSATISFIED", "BLOCKED"];
/// Why a group doesn't hold. The last one that applies is given as the reason, and
/// those from `ISSUER` on stop the whole group.
const CODES: [&str; 6] = [
    "UNKNOWN",
    "STALE",
    "ISSUER",
    "UNTRUSTED",
    "CONFLICTED",
    "ERROR",
];

type Key = (String, String);
/// What reading each fact turned up, before any age limit.
type Looked = BTreeMap<Key, Option<Sight>>;
#[derive(Clone, Copy, PartialEq)]
enum Group {
    Satisfied,
    Unsatisfied,
    Blocked,
}
struct Judged {
    status: Group,
    /// Place in `CODES`. Means nothing if the group is satisfied.
    code: usize,
    report: V,
    /// Observations that this rests on or can't do without.
    uses: Vec<(Key, Sight)>,
    /// Observations that stop the whole group.
    vetoes: Vec<(Key, Sight)>,
}

impl Context<'_> {
    pub(super) fn requirements(&mut self, dec: &mut Decision, groups: &V) -> Vec<V> {
        let mut looked = Looked::new();
        let mut out = vec![];
        for g in arr(groups) {
            let mut found = self.group(g, &mut looked);
            advise(&mut found.report, found.status == Group::Blocked);
            let id = s(&g["id"]);
            let kept = if found.status == Group::Blocked {
                found.vetoes
            } else {
                found.uses
            };
            let seen: Vec<_> = kept
                .iter()
                .map(|((fact, _), sight)| {
                    json!([fact, sight.subject, sight.found.as_ref().ok().map(digest)])
                })
                .collect();
            dec.proofs.insert(digest(&json!([
                id,
                found.report,
                seen,
                self.snap["evidence"],
                self.snap["instant"],
                self.snap["cutoff"]
            ])));
            match found.status {
                Group::Satisfied => (),
                Group::Unsatisfied => dec.reason(3, id, CODES[found.code]),
                Group::Blocked => dec.reason(0, id, CODES[found.code]),
            }
            for (key, sight) in kept {
                match self.sights.entry(key) {
                    Entry::Vacant(e) => {
                        e.insert(sight);
                    }
                    Entry::Occupied(mut e) => e.get_mut().merge(sight),
                }
            }
            out.push(found.report);
        }
        out
    }
    fn group(&mut self, node: &V, looked: &mut Looked) -> Judged {
        if node["op"] == "need" {
            return self.leaf(node, looked);
        }
        let any = node["op"] == "any";
        let step = self.step();
        // Every branch is judged, because a fault in one stops the group.
        let of: Vec<_> = arr(&node["of"])
            .iter()
            .map(|x| self.group(x, looked))
            .collect();
        let holds = |x: &Judged| x.status == Group::Satisfied;
        let status = if step.is_err() || of.iter().any(|x| x.status == Group::Blocked) {
            Group::Blocked
        } else if of.iter().all(holds) || any && of.iter().any(holds) {
            Group::Satisfied
        } else {
            Group::Unsatisfied
        };
        let chosen = of.iter().position(holds);
        let chosen = chosen.filter(|_| any && status == Group::Satisfied);
        let failed = of.iter().filter(|x| !holds(x)).map(|x| x.code).max();
        let code = if step.is_err() {
            CODES.len() - 1
        } else {
            failed.unwrap_or(0)
        };
        let mut report = json!({"id":node["id"],"op":node["op"],"status":GROUPS[status as usize]});
        if let Some(name) = node.get("name") {
            report["name"] = name.clone()
        }
        if any {
            report["branch"] = chosen.map_or(V::Null, |n| of[n].report["id"].clone())
        }
        let (mut uses, mut vetoes, mut children) = (vec![], vec![], vec![]);
        for (n, x) in of.into_iter().enumerate() {
            if !any || chosen == Some(n) {
                uses.extend(x.uses)
            }
            vetoes.extend(x.vetoes);
            children.push(x.report);
        }
        report["of"] = json!(children);
        Judged {
            status,
            code,
            report,
            uses,
            vetoes,
        }
    }
    fn leaf(&mut self, node: &V, looked: &mut Looked) -> Judged {
        let name = s(&node["fact"]);
        let limit = s(&node["age"]).parse::<i64>().unwrap_or(0);
        let key = self
            .step()
            .and_then(|_| self.expr(&json!(["?", "path", node["key"]])))
            .ok()
            .filter(|key| !key.is_null());
        let mut report = json!({"id":node["id"],"op":"need","fact":name,"subject":key,"limit":node["age"],"action":null});
        let sight = key.and_then(|key| {
            let id = (name.to_owned(), key.to_string());
            let sight = looked.entry(id.clone()).or_insert_with(|| {
                // Look without what other rules noted, such as a shorter limit.
                let before = std::mem::take(&mut self.sights);
                let row = self.fact(name, &key);
                let sight = std::mem::replace(&mut self.sights, before).remove(&id);
                sight.filter(|_| row != Err(Error))
            });
            Some((id, sight.clone()?))
        });
        let now = millis(&self.snap["instant"]).ok();
        let (Some((id, mut sight)), Some(now)) = (sight, now) else {
            report["status"] = json!("BLOCKED");
            report["observation"] = json!("ERROR");
            return Judged {
                status: Group::Blocked,
                code: CODES.len() - 1,
                report,
                uses: vec![],
                vetoes: vec![],
            };
        };
        sight.limit(Some(limit));
        let state = sight.report(name, now);
        for key in ["age", "action"] {
            if let Some(v) = state.get(key) {
                report[key] = v.clone()
            }
        }
        let observation = s(&state["status"]);
        report["observation"] = json!(observation);
        let (status, code) = match observation {
            "CURRENT" => (Group::Satisfied, "UNKNOWN"),
            "STALE" => (Group::Unsatisfied, "STALE"),
            "MISSING" | "FUTURE" | "NO_ROW" => (Group::Unsatisfied, "UNKNOWN"),
            other => (Group::Blocked, other),
        };
        report["status"] = json!(GROUPS[status as usize]);
        let vetoes = if status == Group::Blocked {
            vec![(id.clone(), sight.clone())]
        } else {
            vec![]
        };
        Judged {
            status,
            code: CODES
                .iter()
                .position(|c| *c == code)
                .unwrap_or(CODES.len() - 1),
            report,
            uses: vec![(id, sight)],
            vetoes,
        }
    }
}
/// Keep only the advice that is still needed. What a satisfied group didn't use can stay
/// as it is, and a fault has to be looked into before anything is worth looking up again.
fn advise(node: &mut V, blocked: bool) {
    let satisfied = node["status"] == "SATISFIED";
    if let Some(of) = node.get_mut("of").and_then(V::as_array_mut) {
        for x in of {
            if satisfied {
                silence(x)
            } else {
                advise(x, blocked)
            }
        }
    } else if blocked && node["action"] != "INVESTIGATE" {
        node["action"] = V::Null
    }
}
fn silence(node: &mut V) {
    match node.get_mut("of").and_then(V::as_array_mut) {
        Some(of) => of.iter_mut().for_each(silence),
        None => node["action"] = V::Null,
    }
}

/// Refuse an action's requirements unless a compiler could have written them.
pub(super) fn check(id: &str, action: &V, decls: &V) -> Result<(), String> {
    let wrong = || format!("PROGRAM_REQUIREMENT {id}");
    let groups = action["requirements"].as_array().ok_or_else(wrong)?;
    let writes = arr(&action["effect"]).iter().any(|e| e == "write");
    ensure(!groups.is_empty() && writes, &wrong())?;
    let mut tree = Tree {
        root: format!("{}.", s(&action["input"][0])),
        decls,
        leaves: 0,
        ids: BTreeSet::new(),
    };
    for g in groups {
        let own = s(&g["id"]).strip_prefix(id).unwrap_or("");
        let sound = own.starts_with('.') && g["name"].is_string() && tree.sound(g, 0);
        ensure(sound, &wrong())?
    }
    Ok(())
}
struct Tree<'a> {
    root: String,
    decls: &'a V,
    leaves: usize,
    ids: BTreeSet<&'a str>,
}
impl<'a> Tree<'a> {
    fn sound(&mut self, node: &'a V, depth: usize) -> bool {
        let keys = |words: &str| obj(node).keys().all(|k| listed(words, k));
        if !node["id"].is_string() || !self.ids.insert(s(&node["id"])) {
            return false;
        }
        if node["op"] == "need" {
            self.leaves += 1;
            let fact = &self.decls[s(&node["fact"])];
            return obj(node).len() == 6
                && keys("id op fact key age issuer")
                && self.leaves <= LEAVES
                && fact["kind"] == "fact"
                && fact["from"] == node["issuer"]
                && s(&node["key"])
                    .strip_prefix(&self.root)
                    .is_some_and(|k| !k.is_empty())
                && s(&node["age"]).parse::<i64>().is_ok_and(|n| n > 0);
        }
        let of = arr(&node["of"]);
        let any = node["op"] == "any";
        let depth = if any { depth } else { depth + 1 };
        (any || node["op"] == "all")
            && keys(if any { "id op of" } else { "id op of name" })
            && node.get("name").is_none_or(V::is_string)
            && of.len() > usize::from(any)
            && depth <= DEPTH
            // Two choices in a row would let the depth go uncounted.
            && (!any || of.iter().all(|x| x["op"] == "all"))
            && of.iter().all(|x| self.sound(x, depth))
    }
}
