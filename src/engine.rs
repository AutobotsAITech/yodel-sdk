use crate::*;
use bigdecimal::BigDecimal;
use serde::{Deserialize, Serialize};
use std::cmp::{Ordering, Reverse};
use std::collections::btree_map::Entry;
use std::str::FromStr;

#[derive(Copy, Clone, PartialEq, Eq, PartialOrd, Ord, Debug, Serialize, Deserialize)]
#[serde(rename_all = "UPPERCASE")]
enum Finding {
    False,
    True,
    Unknown,
    Stale,
    Conflicted,
    Error,
}
use Finding::*;
type Eval = Result<V, Finding>;
impl Finding {
    fn combine(self, other: Self, and: bool) -> Self {
        let decisive = if and { False } else { True };
        if self == decisive || other == decisive {
            decisive
        } else {
            self.max(other)
        }
    }
    fn neg(self) -> Self {
        match self {
            True => False,
            False => True,
            _ => self,
        }
    }
    fn value(self) -> Eval {
        match self {
            True => Ok(json!(true)),
            False => Ok(json!(false)),
            _ => Err(self),
        }
    }
}
fn finding(v: Eval) -> Finding {
    match v {
        Ok(V::Bool(true)) => True,
        Ok(V::Bool(false)) => False,
        Err(f) => f,
        _ => Error,
    }
}
pub const VERDICTS: [&str; 7] = [
    "BLOCKED",
    "DENY",
    "NEEDS_CLARIFICATION",
    "NEEDS_EVIDENCE",
    "NEEDS_APPROVAL",
    "BUDGET_EXHAUSTED",
    "ALLOW",
];
#[derive(Default)]
struct Decision {
    reasons: BTreeSet<(usize, usize, String, String)>,
    proofs: BTreeSet<String>,
    claims: BTreeSet<String>,
    approvals: BTreeSet<String>,
}
impl Decision {
    fn reason(&mut self, priority: usize, rule: &str, code: &str) {
        let scope = [
            "platform",
            "organization",
            "tenant",
            "principal",
            "delegation",
            "objective",
            "action",
        ]
        .iter()
        .position(|x| rule.starts_with(x))
        .unwrap_or(7);
        self.reasons
            .insert((priority, scope, rule.into(), code.into()));
    }
    fn prove(&mut self, id: &str, f: Finding, snap: &V, evidence: &V) {
        self.proofs.insert(digest(&json!([
            id,
            f,
            evidence,
            snap["instant"],
            snap["cutoff"]
        ])));
    }
    fn check(&mut self, id: &str, f: Finding, snap: &V, evidence: &V) {
        self.prove(id, f, snap, evidence);
        match f {
            True => (),
            False => self.reason(1, id, "REQUIREMENT_FAILED"),
            Unknown | Stale => self.reason(3, id, s(&json!(f))),
            Conflicted | Error => self.reason(0, id, s(&json!(f))),
        }
    }
    fn finish(&self, cost: &V) -> V {
        let verdict = VERDICTS[self.reasons.first().map_or(6, |r| r.0)];
        let reasons: Vec<_> = self
            .reasons
            .iter()
            .map(|(_, _, id, code)| (id, code))
            .collect();
        json!({"verdict":verdict,"proofs":self.proofs,"reasons":reasons,"claims":self.claims,"approvals":self.approvals,"costs":cost})
    }
}
pub fn order(a: &V, b: &V, ty: &str) -> Result<Ordering, String> {
    compare(a, b, ty).map_err(|_| "ORDER".into())
}
/// Longest list a collection operation reads.
const ITEMS: usize = 256;
fn compare(a: &V, b: &V, ty: &str) -> Result<Ordering, Finding> {
    if matches!(ty, "Int64" | "Decimal" | "USD" | "Duration") {
        let num = |x: &V| BigDecimal::from_str(s(x)).map_err(|_| Error);
        Ok(num(a)?.cmp(&num(b)?))
    } else {
        Ok(s(a).cmp(s(b)))
    }
}

/// Instants also compare as text, so only the one accepted spelling counts.
fn millis(v: &V) -> Result<i64, Finding> {
    if !types::valid("Instant", v) {
        return Err(Error);
    }
    arithmetic::millis(v).ok_or(Error)
}

// Apply knowledge-time filtering before version selection and freshness.
fn fact(q: &V) -> Eval {
    let now = millis(&q["instant"])?;
    let cutoff = millis(&q["cutoff"])?;
    let mut cells = BTreeMap::new();
    for cell in arr(&q["facts"]) {
        if cell["issuer"] != q["issuer"]
            || cell["subject"] != q["subject"]
            || cell["scope"] != q["scope"]
            || cell["tenant"] != q["tenant"]
            || cell["issuer"] == "model"
            || millis(&cell["recorded"])? > cutoff
            || millis(&cell["observed"])? > now
            || (!cell["retracted"].is_null() && millis(&cell["retracted"])? <= cutoff)
        {
            continue;
        }
        let version = s(&cell["version"]).parse::<u64>().map_err(|_| Error)?;
        if version < s(&q["version"]).parse::<u64>().map_err(|_| Error)? {
            continue;
        }
        cells.entry(version).or_insert_with(Vec::new).push(cell);
    }
    let (_, latest) = cells.last_key_value().ok_or(Unknown)?;
    let cell = latest
        .iter()
        .max_by_key(|c| s(&c["observed"]))
        .ok_or(Unknown)?;
    if latest.iter().any(|c| c["value"] != cell["value"]) {
        return Err(Conflicted);
    }
    if latest
        .iter()
        .any(|c| c["complete"] != true || c.get("value").is_none())
    {
        return Err(Unknown);
    }
    if now - millis(&cell["observed"])? >= s(&q["maxAge"]).parse::<i64>().map_err(|_| Error)? {
        return Err(Stale);
    }
    Ok(cell["value"].clone())
}
struct Context<'a> {
    snap: &'a V,
    decls: &'a V,
    exports: &'a V,
    vars: V,
    /// Values of collection variables, innermost last.
    items: Vec<V>,
    /// The record type the candidate has, when an action is being decided.
    proposes: &'a str,
    steps: usize,
    aborted: bool,
    strict_arithmetic: bool,
    /// The proposal that rules are judged for, or null.
    candidate: V,
    /// Whether the receipt passed every rule of its evidence.
    confirmed: Option<bool>,
    /// The rules that allowed the action are judged again for its receipt. By now every
    /// fact is old, so its age means nothing. The proof itself still judges ages.
    verifying: bool,
    /// Each fact and subject read so far.
    sights: Sights,
    /// What is wrong with a source that this rule read. It counts whether or not the
    /// rule would pass without it.
    fault: Option<&'static str>,
    /// The fact whose own age limit this rule ran into.
    late: Option<String>,
}
type Sights = BTreeMap<(String, String), Sight>;
/// What can be said of a fact that was read.
pub const STATUSES: [&str; 8] = [
    "CURRENT",
    "STALE",
    "MISSING",
    "FUTURE",
    "NO_ROW",
    "ISSUER",
    "UNTRUSTED",
    "CONFLICTED",
];
/// What reading one fact about one subject turned up.
#[derive(Clone)]
struct Sight {
    subject: V,
    /// The observation relied on, or why there is none.
    found: Result<V, &'static str>,
    /// Why the observation had no row to use.
    row: Option<Finding>,
    /// The least age any rule allows, in milliseconds.
    limit: Option<i64>,
}
impl Sight {
    /// Combine what two candidates found. The worse row problem and the shorter
    /// limit stand, so the order of the candidates makes no difference.
    fn merge(&mut self, other: Self) {
        self.row = self.row.max(other.row);
        self.limit(other.limit);
    }
    /// Whether the source itself can't be relied on, however new it is.
    fn faulty(&self) -> bool {
        let source = matches!(self.found, Err("ISSUER" | "UNTRUSTED" | "CONFLICTED"));
        source || self.row == Some(Conflicted)
    }
    fn limit(&mut self, limit: Option<i64>) {
        self.limit = [self.limit, limit].into_iter().flatten().min()
    }
    /// How to put it right goes with what is wrong. Looking again helps only if
    /// the trouble is age or absence.
    fn report(&self, name: &str, now: i64) -> V {
        let mut out = json!({"fact":name,"subject":self.subject});
        let status = match &self.found {
            Err(status) => status,
            Ok(seen) => {
                for key in ["observed", "validUntil", "version", "evidence"] {
                    if let Some(v) = seen.get(key) {
                        out[key] = v.clone()
                    }
                }
                let age = arithmetic::millis(&seen["observed"]).map(|at| now - at);
                if let Some(age) = age {
                    out["age"] = json!(age.to_string())
                }
                let expired = arithmetic::millis(&seen["validUntil"]).is_some_and(|t| t <= now);
                // Another look won't settle a conflict, however old this one is.
                if self.row == Some(Conflicted) {
                    "CONFLICTED"
                } else if expired || self.limit.zip(age).is_some_and(|(limit, age)| age >= limit) {
                    "STALE"
                } else if self.row.is_some() {
                    "NO_ROW"
                } else {
                    "CURRENT"
                }
            }
        };
        if let Some(limit) = self.limit {
            out["limit"] = json!(limit.to_string())
        }
        out["status"] = json!(status);
        out["action"] = match status {
            "CURRENT" => V::Null,
            "STALE" | "MISSING" | "FUTURE" => json!("REFRESH"),
            "NO_ROW" => json!("REPLAN"),
            _ => json!("INVESTIGATE"),
        };
        out
    }
}
/// Add what one part of a decision saw to the rest.
fn gather(all: &mut Sights, more: Sights) {
    for (id, sight) in more {
        match all.entry(id) {
            Entry::Vacant(e) => {
                e.insert(sight);
            }
            Entry::Occupied(mut e) => e.get_mut().merge(sight),
        }
    }
}
impl<'a> Context<'a> {
    fn new(decls: &'a V, exports: &'a V, vars: V) -> Self {
        Context {
            snap: &V::Null,
            decls,
            exports,
            vars,
            items: vec![],
            proposes: "",
            steps: 4096,
            aborted: false,
            strict_arithmetic: false,
            candidate: V::Null,
            confirmed: None,
            verifying: false,
            sights: Sights::new(),
            fault: None,
            late: None,
        }
    }
    fn step(&mut self) -> Result<(), Finding> {
        if self.steps == 0 {
            self.aborted = true;
            return Err(Error);
        }
        self.steps -= 1;
        Ok(())
    }
    fn expr(&mut self, e: &V) -> Eval {
        let value = self.eval(e);
        // Boolean siblings may settle an unknown, but a failed computation
        // inside a guarded expression still counts in the strict profile.
        if self.strict_arithmetic && value == Err(Error) {
            self.fault.get_or_insert("ERROR");
        }
        value
    }
    fn eval(&mut self, e: &V) -> Eval {
        self.step()?;
        let op = s(&e[1]);
        let name = s(&e[2]);
        match op {
            "lit" => Ok(e[2].clone()),
            "path" => {
                let mut parts = name.split('.');
                let mut value = &self.vars;
                if let Some(i) = name.strip_prefix("_item") {
                    let i = i.split('.').next().unwrap().parse::<usize>();
                    value = i.ok().and_then(|i| self.items.get(i)).ok_or(Error)?;
                    parts.next();
                }
                for p in parts {
                    value = value.get(p).ok_or(Unknown)?
                }
                Ok(value.clone())
            }
            "const" => decision::known(e, self.exports).ok_or(Unknown),
            "field" => {
                let source = s(&e[2][2]);
                let record = if e[2][1] == "call" && self.decls[source]["kind"] == "fact" {
                    let key = self.expr(&e[2][3][0])?;
                    self.row(source, &key)?
                } else {
                    self.expr(&e[2])?
                };
                record.get(s(&e[3])).cloned().ok_or(Unknown)
            }
            "match" => {
                let subject = self.expr(&e[2])?;
                for arm in arr(&e[3]) {
                    for p in arr(&arm[0]) {
                        if self.expr(p)? == subject {
                            return self.expr(&arm[1]);
                        }
                    }
                }
                // Without a fallback every known value has an arm.
                if e[4].is_null() {
                    Err(Error)
                } else {
                    self.expr(&e[4])
                }
            }
            "any" | "all" | "count" | "sum" => {
                let list = self.expr(&e[2])?;
                let list = list.as_array().filter(|x| x.len() <= ITEMS).ok_or(Error)?;
                let mut found = vec![];
                for item in list {
                    self.items.push(item.clone());
                    let v = self.expr(&e[4]);
                    self.items.pop();
                    found.push(v);
                }
                if matches!(op, "any" | "all") {
                    let all = op == "all";
                    return found
                        .into_iter()
                        .map(finding)
                        .fold(if all { True } else { False }, |a, b| a.combine(b, all))
                        .value();
                }
                if let Some(f) = found.iter().filter_map(|x| x.as_ref().err()).max() {
                    return Err(*f);
                }
                let mut values = found.into_iter().flatten();
                if op == "count" {
                    return Ok(json!(values.filter(|v| *v == true).count().to_string()));
                }
                let ty = s(&e[0]);
                values
                    .try_fold(json!("0"), |a, b| arithmetic::apply("+", &a, ty, &b, ty))
                    .ok_or(Error)
            }
            "list" => Ok(V::Array(
                arr(&e[2])
                    .iter()
                    .map(|x| self.expr(x))
                    .collect::<Result<_, _>>()?,
            )),
            "not" => finding(self.expr(&e[2])).neg().value(),
            "and" => {
                let a = finding(self.expr(&e[2]));
                let b = finding(self.expr(&e[3]));
                a.combine(b, true).value()
            }
            "or" => self.either(&e[2], &e[3]).value(),
            "+" | "-" | "*" => {
                let (a, b) = (self.expr(&e[2]), self.expr(&e[3]));
                if let (Err(x), Err(y)) = (&a, &b) {
                    return Err(*x.max(y));
                }
                arithmetic::apply(op, &a?, s(&e[2][0]), &b?, s(&e[3][0])).ok_or(Error)
            }
            "call" => {
                if name == "builtin.fresh" {
                    return self.fresh(&e[3][0], &e[3][1]);
                }
                let args: Vec<_> = arr(&e[3]).iter().map(|x| self.expr(x)).collect();
                if let Some(err) = args.iter().filter_map(|x| x.as_ref().err()).max() {
                    return Err(*err);
                }
                let args: Vec<V> = args.into_iter().collect::<Result<_, _>>()?;
                if self.decls[name]["kind"] == "evidence" {
                    return self.confirmed.map(V::Bool).ok_or(Unknown);
                }
                if self.decls[name]["kind"] == "fact" {
                    return self.fact(name, &args[0]);
                }
                let first = args.first().unwrap_or(&V::Null);
                let second = args.get(1).unwrap_or(&V::Null);
                let snap = self.snap;
                match name {
                    "builtin.size" => Ok(json!(arr(first).len().to_string())),
                    "builtin.min" | "builtin.max" => {
                        let second_wins = compare(first, second, s(&e[0]))?.is_gt();
                        let v = if second_wins == (name == "builtin.min") {
                            second
                        } else {
                            first
                        };
                        Ok(v.clone())
                    }
                    "builtin.abs" => arithmetic::abs(first, s(&e[0])).ok_or(Error),
                    "builtin.round" => arithmetic::round(first, second).ok_or(Error),
                    "builtin.present" => Ok(json!(!first.is_null())),
                    "builtin.value" => {
                        if first.is_null() {
                            Err(Unknown)
                        } else {
                            Ok(first.clone())
                        }
                    }
                    _ if primitives::reads_offer(name) => {
                        let offer = self.offer(first)?;
                        primitives::predicate(name, &args, snap, &offer)
                            .map(V::Bool)
                            .ok_or(Unknown)
                    }
                    _ => primitives::predicate(name, &args, snap, &V::Null)
                        .map(V::Bool)
                        .ok_or(Unknown),
                }
            }
            _ => {
                let a = self.expr(&e[2]);
                let b = self.expr(&e[3]);
                if let (Err(x), Err(y)) = (&a, &b) {
                    return Err(*x.max(y));
                }
                let a = a?;
                let b = b?;
                Ok(json!(match op {
                    "==" => a == b,
                    "!=" => a != b,
                    "in" => arr(&b).contains(&a),
                    _ => {
                        let cmp = compare(&a, &b, s(&e[2][0]))?;
                        match op {
                            "<" => cmp.is_lt(),
                            ">" => cmp.is_gt(),
                            "<=" => cmp.is_le(),
                            ">=" => cmp.is_ge(),
                            _ => return Err(Error),
                        }
                    }
                }))
            }
        }
    }
    /// `a or b`. Both sides are read, so a faulty source is always noticed. Once one side
    /// holds, nothing else on the other needs looking up again.
    fn either(&mut self, a: &V, b: &V) -> Finding {
        let before = std::mem::take(&mut self.sights);
        let late = self.late.take();
        let mut side = |e| {
            let f = finding(self.expr(e));
            (f, std::mem::take(&mut self.sights), self.late.take())
        };
        let (a, b) = (side(a), side(b));
        self.sights = before;
        self.late = late;
        let spare = [a.0 != True && b.0 == True, a.0 == True];
        for ((_, mut sights, late), spare) in [&a, &b].map(Clone::clone).into_iter().zip(spare) {
            if spare {
                sights.retain(|_, x| x.faulty())
            } else {
                self.late = self.late.take().or(late)
            }
            gather(&mut self.sights, sights)
        }
        a.0.combine(b.0, false)
    }
    /// Whether a fact has a usable row whose own observation is younger than a limit.
    /// The compiler requires a fact here. Its key is evaluated only once.
    fn fresh(&mut self, call: &V, limit: &V) -> Eval {
        let name = s(&call[2]);
        let key = self.step().and_then(|_| self.expr(&call[3][0]));
        let row = key.clone().and_then(|key| self.fact(name, &key));
        let limit = self.expr(limit)?;
        let limit = s(&limit).parse::<i64>().map_err(|_| Error)?;
        let key = key?;
        let young = self.young(name, &key, limit);
        row?;
        if young? { Ok(json!(true)) } else { Err(Stale) }
    }
    /// Whether an observation that was just read is younger than this. Reports ask for
    /// the least age that anything allowed it.
    fn young(&mut self, name: &str, key: &V, limit: i64) -> Result<bool, Finding> {
        let now = millis(&self.snap["instant"])?;
        let id = (name.to_owned(), key.to_string());
        let Some(sight) = self.sights.get_mut(&id).filter(|_| !self.verifying) else {
            return Ok(true);
        };
        sight.limit(Some(limit));
        match &sight.found {
            Ok(seen) => Ok(now - millis(&seen["observed"])? < limit),
            Err(_) => Ok(true),
        }
    }
    /// The current offer for the listing an inquiry is about.
    fn offer(&mut self, inquiry: &V) -> Eval {
        // One predicate takes the listing, the other the whole inquiry.
        let listing = inquiry.get("listing").unwrap_or(inquiry);
        let fact = obj(self.decls)
            .iter()
            .find(|(id, d)| d["kind"] == "fact" && id.ends_with(".CurrentOffer"));
        self.row(fact.ok_or(Unknown)?.0, listing)
    }
    /// The observation of a fact that covers this subject, with the rows about it.
    /// It counts only if it comes from the issuer the policy names and was known
    /// by the time of the decision. The highest version wins, then the latest look,
    /// then the earliest expiry.
    fn observation(&mut self, name: &str, key: &V) -> Eval {
        let found = self.look(name, key)?;
        if let Err(code @ ("ISSUER" | "UNTRUSTED" | "CONFLICTED")) = found {
            self.fault = Some(code)
        }
        let id = (name.to_owned(), key.to_string());
        let sight = self.sights.entry(id).or_insert_with(|| Sight {
            subject: key.clone(),
            found: found.clone(),
            row: None,
            limit: None,
        });
        let seen = match &sight.found {
            Ok(seen) => seen.clone(),
            Err("CONFLICTED") => return Err(Conflicted),
            Err(_) => return Err(Unknown),
        };
        // The issuer's own expiry holds whether or not a rule asks for an age.
        if !self.verifying
            && !seen["validUntil"].is_null()
            && millis(&seen["validUntil"])? <= millis(&self.snap["instant"])?
        {
            return Err(Stale);
        }
        Ok(seen)
    }
    fn look(&self, name: &str, key: &V) -> Result<Result<V, &'static str>, Finding> {
        let snap = self.snap;
        let mut seen: Vec<_> = observations(snap, name)
            .iter()
            .filter(|o| o["subject"].is_null() || o["subject"] == *key)
            .collect();
        if seen.is_empty() {
            return Ok(Err("MISSING"));
        }
        if snap["trusted"] != true {
            return Ok(Err("UNTRUSTED"));
        }
        seen.retain(|o| o["issuer"] == self.decls[name]["from"]);
        if seen.is_empty() {
            return Ok(Err("ISSUER"));
        }
        let (now, cutoff) = (millis(&snap["instant"])?, millis(&snap["cutoff"])?);
        let mut known = vec![];
        for o in seen {
            let at = millis(&o["observed"])?;
            let recorded = o.get("recorded").map_or(Ok(at), millis)?;
            if at <= now && at.max(recorded) <= cutoff {
                // An unversioned look ranks below any version.
                let version = s(&o["version"]).parse::<i64>().unwrap_or(-1);
                let mut o = o.clone();
                if let Some(rows) = o["rows"].as_array_mut() {
                    rows.retain(|r| about(&self.decls[name], r, key))
                }
                let until = match &o["validUntil"] {
                    V::Null => i64::MAX,
                    until => millis(until)?,
                };
                known.push(((version, at, Reverse(until)), o));
            }
        }
        // Text settles what is left, so the order of the list never matters.
        let best = known
            .iter()
            .max_by(|(a, x), (b, y)| a.cmp(b).then_with(|| x.to_string().cmp(&y.to_string())));
        let Some((best, seen)) = best else {
            return Ok(Err("FUTURE"));
        };
        // One version, or one instant without versions, has one answer.
        if known.iter().any(|(rank, o)| {
            rank.0 == best.0 && (best.0 >= 0 || rank.1 == best.1) && o["rows"] != seen["rows"]
        }) {
            return Ok(Err("CONFLICTED"));
        }
        Ok(Ok(seen.clone()))
    }
    /// A whole fact. If it describes the proposal itself, the candidate must
    /// equal a current row. Otherwise it is the row with this key.
    fn fact(&mut self, name: &str, key: &V) -> Eval {
        if self.decls[name]["returns"] != self.proposes {
            return self.row(name, key);
        }
        let seen = self.observation(name, key)?;
        let mut rows = arr(&seen["rows"]).iter();
        let row = rows.find(|r| **r == self.candidate).cloned();
        self.used(name, key, row.ok_or(Unknown))
    }
    /// The current row with this key, whether or not the candidate matches it.
    fn row(&mut self, name: &str, key: &V) -> Eval {
        let seen = self.observation(name, key)?;
        let mut rows: Vec<_> = arr(&seen["rows"]).iter().collect();
        // Several offers can share a key. Prefer the one with the candidate's id.
        if rows.len() > 1 && self.decls[name]["returns"] == self.proposes {
            let id = self.candidate.get("id");
            rows.retain(|r| id.is_some() && r.get("id") == id);
        }
        let row = match rows.as_slice() {
            [] => Err(Unknown),
            [row, rest @ ..] if rest.iter().all(|r| r == row) => Ok((*row).clone()),
            _ => Err(Conflicted),
        };
        self.used(name, key, row)
    }
    /// Note what became of a row, and hold it to the age its fact allows.
    fn used(&mut self, name: &str, key: &V, row: Eval) -> Eval {
        let id = (name.to_owned(), key.to_string());
        if let (Err(f), Some(sight)) = (&row, self.sights.get_mut(&id)) {
            sight.row = sight.row.max(Some(*f));
            if *f == Conflicted {
                self.fault = Some("CONFLICTED")
            }
        }
        let limit = &self.decls[name]["fresh"];
        if limit.is_string() {
            let limit = s(limit).parse::<i64>().map_err(|_| Error)?;
            let young = self.young(name, key, limit)?;
            if row.is_ok() && !young {
                self.late = Some(name.to_owned());
                return Err(Stale);
            }
        }
        row
    }
    /// Judge one condition by itself. `Err` says what is wrong with a source it read,
    /// which stops everything, even where the condition would hold without that source.
    fn judge(&mut self, e: &V) -> Result<Finding, &'static str> {
        self.fault = None;
        self.late = None;
        let f = finding(self.expr(e));
        self.fault.map_or(Ok(f), Err)
    }
    /// Give a reason unless a condition holds.
    fn hold(&mut self, decision: &mut Decision, id: &str, e: &V) {
        match self.judge(e) {
            Err(code) => self.stop(decision, id, code),
            Ok(f) => {
                // The fact says how old it may be, and may say why.
                let late = self.late.take().filter(|_| f == Stale);
                let id = late.map_or(id.to_owned(), |fact| format!("{fact}.fresh"));
                decision.check(&id, f, self.snap, &self.snap["evidence"])
            }
        }
    }
    fn stop(&self, decision: &mut Decision, id: &str, code: &str) {
        decision.prove(id, Error, self.snap, &self.snap["evidence"]);
        decision.reason(0, id, code)
    }
    fn checks(&mut self, decision: &mut Decision, rules: &V) {
        for rule in arr(rules) {
            self.hold(decision, s(&rule[0]), &rule[1])
        }
    }
}
/// What the host observed for a fact. One object speaks for every subject. A list
/// holds separate observations, each of which may name the subject it is about.
pub fn observations<'a>(snap: &'a V, name: &str) -> &'a [V] {
    match snap["facts"].get(name.rsplit('.').next().unwrap()) {
        Some(V::Array(list)) => list,
        Some(one) => std::slice::from_ref(one),
        None => &[],
    }
}
/// Whether a row of this fact describes this subject.
fn about(fact: &V, row: &V, key: &V) -> bool {
    arr(&fact["keys"])
        .iter()
        .any(|k| at(row, s(k)) == Some(key))
}
/// Refuse an observation with a part that wouldn't be read as it was meant.
fn check_observation(
    name: &str,
    fact: &V,
    seen: &V,
    exports: &V,
    tenant: &V,
) -> Result<(), String> {
    let wrong = |part: &str| format!("FACTS {name} {part}");
    ensure(seen.is_object(), &wrong("is not an observation"))?;
    for part in ["issuer", "observed", "rows"] {
        ensure(seen.get(part).is_some(), &wrong(part))?
    }
    let rows = format!("List<{}>", s(&fact["returns"]));
    for (part, v) in obj(seen) {
        let ty = match part.as_str() {
            "issuer" | "evidence" => "Text",
            "observed" | "recorded" | "validUntil" => "Instant",
            "version" => "Int64",
            "subject" => s(&fact["input"][1]),
            "rows" => &rows,
            _ => return Err(wrong(part)),
        };
        types::check(v, ty, exports, tenant)?
    }
    ensure(!s(&seen["version"]).starts_with('-'), &wrong("version"))?;
    let scoped = |r: &V| seen["subject"].is_null() || about(fact, r, &seen["subject"]);
    ensure(arr(&seen["rows"]).iter().all(scoped), &wrong("subject"))
}
fn at<'a>(record: &'a V, path: &str) -> Option<&'a V> {
    path.split('.').try_fold(record, |v, k| v.get(k))
}
/// The one declaration of a kind. Choosing among several would be a guess.
pub fn only<'a>(decls: &'a V, kind: &str) -> Result<(&'a String, &'a V), String> {
    let mut found = obj(decls).iter().filter(|(_, d)| d["kind"] == kind);
    let first = found.next().ok_or_else(|| format!("MISSING {kind}"))?;
    ensure(
        found.next().is_none(),
        &format!("{}_REQUIRED several are declared", kind.to_uppercase()),
    )?;
    Ok(first)
}
fn operation_id(program: &V, snap: &V, p: &V) -> String {
    if let Some(op) = p["operation"].as_str() {
        return op.to_owned();
    }
    digest(&json!([
        program["packages"],
        snap["tenant"],
        snap["subject"],
        p
    ]))
}
/// What an approval covers. Full binding hashes the whole candidate. Once every
/// approval on the action names its terms, only those terms are hashed, along
/// with the parties and the keys that identify the operation. Requirements,
/// budgets and authority are evaluated again for each decision in either case.
fn covered(
    ctx: &mut Context,
    program: &V,
    action: (&str, &V),
    p: &V,
) -> Option<Result<V, Finding>> {
    let (id, action) = action;
    let approvals = arr(&action["approval"]);
    if approvals.is_empty() || approvals.iter().any(|a| a.get("mode").is_none()) {
        return None;
    }
    // A versioned contract outlives unrelated edits to the module, but not a
    // change to the action it authorizes or to the package it runs on.
    let versioned = approvals.iter().all(|a| a["mode"] == "contract");
    let scope = if versioned {
        json!([program["packages"], id, digest(action)])
    } else {
        json!([digest(program)])
    };
    let mut terms = json!({});
    for path in approvals.iter().flat_map(|a| arr(&a["bind"])) {
        match ctx.expr(&json!(["?", "path", path])) {
            Ok(v) => terms[s(path)] = v,
            Err(f) => return Some(Err(f)),
        }
    }
    let mut keys = vec![];
    for claim in arr(&action["acquire"]) {
        for arg in arr(&claim[3]) {
            match ctx.expr(arg) {
                Ok(v) => keys.push(v),
                Err(f) => return Some(Err(f)),
            }
        }
    }
    let contracts: Vec<_> = approvals.iter().map(|a| &a["contract"]).collect();
    let snap = ctx.snap;
    Some(Ok(json!([
        "material",
        scope,
        contracts,
        terms,
        keys,
        p["operation"],
        snap["tenant"],
        snap["subject"]
    ])))
}
/// Does a condition hold for this proposal, as far as the proposal alone can say?
pub fn holds(e: &V, alias: &str, proposal: &V, exports: &V) -> bool {
    value(e, alias, proposal, exports) == Some(json!(true))
}
/// What an expression comes to if this record is all there is to go by.
pub fn value(e: &V, alias: &str, record: &V, exports: &V) -> Option<V> {
    let mut ctx = Context::new(&V::Null, exports, json!({alias: record}));
    ctx.expr(e).ok()
}
/// The ID of an action's approval: its name, or else its place.
pub fn approval_id(action: &str, i: usize, approval: &V) -> String {
    match approval["name"].as_str() {
        Some(name) => format!("{action}.{name}"),
        None => format!("{action}.approval.{}", i + 1),
    }
}
/// The manifest of the connector that carries out an action.
pub fn manifest<'a>(action: &str, decls: &'a V, exports: &'a V) -> Result<&'a V, String> {
    let (module, local) = action.rsplit_once('.').ok_or("ACTION")?;
    let connector = &decls[s(&decls[format!("{module}.binding.{local}")]["connector"])];
    let found = &exports["connectors"][s(&connector["manifest"]).rsplit('.').next().unwrap()];
    ensure(found.is_object(), "MANIFEST")?;
    Ok(found)
}
/// A misspelled `declined` must not turn a no into a yes.
pub fn check_approvals(approvals: &V, exports: &V) -> Result<(), String> {
    ensure(
        approvals.is_array() || approvals.is_null(),
        "APPROVAL_FIELDS",
    )?;
    let mut ids = BTreeSet::new();
    for a in arr(approvals) {
        let named = a.get("person").is_some();
        if named {
            ensure(
                ["person", "rule", "answerId"]
                    .iter()
                    .all(|key| !s(&a[*key]).trim().is_empty())
                    && ids.insert(s(&a["answerId"])),
                "APPROVAL_IDENTITY",
            )?;
        }
        let fields = if named { 9 } else { 6 };
        ensure(
            obj(a).len() == fields
                && ["role", "issued", "fingerprint"]
                    .iter()
                    .all(|k| a[*k].is_string())
                && ["declined", "revoked", "used"]
                    .iter()
                    .all(|k| a[*k].is_boolean()),
            "APPROVAL_FIELDS",
        )?;
        types::check(&a["issued"], "Instant", exports, &V::Null)?
    }
    Ok(())
}
/// Why a role's answers so far don't approve these terms, or `None` if they do. A
/// no holds even if the terms have changed since. A yes covers only the terms it
/// was given for.
pub fn unapproved(
    snap: &V,
    role: &V,
    fingerprint: &str,
    expires: &V,
) -> Option<(usize, &'static str)> {
    let answers: Vec<&V> = arr(&snap["approvals"])
        .iter()
        .filter(|x| x["role"] == *role && x.get("person").is_none())
        .collect();
    if answers.iter().any(|x| x["declined"] == true) {
        return Some((1, "DECLINED"));
    }
    let usable: Vec<&V> = answers
        .into_iter()
        .filter(|x| {
            s(&x["fingerprint"]) == fingerprint && x["revoked"] != true && x["used"] != true
        })
        .collect();
    if usable.is_empty() {
        return Some((4, "APPROVAL_REQUIRED"));
    }
    let current = |x: &V| {
        s(&x["issued"]) <= s(&snap["cutoff"])
            && millis(&snap["instant"])
                .and_then(|n| Ok(n - millis(&x["issued"])?))
                .is_ok_and(|age| age >= 0 && age < s(expires).parse().unwrap_or(0))
    };
    if usable.iter().any(|x| current(x)) {
        None
    } else {
        Some((4, "APPROVAL_EXPIRED"))
    }
}
/// Identity-aware rules use only answers attested by the host for that rule.
/// An ordinary role answer (including a plan's consent) cannot fill a slot.
pub fn quorum(rule: &V) -> Result<usize, String> {
    let n = s(&rule["quorum"]).parse::<usize>().unwrap_or(0);
    ensure(
        (1..=256).contains(&n)
            && !s(&rule["name"]).is_empty()
            && rule["exclude"].is_array()
            && arr(&rule["exclude"])
                .iter()
                .all(|x| x == "principal" || x == "actor"),
        "APPROVAL_QUORUM",
    )?;
    Ok(n)
}

fn votes(snap: &V, id: &str, rule: &V, terms: &str, dec: &mut Decision) -> Res {
    let needed = quorum(rule)?;
    let principal = &snap["principal"];
    let actor = snap.get("actor").unwrap_or(principal);
    let excluded = arr(&rule["exclude"]);
    let mut people = BTreeMap::new();
    let mut expired = false;
    if snap["trusted"] != true || s(principal).trim().is_empty() || s(actor).trim().is_empty() {
        dec.reason(0, id, "APPROVAL_IDENTITY");
    } else {
        for a in arr(&snap["approvals"]) {
            let who = &a["person"];
            if a["rule"] != id
                || a["role"] != rule["role"]
                || (who == principal && excluded.iter().any(|x| x == "principal"))
                || (who == actor && excluded.iter().any(|x| x == "actor"))
            {
                continue;
            }
            if a["declined"] == true {
                dec.reason(1, id, "DECLINED");
                continue;
            }
            if a["fingerprint"] != terms || a["revoked"] == true || a["used"] == true {
                continue;
            }
            let expires = s(&rule["expires"][2]).parse().unwrap_or(0);
            if s(&a["issued"]) > s(&snap["cutoff"])
                || !millis(&snap["instant"])
                    .and_then(|n| Ok(n - millis(&a["issued"])?))
                    .is_ok_and(|age| age >= 0 && age < expires)
            {
                expired = true;
                continue;
            }
            let answer = s(&a["answerId"]);
            let kept = people.entry(s(who)).or_insert(answer);
            *kept = (*kept).min(answer);
        }
    }
    let remaining = needed.saturating_sub(people.len());
    if remaining > 0 {
        let code = if expired {
            "APPROVAL_EXPIRED"
        } else {
            "APPROVAL_REQUIRED"
        };
        dec.reason(4, id, code);
    }
    let ids: Vec<_> = people.values().take(needed).collect();
    Ok(json!({"remaining":remaining,"answerIds":ids}))
}

/// How bad a verdict is. The lowest rank decides.
pub fn rank(verdict: &str) -> usize {
    VERDICTS.iter().position(|v| *v == verdict).unwrap_or(0)
}
pub fn verdict(rank: usize) -> &'static str {
    VERDICTS[rank]
}
/// Pick the first matching row of a decision table for one state.
fn choose(r: &V) -> Res {
    let program = &r["program"];
    let exports = &r["exports"];
    supported(program, exports)?;
    let id = s(&r["decision"]);
    let d = &program["decls"][id];
    ensure(d["kind"] == "decision", "NAME_UNKNOWN decision")?;
    types::check(&r["instant"], "Instant", exports, &V::Null)?;
    types::check(&r["input"], s(&d["input"][1]), exports, &r["tenant"])?;
    let vars = json!({s(&d["input"][0]): r["input"]});
    let mut ctx = Context::new(&program["decls"], exports, vars);
    ctx.strict_arithmetic = arr(&program["features"])
        .iter()
        .any(|x| x == "strictArithmetic");
    let mut outcome = V::Null;
    let mut rule = V::Null;
    let mut found = V::Null;
    for row in arr(&d["rules"]) {
        match ctx.judge(&row[1]).unwrap_or(Error) {
            False => continue,
            True if d["unique"] == true => {
                ensure(rule.is_null(), "DECISION_OVERLAP")?;
                outcome = row[2].clone();
                rule = row[0].clone();
                continue;
            }
            True => outcome = row[2].clone(),
            // A later row must not win because an earlier one was unreadable.
            f => {
                outcome = V::Null;
                found = json!(f);
            }
        }
        rule = row[0].clone();
        break;
    }
    if rule.is_null() {
        match d["otherwise"].as_array() {
            Some(row) => {
                rule = row[0].clone();
                outcome = row[1].clone();
            }
            None => found = json!(Error),
        }
    }
    Ok(json!({"decision":id,"rule":rule,"outcome":outcome,"finding":found}))
}
/// Every clause this evaluator enforces, by declaration kind.
const CLAUSES: [(&str, &str); 12] = [
    ("goal", "kind input subject require allow budget confirm"),
    ("strategy", "kind goal graph"),
    ("plan", "kind input steps budget approval undo"),
    ("fact", "kind input returns from keys fresh"),
    (
        "claim",
        "kind params scope identity conflicts suppress onUnknown",
    ),
    ("connector", "kind manifest"),
    ("binding", "kind action connector implementation"),
    ("evidence", "kind input observes issuer require"),
    (
        "action",
        "kind input observes effect require approval acquire execution requires confirm",
    ),
    (
        "decision",
        "kind input returns rules otherwise outcomes unique",
    ),
    ("allow", "action alias require prefer budget"),
    (
        "approval",
        "role when bind expires uses mode contract name mention quorum exclude",
    ),
];
const FEATURES: &str = "claims graph graphContracts typedEvidence expressions approvalBinding decisions plans mentions parameters identityApprovals uniqueDecisions restrictions strictArithmetic";
const PROGRAM: &str = "language ir minimum features packages decls graphs parameters";
/// Snapshot fields that affect a decision. A misspelled one is refused, because
/// ignoring `prohibited` would allow what the host meant to stop.
const SNAPSHOT: &str = "request subject tenant history candidates instant cutoff observed trusted principal actor delegation epoch deadline evidence action guardMissing spendCap facts usage coverage remaining receipt issuer approvals closed missingPolicy conflict paused prohibited unentitled ambiguous incomplete exhausted stepLimit vendor query search admission selection";

fn listed(words: &str, word: &str) -> bool {
    words.split_whitespace().any(|w| w == word)
}
fn clauses(id: &str, kind: &str, d: &V) -> Result<(), String> {
    let known = CLAUSES.iter().find(|(k, _)| *k == kind);
    let (_, known) = known.ok_or_else(|| format!("PROGRAM_CLAUSE {id} {kind}"))?;
    for key in obj(d).keys() {
        ensure(
            listed(known, key),
            &format!("PROGRAM_CLAUSE {id} {key} is not supported"),
        )?
    }
    Ok(())
}
/// Refuse a program unless every part of it will be enforced.
pub fn supported(program: &V, exports: &V) -> Result<(), String> {
    for key in ["ir", "language", "minimum"] {
        ensure(
            program[key] == syntax::LANGUAGE,
            &format!(
                "PROGRAM_VERSION {key} {} needs {}, so compile the policy again",
                program[key],
                syntax::LANGUAGE
            ),
        )?
    }
    let features = arr(&program["features"]);
    ensure(
        program["packages"][s(&exports["module"])] == digest(exports)
            && features.iter().all(|f| listed(FEATURES, s(f))),
        "BUNDLE_MISMATCH",
    )?;
    for key in obj(program).keys() {
        ensure(
            listed(PROGRAM, key),
            &format!("PROGRAM_CLAUSE {key} is not supported"),
        )?
    }
    for (id, d) in obj(&program["decls"]) {
        clauses(id, s(&d["kind"]), d)?;
        for a in arr(&d["allow"]) {
            clauses(id, "allow", a)?
        }
        if d["kind"] == "action" {
            for a in arr(&d["approval"]) {
                clauses(id, "approval", a)?;
                if a.get("quorum").is_some() || a.get("exclude").is_some() {
                    ensure(
                        features.iter().any(|x| x == "identityApprovals"),
                        "PROGRAM_FEATURE identityApprovals",
                    )?;
                    quorum(a)?;
                }
            }
        }
        if d.get("unique").is_some() {
            ensure(
                d["unique"] == true && features.iter().any(|x| x == "uniqueDecisions"),
                "PROGRAM_FEATURE uniqueDecisions",
            )?;
        }
        if let Some(age) = d.get("fresh") {
            let sound = s(age).parse::<i64>().is_ok_and(|n| n > 0);
            ensure(sound, &format!("PROGRAM_CLAUSE {id} fresh"))?
        }
    }
    // A feature names what a reader has to understand, so it can't be left out.
    let set = program.get("parameters");
    ensure(
        features.iter().any(|x| x == "parameters") == set.is_some(),
        "PROGRAM_FEATURE the features don't match what the program uses",
    )?;
    set.map_or(Ok(()), params::check)
}
/// The budgets that apply to a decision, with the rule that sets each limit.
fn budgets<'a>(decls: &'a V, allow: usize) -> Result<Vec<(String, &'a str, &'a V)>, String> {
    let (id, goal) = only(decls, "goal")?;
    let mut found = vec![];
    let mut add = |id: &str, owner: &'a V| {
        for (meter, limit) in obj(&owner["budget"]) {
            found.push((format!("{id}.budget.{meter}"), meter.as_str(), limit))
        }
    };
    add(id, goal);
    if let Some(a) = arr(&goal["allow"]).get(allow) {
        add(&format!("{id}.allow.{}", allow + 1), a)
    }
    Ok(found)
}
/// Compare what the objective has used, plus what this action will use, with
/// each declared limit. Usage the host doesn't report is unknown, not zero.
fn spend(
    ctx: &mut Context,
    dec: &mut Decision,
    limits: &[(String, &str, &V)],
    cost: impl Fn(&str) -> Option<V>,
) {
    let snap = ctx.snap;
    for &(ref rule, meter, limit) in limits {
        let ty = s(&limit[0]);
        let Some(used) = snap["usage"].get(meter) else {
            dec.reason(3, rule, "USAGE_UNKNOWN");
            continue;
        };
        let next = cost(meter).and_then(|c| arithmetic::apply("+", used, ty, &c, ty));
        match (next, ctx.expr(limit)) {
            (Some(next), Ok(limit)) => {
                if compare(&next, &limit, ty).map_or(true, Ordering::is_gt) {
                    dec.reason(5, rule, "BUDGET_EXHAUSTED")
                }
            }
            _ => dec.reason(0, rule, "ERROR"),
        }
    }
}
/// The host authenticates both the actor and the current grants. A chain can
/// narrow one principal's rights, never change its tenant or subject.
fn delegated(snap: &V, action: &str, decls: &V) -> bool {
    let Some(actor) = snap.get("actor") else {
        return snap.get("delegation").is_none();
    };
    let mut owner = s(&snap["principal"]);
    if owner.is_empty() || s(actor).is_empty() {
        return false;
    }
    let Some(chain) = snap.get("delegation") else {
        return s(actor) == owner;
    };
    // A grant must cover the subject derived from the actual request. The
    // supplied snapshot subject alone cannot establish that relationship.
    let Ok((_, goal)) = only(decls, "goal") else {
        return false;
    };
    let mut path = s(&goal["subject"]).split('.');
    if path.next() != goal["input"][0].as_str() {
        return false;
    }
    let subject = path.try_fold(&snap["request"], |record, field| record.get(field));
    if subject != snap.get("subject") || snap["subject"]["tenant"] != snap["tenant"] {
        return false;
    }
    if !chain.is_array() || !(1..=8).contains(&arr(chain).len()) {
        return false;
    }
    let mut seen = BTreeSet::from([owner]);
    let mut until = None;
    let mut parent: Option<BTreeSet<&str>> = None;
    for grant in arr(chain) {
        let next = s(&grant["grantee"]);
        let expires = s(&grant["expires"]);
        let actions: BTreeSet<_> = arr(&grant["actions"]).iter().map(s).collect();
        if !grant.is_object()
            || obj(grant).len() != 7
            || grant["grantor"] != owner
            || next.is_empty()
            || !seen.insert(next)
            || grant.get("tenant") != snap.get("tenant")
            || s(&snap["tenant"]).is_empty()
            || grant.get("subject") != snap.get("subject")
            || snap["subject"].is_null()
            || grant["revoked"] != false
            || !types::valid("Instant", &grant["expires"])
            || expires <= s(&snap["instant"])
            || until.is_some_and(|t| expires > t)
            || !actions.contains(action)
            || actions.len() != arr(&grant["actions"]).len()
            || actions.iter().any(|id| decls[*id]["kind"] != "action")
            || parent.as_ref().is_some_and(|p| !actions.is_subset(p))
        {
            return false;
        }
        parent = Some(actions);
        until = Some(expires);
        owner = next;
    }
    owner == s(actor)
}

fn decide(r: &V) -> Res {
    let program = &r["program"];
    let decls = &program["decls"];
    let exports = &r["exports"];
    let snap = &r["snapshot"];
    supported(program, exports)?;
    for key in obj(snap).keys() {
        ensure(listed(SNAPSHOT, key), &format!("SNAPSHOT_FIELD {key}"))?
    }
    check_approvals(&snap["approvals"], exports)?;
    // Instants compare as text below, so another spelling could miss a deadline.
    for key in ["instant", "cutoff", "deadline"] {
        types::check(&snap[key], "Instant", exports, &V::Null)?
    }
    for (key, ty) in [("observed", "Instant"), ("spendCap", "USD")] {
        if let Some(v) = snap.get(key) {
            types::check(v, ty, exports, &V::Null)?
        }
    }
    if let Some(usage) = snap.get("usage") {
        ensure(usage.is_object(), "USAGE")?;
        for (meter, used) in obj(usage) {
            types::check_usage(meter, used)?
        }
    }
    let (_, goal) = only(decls, "goal")?;
    let (action_id, action) = if let Some(key) = snap.get("action") {
        obj(decls)
            .iter()
            .find(|(id, d)| d["kind"] == "action" && key == *id)
            .ok_or("NOT_ALLOWED")?
    } else {
        only(decls, "action")?
    };
    // The host checks these too. Rechecking keeps a value the types refuse out
    // of a decision, whichever client sent it.
    for (value, ty) in [
        (&snap["request"], s(&goal["input"][1])),
        (&snap["history"], "History"),
        (&snap["receipt"], s(&action["observes"][1])),
    ] {
        if !value.is_null() {
            types::check(value, ty, exports, &snap["tenant"])?
        }
    }
    for candidate in arr(&snap["candidates"]) {
        types::check(candidate, s(&action["input"][1]), exports, &snap["tenant"])?
    }
    for (id, d) in obj(decls).iter().filter(|(_, d)| d["kind"] == "fact") {
        for seen in observations(snap, id) {
            check_observation(id, d, seen, exports, &snap["tenant"])?
        }
    }
    let manifest = manifest(action_id, decls, exports)?;
    let position = arr(&goal["allow"])
        .iter()
        .position(|a| a["action"] == *action_id)
        .ok_or("NOT_ALLOWED")?;
    let allow = &goal["allow"][position];
    let global = json!({"history":snap["history"],"subject":snap["subject"],"context":{"tenant":snap["tenant"],"businessInstant":snap["instant"],"knowledgeCutoff":snap["cutoff"]}});
    // The names a block can read. Two blocks may use one name for different things.
    let names = |given: &[(&V, &V)]| {
        let mut vars = global.clone();
        for (name, value) in given {
            vars[s(name)] = (*value).clone()
        }
        vars
    };
    let asked = (&goal["input"][0], &snap["request"]);
    let mut ctx = Context {
        snap,
        proposes: s(&action["input"][1]),
        steps: snap["stepLimit"].as_u64().unwrap_or(4096).min(4096) as usize,
        verifying: r["op"] == "verify",
        strict_arithmetic: arr(&program["features"])
            .iter()
            .any(|x| x == "strictArithmetic"),
        ..Context::new(decls, exports, names(&[asked]))
    };
    let mut dec = Decision::default();
    if r["op"] != "verify" && !delegated(snap, action_id, decls) {
        dec.reason(1, "delegation.scope", "NO_AUTHORITY");
        return Ok(json!({"decision":dec.finish(&json!({})), "selected":null,
            "operation":null, "fingerprint":"", "approvalRequired":false, "evidence":[] }));
    }
    for (k, priority, code) in [
        ("missingPolicy", 0, "POLICY_MISSING"),
        ("conflict", 0, "CONFLICTED"),
        ("paused", 0, "PAUSED"),
        ("guardMissing", 0, "GUARANTEE_MISSING"),
        ("prohibited", 1, "PROHIBITED"),
        ("unentitled", 1, "NO_AUTHORITY"),
        ("ambiguous", 2, "AMBIGUOUS"),
        ("incomplete", 0, "INCOMPLETE_COVERAGE"),
        ("exhausted", 5, "BUDGET_EXHAUSTED"),
    ] {
        if snap[k] == true {
            dec.reason(priority, &format!("platform.{k}"), code)
        }
    }
    if let Some(query) = snap.get("coverage") {
        let covered = if query["instant"] == snap["instant"]
            && query["cutoff"] == snap["cutoff"]
            && query["tenant"] == snap["tenant"]
            && query["subject"] == snap["subject"]
            && query["scope"] == "intent"
            && exports["issuers"].get(s(&query["issuer"])).is_some()
        {
            finding(fact(query))
        } else {
            Error
        };
        dec.check("platform.coverage", covered, snap, &snap["evidence"]);
    }
    if snap["request"].is_null() || snap["subject"].is_null() {
        dec.reason(2, "platform.subject", "SUBJECT_REQUIRED")
    }
    if s(&snap["instant"]) >= s(&snap["deadline"]) && r["op"] != "verify" {
        dec.reason(1, "platform.deadline", "EXPIRED")
    }
    ctx.checks(&mut dec, &goal["require"]);
    if let Some(amounts) = snap.get("remaining") {
        let costs = manifest;
        for (meter, value) in obj(amounts) {
            let required = if meter == "reads" {
                s(&costs["verificationReads"])
            } else {
                s(&costs["costs"][meter])
            };
            let min = required.parse::<u64>().map_err(|_| "UNIT")?;
            if s(value).parse::<u64>().map_err(|_| "COUNT")? < min {
                dec.reason(5, &format!("tenant.budget.{meter}"), "BUDGET_EXHAUSTED");
            }
        }
    }
    if snap["search"] == true {
        // A search has no proposal, so it can't stand in for the action's own decision.
        let mut judged = false;
        for a in arr(&goal["allow"]) {
            if let Some(query) = snap.get("query")
                && !arr(&a["require"]).is_empty()
                && a["action"] != *action_id
            {
                ctx.vars = names(&[asked, (&a["alias"], query)]);
                ctx.checks(&mut dec, &a["require"]);
                judged = true;
            }
        }
        if !judged {
            dec.reason(0, action_id, "SEARCH_UNCHECKED")
        }
        // A search has no candidate, so only the objective's own limits apply.
        ctx.vars = names(&[asked]);
        let limits = budgets(decls, usize::MAX)?;
        spend(&mut ctx, &mut dec, &limits, |m| {
            Some(json!(if matches!(m, "reads" | "steps") {
                "1"
            } else {
                "0"
            }))
        });
        if ctx.aborted {
            dec.reason(0, "platform.engine", "EVALUATION_ABORTED")
        }
        return Ok(
            json!({"decision":dec.finish(&json!({"reads":"1","steps":"1"})),"selected":null,"evidence":snap["evidence"]}),
        );
    }
    let amount = |meter: &str| manifest["amounts"][meter].as_str();
    let limits = budgets(decls, position)?;
    let writes = arr(&action["effect"]).iter().any(|e| e == "write");
    // Preserve the selected offer in historical refusals. An assessment
    // cannot offer any choice once a tenant or platform budget is exhausted.
    let exhausted = r["op"] == "assess" && dec.reasons.iter().any(|r| r.3 == "BUDGET_EXHAUSTED");
    let mut candidates = Vec::new();
    let mut rejected = vec![];
    // Report the facts behind the chosen candidate, or behind every refusal.
    let shared = std::mem::take(&mut ctx.sights);
    let mut refused = shared.clone();
    let mut faulty = refused.values().any(Sight::faulty);
    for (index, candidate) in arr(&snap["candidates"]).iter().enumerate() {
        ctx.sights = shared.clone();
        ctx.candidate = candidate.clone();
        let mut test = Decision::default();
        ctx.vars = names(&[(&action["input"][0], candidate)]);
        ctx.checks(&mut test, &action["require"]);
        ctx.vars = names(&[asked, (&allow["alias"], candidate)]);
        ctx.checks(&mut test, &allow["require"]);
        if let Some(cap) = snap.get("spendCap")
            && compare(&candidate[amount("spend").unwrap_or("total")], cap, "USD")
                .map_or(true, |x| x.is_gt())
        {
            test.reason(1, "principal.spendCap", "LIMIT_EXCEEDED");
        }
        // Only rank offers the remaining budget can cover. Verification checks
        // a past effect, so never charge the same operation a second time.
        if !ctx.verifying && test.reasons.is_empty() {
            spend(&mut ctx, &mut test, &limits, |m| {
                if let Some(field) = amount(m) {
                    return candidate.get(field).cloned();
                }
                let fixed = if m == "reads" {
                    &manifest["verificationReads"]
                } else {
                    &manifest["costs"][m]
                };
                let least = if m == "writes" && writes { "1" } else { "0" };
                Some(json!(fixed.as_str().unwrap_or(least)))
            });
        }
        let mut prefs: Vec<bool> = vec![];
        if test.reasons.is_empty() {
            for p in arr(&allow["prefer"]) {
                match ctx.judge(&p[1]) {
                    Ok(f) => prefs.push(f == True),
                    Err(code) => ctx.stop(&mut test, s(&p[0]), code),
                }
            }
        }
        let sights = std::mem::take(&mut ctx.sights);
        faulty |= sights.values().any(Sight::faulty);
        if !exhausted && test.reasons.is_empty() {
            candidates.push((prefs, candidate, test, sights, index));
        } else {
            rejected.push(test);
            gather(&mut refused, sights)
        }
    }
    // Another candidate can't make up for a source that has to be looked into.
    if faulty {
        candidates.clear()
    }
    let order = obj(&exports["outcomes"]).values().next();
    let order = order.map_or(&V::Null, |o| &o["order"]);
    candidates.sort_by(|(a, x, ..), (b, y, ..)| {
        b.cmp(a).then_with(|| {
            for field in arr(order) {
                let key = s(field);
                let cmp = compare(
                    &x[key],
                    &y[key],
                    s(&exports["records"][s(&action["input"][1])][key]),
                )
                .unwrap_or(Ordering::Equal);
                if !cmp.is_eq() {
                    return cmp;
                }
            }
            x.to_string().cmp(&y.to_string())
        })
    });
    let mut selected = V::Null;
    let mut fingerprint = String::new();
    let mut costs = json!({});
    let mut required = false;
    let mut mentions: Vec<V> = vec![];
    let mut reviewers = json!({});
    // Keep positions, never proposal values, in the advisory ranking.
    let ranking = (r["op"] == "assess").then(|| {
        candidates
            .iter()
            .map(|(prefs, _, _, _, index)| json!({"index": index, "preferences": prefs}))
            .collect::<Vec<_>>()
    });
    if let Some((_, p, test, sights, _)) = candidates.into_iter().next() {
        ctx.sights = sights;
        selected = p.clone();
        dec.proofs.extend(test.proofs);
        ctx.candidate = p.clone();
        let proposed = (&action["input"][0], p);
        ctx.vars = names(&[proposed]);
        let operation = operation_id(program, snap, p);
        let limits = [
            &snap["principal"],
            &snap["epoch"],
            &snap["spendCap"],
            &snap["deadline"],
        ];
        fingerprint = match covered(&mut ctx, program, (action_id, action), p) {
            None => digest(&json!([
                digest(program),
                operation,
                p,
                limits[0],
                limits[1],
                limits[2],
                limits[3]
            ])),
            Some(Ok(terms)) => digest(&json!([terms, limits])),
            Some(Err(f)) => {
                dec.check(action_id, f, snap, &snap["evidence"]);
                String::new()
            }
        };
        if let Some(chain) = snap.get("delegation")
            && !fingerprint.is_empty()
        {
            // A single chain may cover several actions with the same input.
            fingerprint = digest(&json!([fingerprint, "delegation", action_id, chain]));
        }
        if arr(&action["approval"])
            .iter()
            .any(|a| a.get("quorum").is_some())
            && !fingerprint.is_empty()
        {
            fingerprint = digest(&json!([
                fingerprint,
                action_id,
                snap["tenant"],
                snap["subject"],
                snap["actor"]
            ]));
        }
        // A yes covers what the person was told, so another warning needs another yes.
        // Only an approval that is asked for tells anybody anything.
        let mentioning = arr(&action["approval"])
            .iter()
            .any(|a| !arr(&a["mention"]).is_empty());
        let mut asks = vec![];
        if mentioning || r["op"] != "verify" {
            for (i, a) in arr(&action["approval"]).iter().enumerate() {
                let asked = ctx.judge(&a["when"]);
                let mut told = vec![];
                if asked == Ok(True) {
                    for m in arr(&a["mention"]) {
                        told.push((s(&m[0]), ctx.judge(&m[1])))
                    }
                }
                asks.push((approval_id(action_id, i, a), a, asked, told));
            }
        }
        if mentioning && !fingerprint.is_empty() {
            let said = asks.iter().flat_map(|x| &x.3).filter(|m| m.1 == Ok(True));
            let said: Vec<&str> = said.map(|m| m.0).collect();
            fingerprint = digest(&json!([fingerprint, "mentions", said]));
        }
        if r["op"] == "verify" {
            // Every proof the action or the goal names has to hold.
            let named = |rules: &V, id: &str| {
                let mut found = false;
                compiler::visit(rules, &mut |e| found |= e[1] == "call" && e[2] == id);
                found
            };
            let proofs: Vec<_> = obj(decls)
                .iter()
                .filter(|(id, d)| {
                    d["kind"] == "evidence"
                        && (named(&action["confirm"], id) || named(&goal["confirm"], id))
                })
                .collect();
            ensure(!proofs.is_empty(), "PROOF_PATH")?;
            ctx.verifying = false;
            let record = &snap["receipt"];
            let mut supplied = true;
            for (id, evidence) in &proofs {
                if record.is_null()
                    || snap["issuer"] != evidence["issuer"]
                    || record["operation"] != operation
                    || snap["trusted"] != true
                    || s(&snap["observed"]) > s(&snap["cutoff"])
                    || s(&snap["observed"]) > s(&snap["instant"])
                    || s(&snap["observed"]) >= s(&snap["deadline"])
                    || !arr(&snap["evidence"]).contains(&json!(digest(record)))
                    || millis(&snap["instant"])
                        .and_then(|now| Ok(now - millis(&snap["observed"])?))
                        .map_or(true, |age| age >= 300_000)
                {
                    supplied = false;
                    dec.reason(
                        3,
                        id,
                        if snap["closed"] == true {
                            "DEFICIENCY"
                        } else {
                            "PROOF_REQUIRED"
                        },
                    );
                    continue;
                }
                ctx.vars = names(&[
                    (&evidence["input"][0], p),
                    (&evidence["observes"][0], record),
                ]);
                ctx.checks(&mut dec, &evidence["require"]);
            }
            if supplied {
                let proof_passed = dec.reasons.is_empty();
                ctx.confirmed = Some(proof_passed);
                ctx.vars = names(&[proposed, (&action["observes"][0], record)]);
                ctx.checks(&mut dec, &action["confirm"]);
                ctx.vars = names(&[asked]);
                ctx.vars["history"]["verified"] = json!(proof_passed);
                ctx.checks(&mut dec, &goal["confirm"]);
            }
        } else {
            for claim in arr(&action["acquire"]) {
                let keys = json!(["?", "list", claim[3]]);
                ctx.fault = None;
                match ctx.expr(&keys) {
                    _ if ctx.fault.is_some() => {
                        ctx.stop(&mut dec, s(&claim[2]), ctx.fault.unwrap_or("ERROR"))
                    }
                    Ok(values) => {
                        dec.claims
                            .insert(digest(&json!([claim[2], snap["tenant"], values])));
                    }
                    Err(f) => dec.check(s(&claim[2]), f, snap, &snap["evidence"]),
                }
            }
            for (id, a, trigger, told) in asks {
                match trigger {
                    Ok(False) => continue,
                    Ok(True) => (),
                    Ok(f) => {
                        dec.check(&id, f, snap, &snap["evidence"]);
                        continue;
                    }
                    Err(code) => {
                        ctx.stop(&mut dec, &id, code);
                        continue;
                    }
                }
                required = true;
                dec.prove(&id, True, snap, &snap["evidence"]);
                dec.approvals.insert(id.clone());
                for (rule, found) in told {
                    match found {
                        Ok(True) => mentions.push(json!([id, rule])),
                        Ok(False) => (),
                        // Nobody is asked before it is clear what to tell them.
                        Ok(f) => dec.check(rule, f, snap, &snap["evidence"]),
                        Err(code) => ctx.stop(&mut dec, rule, code),
                    }
                }
                if a.get("quorum").is_some() {
                    reviewers[&id] = votes(snap, &id, a, &fingerprint, &mut dec)?;
                } else if let Some((priority, code)) =
                    unapproved(snap, &a["role"], &fingerprint, &a["expires"][2])
                {
                    dec.reason(priority, &id, code)
                }
            }
            if let Some(c) = manifest.get("costs") {
                costs = c.clone()
            }
        }
    } else {
        ctx.sights = refused;
        if arr(&snap["candidates"]).is_empty() {
            dec.reason(3, action_id, "NO_CANDIDATE")
        }
        for test in rejected {
            dec.reasons.extend(test.reasons);
            dec.proofs.extend(test.proofs)
        }
    }
    if ctx.aborted {
        dec.reason(0, "platform.engine", "EVALUATION_ABORTED")
    }
    let operation = operation_id(program, snap, &selected);
    let mut out = json!({"decision":dec.finish(&costs),"selected":selected,"operation":operation,"fingerprint":fingerprint,"approvalRequired":required,"evidence":snap["evidence"]});
    if !obj(&reviewers).is_empty() {
        out["reviewers"] = reviewers;
    }
    if let Some(ranking) = ranking {
        out["ranking"] = json!(ranking);
        out["tieBreak"] = order.clone();
    }
    if !mentions.is_empty() {
        out["mentions"] = json!(mentions);
    }
    if !ctx.sights.is_empty() {
        let now = millis(&snap["instant"]).map_err(|_| "INSTANT")?;
        let facts: Vec<_> = ctx
            .sights
            .iter()
            .map(|((n, _), x)| x.report(n, now))
            .map(|mut x| {
                // Nothing is worth looking up again before the fault is looked into.
                if x["action"] != "INVESTIGATE" && ctx.sights.values().any(Sight::faulty) {
                    x["action"] = V::Null
                }
                x
            })
            .collect();
        out["facts"] = json!(facts);
    }
    Ok(out)
}

pub fn run(r: &V) -> Res {
    match s(&r["op"]) {
        "authorize" | "evaluate" | "verify" | "assess" => decide(r),
        "checkDelegation" => {
            let snap = &r["snapshot"];
            let decls = &r["program"]["decls"];
            let action = s(&snap["action"]);
            let (_, goal) = only(decls, "goal")?;
            let authorized = types::valid("Instant", &snap["instant"])
                && types::check(
                    &snap["request"],
                    s(&goal["input"][1]),
                    &r["exports"],
                    &snap["tenant"],
                )
                .is_ok()
                && decls[action]["kind"] == "action"
                && snap.get("delegation").is_some()
                && delegated(snap, action, decls);
            Ok(json!({"authorized":authorized}))
        }
        "resolve" => {
            let mut matches = BTreeSet::new();
            for a in arr(&r["catalog"]) {
                if a["tenant"] == r["tenant"]
                    && a["authorized"] == true
                    && a["name"] == r["mention"]
                {
                    matches.insert(s(&a["id"]));
                }
            }
            Ok(
                json!({"ids":matches,"verdict":if r["complete"]!=true{"BLOCKED"}else if matches.len()==1{"ALLOW"}else{"NEEDS_CLARIFICATION"}}),
            )
        }
        "decide" => choose(r),
        "fact" => match fact(r) {
            Ok(v) => Ok(json!({"finding":if v==false{False}else{True},"value":v})),
            Err(f) => Ok(json!({"finding":f})),
        },
        "truth" => {
            let mut table = vec![];
            for a in [True, False, Unknown, Stale, Conflicted, Error] {
                for b in [True, False, Unknown, Stale, Conflicted, Error] {
                    table.push(json!({"a":a,"b":b,"and":a.combine(b,true),"or":a.combine(b,false),"not":a.neg()}))
                }
            }
            Ok(json!({"table":table}))
        }
        _ => Err("UNKNOWN_OPERATION".into()),
    }
}
