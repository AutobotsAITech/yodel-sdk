use crate::*;
use bigdecimal::BigDecimal;
use serde::{Deserialize, Serialize};
use std::cmp::Ordering;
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
const VERDICTS: [&str; 7] = [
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
    fn check(&mut self, id: &str, f: Finding, snap: &V, evidence: &V) {
        self.proofs.insert(digest(&json!([
            id,
            f,
            evidence,
            snap["instant"],
            snap["cutoff"]
        ])));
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
fn compare(a: &V, b: &V, ty: &str) -> Result<Ordering, Finding> {
    if matches!(ty, "Int64" | "Decimal" | "USD" | "Duration") {
        let num = |x: &V| BigDecimal::from_str(s(x)).map_err(|_| Error);
        Ok(num(a)?.cmp(&num(b)?))
    } else {
        Ok(s(a).cmp(s(b)))
    }
}

fn millis(v: &V) -> Result<i64, Finding> {
    chrono::DateTime::parse_from_rfc3339(s(v))
        .map(|x| x.timestamp_millis())
        .map_err(|_| Error)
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
    steps: usize,
    aborted: bool,
}
impl Context<'_> {
    fn expr(&mut self, e: &V) -> Eval {
        if self.steps == 0 {
            self.aborted = true;
            return Err(Error);
        }
        self.steps -= 1;
        let op = s(&e[1]);
        let name = s(&e[2]);
        match op {
            "lit" => Ok(e[2].clone()),
            "path" => {
                let mut value = &self.vars;
                for p in name.split('.') {
                    value = value.get(p).ok_or(Unknown)?
                }
                Ok(value.clone())
            }
            "const" => {
                let key = name.rsplit('.').next().unwrap();
                Ok(self.exports["constants"][key]
                    .get(1)
                    .cloned()
                    .unwrap_or(json!(key)))
            }
            "list" => Ok(V::Array(
                arr(&e[2])
                    .iter()
                    .map(|x| self.expr(x))
                    .collect::<Result<_, _>>()?,
            )),
            "not" => finding(self.expr(&e[2])).neg().value(),
            "and" | "or" => {
                let a = finding(self.expr(&e[2]));
                let b = finding(self.expr(&e[3]));
                a.combine(b, op == "and").value()
            }
            "call" => {
                let args: Vec<_> = arr(&e[3]).iter().map(|x| self.expr(x)).collect();
                if name == "builtin.known" {
                    return Ok(json!(args[0].is_ok()));
                }
                if let Some(err) = args.iter().filter_map(|x| x.as_ref().err()).max() {
                    return Err(*err);
                }
                let args: Vec<V> = args.into_iter().collect::<Result<_, _>>()?;
                if self.decls[name]["kind"] == "evidence" {
                    return self.vars.get("confirmation").cloned().ok_or(Unknown);
                }
                if self.decls[name]["kind"] == "fact" {
                    let current = self.snap.get("current").ok_or(Unknown)?;
                    if let Some(rows) = current.as_array() {
                        return rows
                            .iter()
                            .find(|p| **p == self.vars["candidate"])
                            .cloned()
                            .ok_or(Unknown);
                    }
                    return Ok(current.clone());
                }
                let function = &self.exports["functions"][name.rsplit('.').next().unwrap()];
                if let Some(tests) = function["behavior"]["all"].as_array() {
                    let operand = |v: &V| -> Eval {
                        if v.is_boolean() {
                            return Ok(v.clone());
                        }
                        let mut path = s(v).split('.');
                        let root = path.next().ok_or(Error)?;
                        let mut val = if root == "history" {
                            &self.vars["history"]
                        } else {
                            let i = root
                                .strip_prefix("arg")
                                .and_then(|k| k.parse::<usize>().ok())
                                .ok_or(Error)?;
                            args.get(i).ok_or(Error)?
                        };
                        for field in path {
                            val = val.get(field).ok_or(Unknown)?;
                        }
                        Ok(val.clone())
                    };
                    for test in tests {
                        if operand(&test[0])? != operand(&test[1])? {
                            return Ok(json!(false));
                        }
                    }
                    return Ok(json!(true));
                }
                let first = args.first().unwrap_or(&V::Null);
                let second = args.get(1).unwrap_or(&V::Null);
                let snap = self.snap;
                match name {
                    "builtin.present" => Ok(json!(!first.is_null())),
                    "builtin.value" => {
                        if first.is_null() {
                            Err(Unknown)
                        } else {
                            Ok(first.clone())
                        }
                    }
                    "builtin.complete" => first
                        .get("complete")
                        .or(first.get("scopeComplete"))
                        .cloned()
                        .ok_or(Unknown),
                    "builtin.verified" => Ok(json!(snap["trusted"] == true)),
                    "builtin.fresh" => {
                        let age = millis(&snap["instant"])? - millis(&snap["observed"])?;
                        if age < 0
                            || millis(&snap["observed"])? > millis(&snap["cutoff"])?
                            || snap["trusted"] != true
                        {
                            return Err(Unknown);
                        }
                        if age >= s(second).parse::<i64>().map_err(|_| Error)? {
                            return Err(Stale);
                        }
                        Ok(json!(
                            first == &snap["current"] || arr(&snap["current"]).contains(first)
                        ))
                    }
                    _ => primitives::predicate(name, &args, snap)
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
    fn checks(&mut self, decision: &mut Decision, rules: &V) {
        for rule in arr(rules) {
            let f = finding(self.expr(&rule[1]));
            decision.check(s(&rule[0]), f, self.snap, &self.snap["evidence"])
        }
    }
}
fn named<'a>(decls: &'a V, kind: &str) -> Result<(&'a String, &'a V), String> {
    obj(decls)
        .iter()
        .find(|(_, d)| d["kind"] == kind)
        .ok_or_else(|| format!("MISSING {kind}"))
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
fn decide(r: &V) -> Res {
    let program = &r["program"];
    let decls = &program["decls"];
    let exports = &r["exports"];
    let snap = &r["snapshot"];
    let (_, goal) = named(decls, "goal")?;
    let (action_id, action) = if let Some(key) = snap.get("action") {
        obj(decls)
            .iter()
            .find(|(id, d)| d["kind"] == "action" && key == *id)
            .ok_or("NOT_ALLOWED")?
    } else {
        named(decls, "action")?
    };
    let (module, local) = action_id.rsplit_once('.').ok_or("ACTION")?;
    let connector = &decls[s(&decls[format!("{module}.binding.{local}")]["connector"])];
    let manifest = &exports["connectors"][s(&connector["manifest"]).rsplit('.').next().unwrap()];
    ensure(manifest.is_object(), "MANIFEST")?;
    let allow = arr(&goal["allow"])
        .iter()
        .find(|a| a["action"] == *action_id)
        .ok_or("NOT_ALLOWED")?;
    ensure(
        program["ir"] == "1.0" && program["packages"][s(&exports["module"])] == digest(exports),
        "BUNDLE_MISMATCH",
    )?;
    let mut ctx = Context {
        snap,
        decls,
        exports,
        vars: json!({"history":snap["history"],"subject":snap["subject"],"input":snap["request"],"context":{"tenant":snap["tenant"],"businessInstant":snap["instant"],"knowledgeCutoff":snap["cutoff"]}}),
        steps: snap["stepLimit"].as_u64().unwrap_or(4096).min(4096) as usize,
        aborted: false,
    };
    ctx.vars[s(&goal["input"][0])] = snap["request"].clone();
    let mut dec = Decision::default();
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
    for owner in std::iter::once(goal).chain(arr(&goal["apply"]).iter().map(|p| &decls[s(p)])) {
        if arr(&owner["prohibit"]).contains(&json!(action_id)) {
            dec.reason(1, action_id, "PROHIBITED")
        }
        ctx.checks(&mut dec, &owner["invariant"]);
        ctx.checks(&mut dec, &owner["require"]);
    }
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
        for a in arr(&goal["allow"]) {
            if let Some(query) = snap.get("query")
                && !arr(&a["require"]).is_empty()
                && a["action"] != *action_id
            {
                ctx.vars[s(&a["alias"])] = query.clone();
                ctx.checks(&mut dec, &a["require"]);
            }
        }
        if ctx.aborted {
            dec.reason(0, "platform.engine", "EVALUATION_ABORTED")
        }
        return Ok(
            json!({"decision":dec.finish(&json!({"reads":"1","steps":"1"})),"selected":null,"evidence":snap["evidence"]}),
        );
    }
    let mut candidates = Vec::new();
    let mut rejected = vec![];
    for owner in arr(&goal["apply"]).iter().map(|p| &decls[s(p)]) {
        if let Ok(limit) = s(&owner["budget"]["candidateChecks"][2]).parse::<usize>()
            && arr(&snap["candidates"]).len() > limit
        {
            dec.reason(0, "platform.interpretation", "INCOMPLETE_COVERAGE")
        }
    }
    for candidate in arr(&snap["candidates"]) {
        ctx.vars[s(&allow["alias"])] = candidate.clone();
        let mut test = Decision::default();
        ctx.checks(&mut test, &allow["require"]);
        if let Some(cap) = snap.get("spendCap")
            && compare(&candidate["total"], cap, "USD").map_or(true, |x| x.is_gt())
        {
            test.reason(1, "principal.spendCap", "LIMIT_EXCEEDED");
        }
        if !test.reasons.is_empty() {
            rejected.push(test);
            continue;
        }
        let prefs: Vec<bool> = arr(&allow["prefer"])
            .iter()
            .map(|p| finding(ctx.expr(&p[1])) == True)
            .collect();
        candidates.push((prefs, candidate, test));
    }
    let order = &obj(&exports["outcomes"]).values().next().ok_or("OUTCOME")?["order"];
    candidates.sort_by(|(a, x, _), (b, y, _)| {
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
    if let Some((_, p, test)) = candidates.into_iter().next() {
        selected = p.clone();
        dec.proofs.extend(test.proofs);
        ctx.vars[s(&action["input"][0])] = p.clone();
        ctx.vars["candidate"] = p.clone();
        let operation = operation_id(program, snap, p);
        fingerprint = digest(&json!([
            digest(program),
            operation,
            p,
            snap["principal"],
            snap["epoch"],
            snap["spendCap"],
            snap["deadline"]
        ]));
        if r["op"] == "verify" {
            let (id, evidence) = obj(decls)
                .iter()
                .find(|(id, d)| {
                    d["kind"] == "evidence"
                        && arr(&action["confirm"])
                            .iter()
                            .any(|r| r[1][1] == "call" && r[1][2] == **id)
                })
                .ok_or("PROOF_PATH")?;
            let record = &snap["receipt"];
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
                dec.reason(
                    3,
                    id,
                    if snap["closed"] == true {
                        "DEFICIENCY"
                    } else {
                        "PROOF_REQUIRED"
                    },
                )
            } else {
                ctx.vars[s(&evidence["input"][0])] = p.clone();
                ctx.vars[s(&evidence["observes"][0])] = record.clone();
                ctx.checks(&mut dec, &evidence["require"]);
                ctx.checks(&mut dec, &evidence["confirm"]);
                let proof_passed = dec.reasons.is_empty();
                if let Some(predicates) = ctx.vars.as_object_mut() {
                    predicates.insert("confirmation".into(), json!(proof_passed));
                }
                ctx.vars["history"]["verified"] = json!(proof_passed);
                ctx.checks(&mut dec, &action["confirm"]);
                ctx.checks(&mut dec, &goal["confirm"]);
            }
        } else {
            ctx.checks(&mut dec, &action["require"]);
            for claim in arr(&action["acquire"]) {
                let keys: Result<Vec<_>, _> =
                    arr(&claim[3]).iter().map(|arg| ctx.expr(arg)).collect();
                match keys {
                    Ok(values) => {
                        dec.claims
                            .insert(digest(&json!([claim[2], snap["tenant"], values])));
                    }
                    Err(f) => dec.check(s(&claim[2]), f, snap, &snap["evidence"]),
                }
            }
            let mut roles = BTreeMap::new();
            for policy in arr(&goal["apply"]) {
                for a in arr(&decls[s(policy)]["approval"]) {
                    if a[0] == *action_id {
                        let trigger = finding(ctx.expr(&a[2]));
                        roles
                            .entry(s(&a[1]))
                            .and_modify(|v: &mut Finding| *v = v.combine(trigger, false))
                            .or_insert(trigger);
                    }
                }
            }
            for (i, a) in arr(&action["approval"]).iter().enumerate() {
                let id = format!("{action_id}.approval.{}", i + 1);
                let trigger = finding(ctx.expr(&a["when"]))
                    .combine(roles.remove(s(&a["role"])).unwrap_or(False), false);
                if trigger == True {
                    required = true;
                    dec.proofs.insert(digest(&json!([
                        id,
                        trigger,
                        snap["evidence"],
                        snap["instant"],
                        snap["cutoff"]
                    ])));
                    dec.approvals.insert(id.clone());
                    let approval = &snap["approval"];
                    if approval["declined"] == true {
                        dec.reason(1, &id, "DECLINED")
                    } else if approval["fingerprint"] != fingerprint
                        || approval["role"] != a["role"]
                        || approval["revoked"] == true
                        || approval["used"] == true
                    {
                        dec.reason(4, &id, "APPROVAL_REQUIRED")
                    } else if s(&approval["issued"]) > s(&snap["cutoff"])
                        || millis(&snap["instant"])
                            .and_then(|n| Ok(n - millis(&approval["issued"])?))
                            .map_or(true, |age| {
                                age < 0 || age >= s(&a["expires"][2]).parse().unwrap_or(0)
                            })
                    {
                        dec.reason(4, &id, "APPROVAL_EXPIRED")
                    }
                } else if trigger != False {
                    dec.check(&id, trigger, snap, &snap["evidence"])
                }
            }
            for (role, f) in roles {
                if f == True {
                    dec.reason(4, role, "APPROVAL_REQUIRED")
                } else if f != False {
                    dec.check(role, f, snap, &snap["evidence"])
                }
            }
            if let Some(c) = manifest.get("costs") {
                costs = c.clone()
            }
        }
    } else if rejected.is_empty() {
        dec.reason(3, action_id, "NO_CANDIDATE")
    } else {
        for test in rejected {
            dec.reasons.extend(test.reasons);
            dec.proofs.extend(test.proofs)
        }
    }
    if ctx.aborted {
        dec.reason(0, "platform.engine", "EVALUATION_ABORTED")
    }
    let operation = operation_id(program, snap, &selected);
    Ok(
        json!({"decision":dec.finish(&costs),"selected":selected,"operation":operation,"fingerprint":fingerprint,"approvalRequired":required,"evidence":snap["evidence"]}),
    )
}

pub fn run(r: &V) -> Res {
    match s(&r["op"]) {
        "authorize" | "evaluate" | "verify" => decide(r),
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
