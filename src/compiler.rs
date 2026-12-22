use crate::*;
use std::sync::LazyLock;
type Scope = BTreeMap<String, String>;
type Deps = BTreeMap<(String, String), BTreeSet<String>>;
static PRIMITIVES: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("primitive_dependencies.json")).unwrap());

/// Standard functions as name, group and description. `fact` names cannot be
/// redefined. A package may define its own function with a `value` name.
pub const BUILTINS: [(&str, &str, &str); 15] = [
    (
        "known",
        "fact",
        "Bool, whether the argument can be evaluated",
    ),
    ("present", "fact", "Bool, whether an Optional holds a value"),
    ("value", "fact", "The value inside an Optional"),
    (
        "fresh",
        "fact",
        "Bool, whether a fact is younger than a Duration",
    ),
    (
        "verified",
        "fact",
        "Bool, whether the host trusts the snapshot",
    ),
    (
        "complete",
        "fact",
        "Bool, whether a record is marked complete",
    ),
    ("min", "value", "The smaller of two values"),
    ("max", "value", "The larger of two values"),
    ("abs", "value", "The magnitude of a number"),
    (
        "round",
        "value",
        "Round to a number of places, half to even",
    ),
    ("size", "value", "Int64, the length of a List"),
    ("any", "collection", "Bool, any(x in list, test)"),
    ("all", "collection", "Bool, all(x in list, test)"),
    ("count", "collection", "Int64, count(x in list, test)"),
    ("sum", "collection", "Total of sum(x in list, amount)"),
];
fn builtin(name: &str, group: &str) -> bool {
    BUILTINS.iter().any(|(n, g, _)| *n == name && *g == group)
}

fn set(v: &mut V) -> Result<(), String> {
    let a = v.as_array_mut().ok_or("SET")?;
    a.sort_by_cached_key(|x| x.to_string());
    ensure(!a.windows(2).any(|w| w[0] == w[1]), "DUPLICATE")
}
struct Env<'a> {
    ex: &'a V,
    decls: &'a V,
    module: &'a str,
    pkg: &'a str,
    subject: String,
    tracked: BTreeSet<String>,
    deps: Deps,
    /// Record fields read by each rule, for checks against field descriptions.
    reads: Vec<(String, String, String)>,
    /// IR features beyond the original 1.0 set.
    features: BTreeSet<&'static str>,
    /// Described records, published beside the program rather than inside it.
    fields: V,
    checks: Vec<V>,
    copied: usize,
}
/// Replace paths by root name. Names introduced inside `e` never clash with
/// `map`, because the parser gives them spellings that source cannot use.
fn substitute(e: &V, map: &BTreeMap<String, V>) -> V {
    let Some(items) = e.as_array() else {
        return e.clone();
    };
    match e.get(1).map_or("", s) {
        "lit" => e.clone(),
        "path" => {
            let mut parts = s(&e[2]).split('.');
            match map.get(parts.next().unwrap()) {
                Some(v) => syntax::project(v.clone(), &parts.collect::<Vec<_>>()),
                None => e.clone(),
            }
        }
        _ => V::Array(items.iter().map(|x| substitute(x, map)).collect()),
    }
}
/// Visit every expression node, including those inside match arms and arguments.
fn visit<'a>(e: &'a V, f: &mut impl FnMut(&'a V)) {
    if let Some(items) = e.as_array() {
        if e.get(1).is_some_and(V::is_string) {
            f(e);
            if e[1] == "lit" {
                return;
            }
        }
        items.iter().for_each(|x| visit(x, f));
    }
}
fn depth(v: &V) -> usize {
    match v {
        V::Array(a) => 1 + a.iter().map(depth).max().unwrap_or(0),
        V::Object(o) => 1 + o.values().map(depth).max().unwrap_or(0),
        _ => 0,
    }
}
impl Env<'_> {
    fn local(&self, n: &str) -> String {
        if n.starts_with(&format!("{}.", self.module)) {
            n.to_owned()
        } else {
            format!("{}.{n}", self.module)
        }
    }
    fn foreign(&self, n: &str) -> String {
        if n.starts_with(&format!("{}.", self.pkg)) {
            n.to_owned()
        } else {
            format!("{}.{n}", self.pkg)
        }
    }
    fn short<'a>(&self, n: &'a str) -> &'a str {
        n.strip_prefix(&format!("{}.", self.pkg)).unwrap_or(n)
    }
    fn typ(&self, t: &str, d: u8) -> Result<String, String> {
        ensure(d < 24, "TYPE_CYCLE")?;
        let n = self.short(t);
        if let Some((base, arg)) = n.strip_suffix('>').and_then(|x| x.split_once('<')) {
            if base == "EntityRef" {
                ensure(arr(&self.ex["entities"]).iter().any(|x| x == arg), "ENTITY")?;
                return Ok(n.to_owned());
            }
            let arg = self.typ(arg, d + 1)?;
            ensure(
                base == "List" || base == "Optional" && !arg.starts_with("Optional<"),
                "GENERIC",
            )?;
            return Ok(format!("{base}<{arg}>"));
        }
        if let Some(a) = self.ex["aliases"][n].as_str() {
            return self.typ(a, d + 1);
        }
        ensure(
            matches!(
                n,
                "Bool" | "Int64" | "Decimal" | "USD" | "Text" | "Instant" | "Date" | "Duration"
            ) || arr(&self.ex["nominalIds"]).iter().any(|x| x == n)
                || self.ex["records"][n].is_object()
                || self.ex["enums"][n].is_array(),
            "TYPE_UNKNOWN",
        )?;
        Ok(n.to_owned())
    }
    fn check_record(
        &self,
        n: &str,
        visiting: &mut BTreeSet<String>,
        seen: &mut BTreeSet<String>,
    ) -> Result<(), String> {
        if seen.contains(n) {
            return Ok(());
        }
        ensure(
            visiting.len() < 32 && visiting.insert(n.into()),
            "TYPE_CYCLE",
        )?;
        for t in obj(&self.ex["records"][n]).values() {
            let ty = self.typ(s(t), 0)?;
            let inner = ty.trim_end_matches('>').rsplit('<').next().unwrap();
            if self.ex["records"][inner].is_object() {
                self.check_record(inner, visiting, seen)?
            }
        }
        visiting.remove(n);
        seen.insert(n.to_owned());
        Ok(())
    }
    fn path(&self, ctx: &Scope, n: &str) -> Result<String, String> {
        self.steps(ctx, n).map(|(ty, _)| ty)
    }
    /// The type of a path and each record field it passes through.
    fn steps(&self, ctx: &Scope, n: &str) -> Result<(String, Vec<(String, String)>), String> {
        let mut steps = vec![];
        let mut fields = n.split('.');
        let root = fields.next().unwrap();
        let mut ty = ctx
            .get(root)
            .ok_or_else(|| format!("NAME_UNKNOWN {root}"))?
            .clone();
        for f in fields {
            steps.push((ty.clone(), f.to_owned()));
            ty = if ty == "Context" {
                match f {
                    "tenant" => "Text",
                    "businessInstant" | "knowledgeCutoff" => "Instant",
                    _ => return Err("FIELD".into()),
                }
                .into()
            } else {
                self.typ(
                    self.ex["records"][&ty][f]
                        .as_str()
                        .ok_or_else(|| format!("FIELD {f}"))?,
                    0,
                )?
            }
        }
        Ok((ty, steps))
    }
    fn read(&mut self, ctx: &Scope, n: &str, id: &str) -> Result<String, String> {
        let (ty, steps) = self.steps(ctx, n)?;
        for (record, field) in steps {
            self.reads.push((record, field, id.to_owned()));
        }
        Ok(ty)
    }
    /// Resolve a constant to a literal, or leave the expression alone.
    fn literal(&self, e: &V) -> V {
        match (s(&e[1]), decision::known(e, self.ex)) {
            ("const", Some(v)) => json!([e[0], "lit", v]),
            _ => e.clone(),
        }
    }
    fn spend(&mut self, e: &V) -> Result<(), String> {
        self.copied += syntax::nodes(e);
        ensure(self.copied <= syntax::EXPANSION, "EXPANSION_LIMIT")
    }
    fn local_kind(&self, n: &str) -> &str {
        s(&self.decls[&self.local(n)]["kind"])
    }
    /// Functions expand in place, so they may not call themselves.
    fn check_cycles(&self) -> Result<(), String> {
        fn walk(
            env: &Env,
            id: &str,
            open: &mut Vec<String>,
            done: &mut BTreeSet<String>,
        ) -> Result<(), String> {
            if done.contains(id) {
                return Ok(());
            }
            ensure(
                !open.iter().any(|x| x == id) && open.len() < 32,
                &format!("FUNCTION_CYCLE {id}"),
            )?;
            open.push(id.to_owned());
            let mut calls = vec![];
            visit(&env.decls[id]["body"], &mut |e| {
                if e[1] == "call" && env.local_kind(s(&e[2])) == "function" {
                    calls.push(env.local(s(&e[2])));
                }
            });
            for c in calls {
                walk(env, &c, open, done)?
            }
            open.pop();
            done.insert(id.to_owned());
            Ok(())
        }
        let mut done = BTreeSet::new();
        for (id, d) in obj(self.decls) {
            if d["kind"] == "function" {
                walk(self, id, &mut vec![], &mut done)?
            }
        }
        Ok(())
    }
    /// Check arguments against the declared parameters, then expand the body.
    fn inline(&mut self, e: &mut V, d: &V, ctx: &Scope, id: &str) -> Result<String, String> {
        let params = arr(&d["params"]);
        ensure(params.len() == arr(&e[3]).len(), "ARITY")?;
        // Only what the expanded body reads counts as a dependency.
        let before = (self.deps.clone(), self.reads.len());
        let mut map = BTreeMap::new();
        for (a, p) in arr(&e[3]).iter().zip(params) {
            self.spend(a)?;
            let want = self.typ(s(&p[1]), 0)?;
            self.expr(&mut a.clone(), ctx, id, &want)?;
            map.insert(s(&p[0]).to_owned(), a.clone());
        }
        self.deps = before.0;
        self.reads.truncate(before.1);
        let ret = self.typ(s(&d["returns"]), 0)?;
        *e = substitute(&d["body"], &map);
        self.spend(e)?;
        self.expr(e, ctx, id, &ret)
    }
    fn match_expr(
        &mut self,
        e: &mut V,
        ctx: &Scope,
        id: &str,
        expected: &str,
    ) -> Result<String, String> {
        self.features.insert("expressions");
        let subject = self.expr(&mut e[2], ctx, id, "")?;
        let mut left: BTreeSet<String> = match self.ex["enums"][&subject].as_array() {
            Some(members) => members.iter().map(|m| m.to_string()).collect(),
            None if subject == "Bool" => ["true", "false"].map(String::from).into(),
            None => BTreeSet::new(),
        };
        let finite = !left.is_empty();
        let mut seen = BTreeSet::new();
        let mut ty = expected.to_owned();
        for arm in e[3].as_array_mut().unwrap() {
            for p in arm[0].as_array_mut().unwrap() {
                self.expr(p, ctx, id, &subject)?;
                let key = decision::known(p, self.ex).ok_or("PATTERN")?.to_string();
                left.remove(&key);
                ensure(
                    seen.insert(key.clone()),
                    &format!("MATCH_UNREACHABLE {key}"),
                )?;
            }
            ty = self.expr(&mut arm[1], ctx, id, &ty)?;
        }
        if e[4].is_array() {
            ensure(!finite || !left.is_empty(), "MATCH_UNREACHABLE otherwise")?;
            self.expr(&mut e[4], ctx, id, &ty)?;
        } else {
            let names: Vec<_> = left.into_iter().collect();
            ensure(finite, "MATCH_MISSING otherwise")?;
            ensure(
                names.is_empty(),
                &format!("MATCH_MISSING {}", names.join(", ")),
            )?;
        }
        Ok(ty)
    }
    fn collection(&mut self, e: &mut V, ctx: &Scope, id: &str) -> Result<String, String> {
        self.features.insert("expressions");
        let list = self.expr(&mut e[2], ctx, id, "")?;
        let item = list
            .strip_prefix("List<")
            .and_then(|t| t.strip_suffix('>'))
            .ok_or("LIST")?;
        let var = format!(
            "_item{}",
            ctx.keys().filter(|k| k.starts_with("_item")).count()
        );
        let rename = BTreeMap::from([(s(&e[3]).to_owned(), json!(["?", "path", var]))]);
        e[4] = substitute(&e[4], &rename);
        let mut inner = ctx.clone();
        inner.insert(var.clone(), item.to_owned());
        e[3] = json!(var);
        if e[1] == "sum" {
            let ty = self.expr(&mut e[4], &inner, id, "")?;
            ensure(arithmetic::additive(&ty), "SUM")?;
            return Ok(ty);
        }
        self.expr(&mut e[4], &inner, id, "Bool")?;
        Ok(if e[1] == "count" { "Int64" } else { "Bool" }.into())
    }
    /// Operations on values. Packages may define a function with the same name.
    fn standard(&mut self, n: &str, e: &mut V, ctx: &Scope, id: &str) -> Result<String, String> {
        self.features.insert("expressions");
        e[2] = json!(format!("builtin.{n}"));
        let args = e[3].as_array_mut().unwrap();
        ensure(
            args.len() == if matches!(n, "abs" | "size") { 1 } else { 2 },
            "ARITY",
        )?;
        let ty = self.expr(&mut args[0], ctx, id, "")?;
        if n == "size" {
            ensure(ty.starts_with("List<"), "LIST")?;
            return Ok("Int64".into());
        }
        if n == "round" {
            ensure(matches!(ty.as_str(), "USD" | "Decimal"), "ROUND")?;
            self.expr(&mut args[1], ctx, id, "Int64")?;
            args[1] = self.literal(&args[1]);
            ensure(
                args[1][1] == "lit" && s(&args[1][2]).parse::<u8>().is_ok_and(|p| p <= 18),
                "ROUND",
            )?;
        } else {
            ensure(
                arithmetic::additive(&ty) || n != "abs" && decision::ordered(&ty),
                "ORDER",
            )?;
            if n != "abs" {
                self.expr(&mut args[1], ctx, id, &ty)?;
            }
        }
        Ok(ty)
    }
    fn dep(&mut self, n: &str, id: &str, mode: &str) {
        // A collection variable depends on its list, which is recorded separately.
        if n.starts_with("_item") {
            return;
        }
        let src = if n == "subject" {
            self.subject.as_str()
        } else {
            n
        };
        let qualified = src.starts_with(&format!("{}.", self.pkg));
        let (src, mode) = if mode == "whole" {
            (src, mode)
        } else if self.tracked.contains(src) {
            (src, "continuous")
        } else if mode == "current" && !qualified {
            (src.split('.').next().unwrap(), mode)
        } else {
            (src, mode)
        };
        let mode = if mode == "field" { "current" } else { mode };
        let owner = id
            .split('.')
            .take(self.module.split('.').count() + 1)
            .collect::<Vec<_>>()
            .join(".");
        let id = if mode == "current" && self.decls[&owner]["kind"] == "evidence" {
            &owner
        } else {
            id
        };
        self.deps
            .entry((src.into(), mode.into()))
            .or_default()
            .insert(id.into());
    }
    fn resolve_action(&self, n: &str, excluded: bool) -> Result<(String, String), String> {
        let name = self.local(n);
        let d = &self.decls[&name];
        if d["kind"] == "action" {
            return Ok((name, self.typ(s(&d["input"][1]), 0)?));
        }
        let a = &self.ex["readActions"][self.short(n)];
        if a.is_object() {
            return Ok((self.foreign(n), self.typ(s(&a["input"]), 0)?));
        }
        ensure(
            excluded && arr(&self.ex["excluded"]).iter().any(|x| x == self.short(n)),
            "NAME_UNKNOWN action",
        )?;
        Ok((self.foreign(n), String::new()))
    }
    fn symbol(&self, n: &str, group: &str) -> Result<String, String> {
        let item = self.short(n);
        let list = &self.ex[group];
        ensure(
            list.get(item).is_some() || arr(list).iter().any(|x| x == item),
            &format!("NAME_UNKNOWN {group} {n}"),
        )?;
        Ok(self.foreign(n))
    }
    fn expr(&mut self, e: &mut V, ctx: &Scope, id: &str, expected: &str) -> Result<String, String> {
        let op = s(&e[1]).to_owned();
        let n = s(&e[2]).to_owned();
        let ty = match op.as_str() {
            "lit" => {
                if e[0] == "?" {
                    ensure(expected.starts_with("Optional<"), "OPTIONAL")?;
                    expected.into()
                } else {
                    s(&e[0]).into()
                }
            }
            // The parser emits `const` for free names inside a function, so a
            // caller's alias can never stand in for them.
            "path" | "const" => {
                if op == "path" && ctx.contains_key(n.split('.').next().unwrap()) {
                    let ty = self.read(ctx, &n, id)?;
                    self.dep(&n, id, "current");
                    ty
                } else if self.local_kind(&n) == "const" {
                    *e = self.decls[&self.local(&n)]["body"].clone();
                    self.spend(e)?;
                    self.expr(e, ctx, id, expected)?
                } else {
                    let member = format!("{expected}.{n}");
                    let short = self.short(&n);
                    // A bare member is enough where the enum is already known.
                    let bare = self.ex["constants"].get(short).is_none()
                        && arr(&self.ex["enums"][expected]).iter().any(|m| m == short);
                    let n = if bare { member } else { n.clone() };
                    let short = self.short(&n);
                    let ty = if let Some((t, m)) = short.split_once('.') {
                        ensure(
                            arr(&self.ex["enums"][t]).iter().any(|x| x == m),
                            "NAME_UNKNOWN enum",
                        )?;
                        t.into()
                    } else {
                        self.typ(
                            self.ex["constants"][short][0]
                                .as_str()
                                .ok_or_else(|| format!("NAME_UNKNOWN {n}"))?,
                            0,
                        )?
                    };
                    e[1] = json!("const");
                    e[2] = json!(self.foreign(&n));
                    ty
                }
            }
            "field" => {
                self.features.insert("expressions");
                let field = s(&e[3]).to_owned();
                let record = self.expr(&mut e[2], ctx, id, "")?;
                let ty = self.ex["records"][&record][&field]
                    .as_str()
                    .ok_or_else(|| format!("FIELD {field}"))?;
                let ty = self.typ(ty, 0)?;
                let source = &self.decls[s(&e[2][2])];
                if e[2][1] == "call" && source["kind"] == "fact" {
                    // The lookup finds the row whose key equals the argument.
                    let key = self.typ(s(&source["input"][1]), 0)?;
                    let mut keys = vec![];
                    for (n, t) in obj(&self.ex["records"][&record]) {
                        if self.typ(s(t), 0)? == key {
                            keys.push(n)
                        }
                    }
                    ensure(!keys.is_empty(), "FACT_KEY")?;
                    let keys = json!({"keys":keys});
                    e.as_array_mut().unwrap().push(keys);
                }
                self.reads.push((record, field, id.to_owned()));
                ty
            }
            "match" => self.match_expr(e, ctx, id, expected)?,
            "any" | "all" | "count" | "sum" => self.collection(e, ctx, id)?,
            "+" | "-" | "*" => {
                self.features.insert("expressions");
                let left = self.expr(&mut e[2], ctx, id, "")?;
                let right = self.expr(&mut e[3], ctx, id, "")?;
                arithmetic::result(&op, &left, &right)
                    .ok_or_else(|| format!("ARITHMETIC {left} {op} {right}"))?
                    .into()
            }
            "call" if self.local_kind(&n) == "function" => {
                let d = &self.decls[&self.local(&n)];
                self.inline(e, d, ctx, id)?
            }
            "call"
                if builtin(&n, "value")
                    && self.local_kind(&n).is_empty()
                    && self.ex["functions"].get(&n).is_none() =>
            {
                self.standard(&n, e, ctx, id)?
            }
            "call" => {
                let local = self.local(&n);
                let d = &self.decls[&local];
                let f = &self.ex["functions"][self.short(&n)];
                let mut sig = vec![];
                let mut name = local.clone();
                let mut ret = match s(&d["kind"]) {
                    "fact" => {
                        sig.push(s(&d["input"][1]));
                        self.dep(&self.foreign(s(&d["from"])), id, "continuous");
                        self.typ(s(&d["returns"]), 0)?
                    }
                    "evidence" => {
                        sig.extend([s(&d["input"][1]), s(&d["observes"][1])]);
                        "Bool".into()
                    }
                    "claim" => {
                        ensure(expected == "Claim", "CLAIM")?;
                        sig.extend(arr(&d["params"]).iter().map(|a| s(&a[1])));
                        "Claim".into()
                    }
                    _ if builtin(&n, "fact") => {
                        name = format!("builtin.{n}");
                        sig.push("");
                        if n == "fresh" {
                            sig.push("Duration")
                        }
                        "Bool".into()
                    }
                    _ => {
                        ensure(f.is_object(), &format!("NAME_UNKNOWN {n}"))?;
                        name = self.foreign(&n);
                        let dependencies = &f["dependencies"];
                        let deps = if dependencies
                            == "closed arguments plus explicit dependencies in program"
                        {
                            &PRIMITIVES[s(&f["implementationDigest"])]
                        } else {
                            ensure(dependencies.is_array(), "DEP_UNTRACKABLE")?;
                            dependencies
                        };
                        for x in arr(deps) {
                            let p = s(x).trim_end_matches(".*");
                            let mode = if s(x).ends_with(".*") {
                                "whole"
                            } else if p.starts_with(&format!("{}.", self.pkg)) {
                                if obj(self.decls).values().any(|v| {
                                    v["kind"] == "evidence" && self.foreign(s(&v["issuer"])) == p
                                }) {
                                    "current"
                                } else {
                                    "continuous"
                                }
                            } else {
                                "field"
                            };
                            ensure(
                                self.ex["issuers"][self.short(p)].is_string()
                                    || self.path(ctx, p).is_ok(),
                                "DEP_UNTRACKABLE",
                            )?;
                            self.dep(p, id, mode)
                        }
                        sig.extend(arr(&f["args"]).iter().map(s));
                        self.typ(s(&f["returns"]), 0)?
                    }
                };
                ensure(sig.len() == arr(&e[3]).len(), "ARITY")?;
                for (a, t) in e[3].as_array_mut().unwrap().iter_mut().zip(sig) {
                    let want = if t.is_empty() {
                        String::new()
                    } else {
                        self.typ(t, 0)?
                    };
                    let got = self.expr(a, ctx, id, &want)?;
                    if matches!(n.as_str(), "present" | "value") {
                        let arg = got
                            .strip_prefix("Optional<")
                            .and_then(|t| t.strip_suffix('>'))
                            .ok_or("OPTIONAL")?;
                        if n == "value" {
                            ret = arg.into()
                        }
                    }
                }
                // A tracked entity subsumes scalar projections passed with it to a pure predicate.
                if f.is_object() {
                    for a in arr(&e[3]) {
                        let path = s(&a[2]);
                        if self.tracked.contains(path)
                            && !arr(&e[3])
                                .iter()
                                .any(|x| x[2] == path.split('.').next().unwrap())
                        {
                            let key = (
                                path.split('.').next().unwrap().to_owned(),
                                "current".to_owned(),
                            );
                            if let Some(ids) = self.deps.get_mut(&key) {
                                ids.remove(id);
                            }
                        }
                    }
                }
                e[2] = json!(name);
                ret
            }
            "list" => {
                let mut ty = expected
                    .strip_prefix("List<")
                    .and_then(|t| t.strip_suffix('>'))
                    .unwrap_or("")
                    .to_owned();
                for x in e[2].as_array_mut().unwrap() {
                    ty = self.expr(x, ctx, id, &ty)?
                }
                ensure(!ty.is_empty(), "LIST")?;
                format!("List<{ty}>")
            }
            "not" | "and" | "or" => {
                self.expr(&mut e[2], ctx, id, "Bool")?;
                if op != "not" {
                    self.expr(&mut e[3], ctx, id, "Bool")?;
                }
                "Bool".into()
            }
            _ => {
                let left = if e[2][0] == "?" && e[2][1] == "lit" {
                    let right = self.expr(&mut e[3], ctx, id, "")?;
                    self.expr(&mut e[2], ctx, id, &right)?
                } else {
                    let left = self.expr(&mut e[2], ctx, id, "")?;
                    let want = if op == "in" {
                        format!("List<{left}>")
                    } else {
                        left.clone()
                    };
                    self.expr(&mut e[3], ctx, id, &want)?;
                    left
                };
                ensure(
                    matches!(op.as_str(), "==" | "!=" | "in") || decision::ordered(&left),
                    "ORDER",
                )?;
                "Bool".into()
            }
        };
        ensure(
            expected.is_empty() || ty == expected,
            &format!("TYPE expected {expected} got {ty}"),
        )?;
        e[0] = json!(ty);
        Ok(ty)
    }
    fn rules(&mut self, v: &mut V, ctx: &Scope, id: &str) -> Result<(), String> {
        for key in ["require", "prefer", "invariant", "confirm"] {
            if let Some(xs) = v.get_mut(key).and_then(V::as_array_mut) {
                for r in xs {
                    let rid = s(&r[0]).to_owned();
                    self.expr(&mut r[1], ctx, &rid, "Bool")
                        .map_err(|e| format!("{e} {rid}"))?;
                }
            }
        }
        if let Some(b) = v.get_mut("budget").and_then(V::as_object_mut) {
            for (k, e) in b {
                let ty = match k.as_str() {
                    "inferenceCost" | "spend" | "liability" => "USD",
                    "elapsedSeconds" | "reads" | "writes" | "disclosures" | "contacts"
                    | "interruptions" | "tokens" | "steps" | "replans" | "noProgressSteps"
                    | "retries" | "lookups" | "refreshes" | "candidateChecks" | "updates"
                    | "clarifications" | "activeSeconds" => "Int64",
                    _ => return Err("UNIT".into()),
                };
                self.expr(e, ctx, &format!("{id}.budget.{k}"), ty)?;
                ensure(!s(&e[2]).starts_with('-'), "LIMIT")?;
            }
        }
        Ok(())
    }
    fn bind(&self, b: &mut V, ctx: &mut Scope) -> Result<(), String> {
        let ty = self.typ(s(&b[1]), 0)?;
        ensure(ctx.insert(s(&b[0]).into(), ty.clone()).is_none(), "SHADOW")?;
        b[1] = json!(ty);
        Ok(())
    }
    fn lower(&mut self, id: &str, v: &mut V, global: &Scope) -> Result<(), String> {
        let kind = s(&v["kind"]).to_owned();
        let mut ctx = if matches!(kind.as_str(), "action" | "policy" | "goal") {
            global.clone()
        } else {
            Scope::new()
        };
        ctx.insert("context".into(), "Context".into());
        if v["input"].is_array() {
            self.bind(&mut v["input"], &mut ctx)?
        }
        if let Some(xs) = v.get_mut("prohibit").and_then(V::as_array_mut) {
            for a in xs {
                *a = json!(self.resolve_action(s(a), true)?.0)
            }
        }
        match kind.as_str() {
            "function" => {
                let mut params = Scope::new();
                for p in v["params"].as_array_mut().unwrap() {
                    self.bind(p, &mut params)?
                }
                let ret = self.typ(s(&v["returns"]), 0)?;
                self.isolated(&mut v["body"], &params, id, &ret)?;
                return Ok(());
            }
            "const" => {
                self.isolated(&mut v["body"], &Scope::new(), id, "")?;
                let body = &v["body"];
                let items = if body[1] == "list" {
                    arr(&body[2])
                } else {
                    std::slice::from_ref(body)
                };
                ensure(
                    items.iter().all(|x| x[1] == "lit" || x[1] == "const"),
                    "CONST",
                )?;
                return Ok(());
            }
            "record" => return self.describe(id, v),
            "contract" => {
                self.terms(&v["bind"], s(&v["input"][0]), &ctx)?;
                return set(&mut v["bind"]);
            }
            "decision" => return self.decision(id, v),
            "goal" => {
                for a in v["apply"].as_array_mut().unwrap() {
                    let q = self.local(s(a));
                    ensure(self.decls[&q]["kind"] == "policy", "POLICY_MISSING")?;
                    *a = json!(q)
                }
                for (i, a) in v["allow"].as_array_mut().unwrap().iter_mut().enumerate() {
                    let (name, ty) = self.resolve_action(s(&a["action"]), false)?;
                    a["action"] = json!(name);
                    let mut scope = ctx.clone();
                    if let Some(alias) = a["alias"].as_str() {
                        ensure(scope.insert(alias.into(), ty).is_none(), "SHADOW")?;
                        for p in arr(&a["track"]) {
                            ensure(
                                s(p).starts_with(&format!("{alias}."))
                                    && self.path(&scope, s(p))?.starts_with("EntityRef<"),
                                "TRACK",
                            )?
                        }
                    }
                    set(&mut a["track"])?;
                    self.rules(a, &scope, &format!("{id}.allow.{}", i + 1))?
                }
            }
            "policy" => {
                for (i, a) in v["approval"].as_array_mut().unwrap().iter_mut().enumerate() {
                    let (name, ty) = self.resolve_action(s(&a[0]), false)?;
                    a[0] = json!(name);
                    a[1] = json!(self.symbol(s(&a[1]), "roles")?);
                    let mut sc = ctx.clone();
                    sc.insert("candidate".into(), ty);
                    self.expr(&mut a[2], &sc, &format!("{id}.approval.{}", i + 1), "Bool")?;
                }
            }
            "strategy" => {
                let goal = self.local(s(&v["goal"]));
                ensure(self.decls[&goal]["kind"] == "goal", "GOAL")?;
                v["goal"] = json!(goal);
                v["graph"] = json!(self.symbol(s(&v["graph"]), "graphs")?)
            }
            "fact" => {
                let ty = self.typ(s(&v["returns"]), 0)?;
                let src = self.symbol(s(&v["from"]), "issuers")?;
                ensure(self.ex["issuers"][self.short(&src)] == ty, "ISSUER")?;
                self.dep(&src, id, "continuous");
                v["returns"] = json!(ty);
                v["from"] = json!(src)
            }
            "claim" => {
                for b in v["params"].as_array_mut().unwrap() {
                    self.bind(b, &mut ctx)?
                }
                self.expr(&mut v["suppress"], &ctx, id, "Duration")?;
                // The host reads this window, so it must be a value.
                v["suppress"] = self.literal(&v["suppress"]);
                ensure(v["suppress"][1] == "lit", "DURATION")?;
            }
            "connector" => v["manifest"] = json!(self.symbol(s(&v["manifest"]), "connectors")?),
            "binding" => {
                for k in ["action", "connector"] {
                    let q = self.local(s(&v[k]));
                    ensure(self.decls[&q]["kind"] == k, "BINDING")?;
                    v[k] = json!(q)
                }
                v["implementation"] = json!(self.foreign(s(&v["implementation"])))
            }
            "action" | "evidence" => {
                let mut after = ctx.clone();
                self.bind(&mut v["observes"], &mut after)?;
                if kind == "evidence" {
                    let src = self.symbol(s(&v["issuer"]), "issuers")?;
                    ensure(
                        self.ex["issuers"][self.short(&src)] == v["observes"][1],
                        "ISSUER",
                    )?;
                    self.dep(&src, id, "current");
                    v["issuer"] = json!(src);
                    for k in ["input", "observes"] {
                        self.dep(s(&v[k][0]), id, "current")
                    }
                    ctx = after;
                } else {
                    v["authority"] = json!(self.symbol(s(&v["authority"]), "authorities")?);
                    for x in v["requires"].as_array_mut().unwrap() {
                        *x = json!(self.foreign(s(x)))
                    }
                    set(&mut v["requires"])?;
                    set(&mut v["effect"])?;
                    validate_action(v)?;
                    let input = v["input"].clone();
                    for (i, a) in v["approval"].as_array_mut().unwrap().iter_mut().enumerate() {
                        let rid = format!("{id}.approval.{}", i + 1);
                        a["role"] = json!(self.symbol(s(&a["role"]), "roles")?);
                        self.expr(&mut a["when"], &ctx, &rid, "Bool")?;
                        self.expr(&mut a["expires"], &ctx, &rid, "Duration")?;
                        a["expires"] = self.literal(&a["expires"]);
                        self.binding(a, &input, &ctx)?;
                        set(&mut a["bind"])?;
                        for p in arr(&a["bind"]) {
                            self.read(&ctx, s(p), &format!("{rid}.bind"))?;
                            self.dep(s(p), &rid, "current")
                        }
                        self.dep("subject", &rid, "current");
                    }
                    for (i, a) in v["acquire"].as_array_mut().unwrap().iter_mut().enumerate() {
                        self.expr(a, &ctx, &format!("{id}.acquire.{}", i + 1), "Claim")?;
                    }
                    let confirms = v["confirm"].take();
                    self.rules(v, &ctx, id)?;
                    v["confirm"] = confirms;
                    for rule in v["confirm"].as_array_mut().unwrap() {
                        let rid = s(&rule[0]).to_owned();
                        self.expr(&mut rule[1], &after, &rid, "Bool")?;
                    }
                    return Ok(());
                }
            }
            _ => return Err("DECLARATION".into()),
        }
        self.rules(v, &ctx, id)
    }
    /// Type check an expression that is not a rule, so it has no consumers.
    fn isolated(&mut self, e: &mut V, ctx: &Scope, id: &str, ty: &str) -> Result<String, String> {
        let before = (self.deps.clone(), self.reads.len());
        let ty = self.expr(e, ctx, id, ty)?;
        self.deps = before.0;
        self.reads.truncate(before.1);
        Ok(ty)
    }
    /// Every material term must be a field of the proposed action.
    fn terms(&self, paths: &V, root: &str, ctx: &Scope) -> Result<(), String> {
        for p in arr(paths) {
            ensure(
                s(p).starts_with(&format!("{root}.")),
                &format!("APPROVAL_TERM {}", s(p)),
            )?;
            self.path(ctx, s(p))?;
        }
        Ok(())
    }
    fn binding(&mut self, a: &mut V, input: &V, ctx: &Scope) -> Result<(), String> {
        let root = s(&input[0]);
        match a.get("mode").map_or("", s) {
            // Full binding is the default, so it needs no marker in the IR.
            "all" => {
                let ty = self.typ(s(&input[1]), 0)?;
                let fields = obj(&self.ex["records"][&ty]).keys();
                a["bind"] = fields.map(|f| json!(format!("{root}.{f}"))).collect();
                a.as_object_mut().unwrap().remove("mode");
                return Ok(());
            }
            "" => return Ok(()),
            "contract" => {
                let name = self.local(s(&a["contract"]));
                let c = &self.decls[&name];
                ensure(c["kind"] == "contract", "NAME_UNKNOWN contract")?;
                ensure(
                    self.typ(s(&c["input"][1]), 0)? == self.typ(s(&input[1]), 0)?,
                    "CONTRACT_TYPE",
                )?;
                let own = format!("{}.", s(&c["input"][0]));
                self.terms(
                    &c["bind"],
                    s(&c["input"][0]),
                    &Scope::from([(s(&c["input"][0]).into(), self.typ(s(&c["input"][1]), 0)?)]),
                )?;
                a["bind"] = arr(&c["bind"])
                    .iter()
                    .map(|p| {
                        json!(format!(
                            "{root}.{}",
                            s(p).strip_prefix(&own).unwrap_or_default()
                        ))
                    })
                    .collect();
                a["contract"] = json!([name, c["version"]]);
            }
            _ => (),
        }
        self.features.insert("approvalBinding");
        self.terms(&a["bind"], root, ctx)
    }
    /// A module record says what some fields of an exported one mean.
    fn describe(&mut self, id: &str, v: &mut V) -> Result<(), String> {
        let name = id.rsplit('.').next().unwrap();
        let exported = &self.ex["records"][name];
        ensure(exported.is_object(), "TYPE_UNKNOWN")?;
        for (n, f) in v["fields"].as_object_mut().unwrap() {
            let mismatch = format!("RECORD_MISMATCH {n}");
            let ty = self.typ(exported[n].as_str().ok_or(&*mismatch)?, 0)?;
            if let Some(t) = f.get("type") {
                ensure(ty == self.typ(s(t), 0)?, &mismatch)?;
            }
            f["type"] = json!(ty);
            if let Some(x) = f.get("source").cloned() {
                f["source"] = json!(self.symbol(s(&x), "issuers")?);
            }
            if let Some(x) = f.get("freshness") {
                ensure(x[0] == "Duration", "DURATION")?;
                f["freshness"] = x[2].clone();
            }
            for (key, words) in [
                ("trust", "model"),
                ("uses", "policy approval ranking disclosure effect model"),
            ] {
                if let Some(x) = f.get_mut(key) {
                    if key == "uses" {
                        set(x)?
                    }
                    let one = std::slice::from_ref(&*x);
                    ensure(
                        x.as_array()
                            .map_or(one, Vec::as_slice)
                            .iter()
                            .all(|w| words.split_whitespace().any(|k| w == k)),
                        &format!("FIELD_ATTRIBUTE {n} {key}"),
                    )?;
                }
            }
            for key in ["example", "counterexample"] {
                for x in f
                    .get_mut(key)
                    .and_then(V::as_array_mut)
                    .into_iter()
                    .flatten()
                {
                    self.isolated(x, &Scope::new(), id, &ty)?;
                    *x = decision::known(x, self.ex).ok_or("EXAMPLE")?;
                }
            }
            if let Some(bad) = f.get("counterexample") {
                ensure(
                    !arr(bad)
                        .iter()
                        .any(|x| f.get("example").is_some_and(|e| arr(e).contains(x))),
                    &format!("EXAMPLE {n}"),
                )?
            }
        }
        self.fields[name] = v["fields"].clone();
        Ok(())
    }
    fn decision(&mut self, id: &str, v: &mut V) -> Result<(), String> {
        self.features.insert("decisions");
        let mut ctx = Scope::new();
        self.bind(&mut v["input"], &mut ctx)?;
        ensure(
            self.ex["records"][s(&v["input"][1])].is_object(),
            "TYPE_UNKNOWN",
        )?;
        for key in ["returns", "waits", "otherwise"] {
            v[key] = v.get(key).cloned().unwrap_or(V::Null)
        }
        // The input is not tracked, so its fields are not program dependencies.
        let deps = self.deps.clone();
        let mut outcomes = BTreeSet::new();
        for r in v["rules"].as_array_mut().unwrap() {
            let rid = s(&r[0]).to_owned();
            self.expr(&mut r[1], &ctx, &rid, "Bool")
                .map_err(|e| format!("{e} {rid}"))?;
            self.pure(&r[1]).map_err(|e| format!("{e} {rid}"))?;
            outcomes.insert(s(&r[2]).to_owned());
        }
        if v["otherwise"].is_array() {
            outcomes.insert(s(&v["otherwise"][1]).to_owned());
        }
        if v["waits"].is_array() {
            self.expr(&mut v["waits"][1], &ctx, id, "Instant")?;
            self.pure(&v["waits"][1])?;
            ensure(v["waits"][0] != v["waits"][2], "DECISION_WAIT")?;
            for i in [0, 2] {
                outcomes.insert(s(&v["waits"][i]).to_owned());
            }
        }
        self.deps = deps;
        if v["returns"].is_string() {
            let ty = self.typ(s(&v["returns"]), 0)?;
            for o in &outcomes {
                ensure(
                    arr(&self.ex["enums"][&ty]).iter().any(|m| m == o),
                    &format!("OUTCOME {o}"),
                )?
            }
            v["returns"] = json!(ty);
        }
        v["outcomes"] = json!(outcomes);
        self.checks.extend(decision::analyze(id, v, self.ex)?);
        Ok(())
    }
    /// A decision sees only its input. Facts and evidence belong in that record.
    fn pure(&self, e: &V) -> Result<(), String> {
        let mut bad = None;
        visit(e, &mut |x| {
            let n = s(&x[2]);
            let f = &self.ex["functions"][self.short(n)];
            if x[1] == "call"
                && !(n.strip_prefix("builtin.").is_some_and(|n| {
                    matches!(n, "known" | "present" | "value") || builtin(n, "value")
                }) || f["behavior"]["all"].is_array() && arr(&f["dependencies"]).is_empty())
            {
                bad = Some(n)
            }
        });
        bad.map_or(Ok(()), |n| Err(format!("DECISION_IMPURE {n}")))
    }
    /// Material terms must cover whatever defines the effect being approved. The
    /// fingerprint hashes the terms of every approval on the action together, so
    /// they are checked together. One approval that binds everything covers all.
    fn check_material(&self, id: &str, action: &V, manifest: &V, decls: &V) -> Result<(), String> {
        let approvals = arr(&action["approval"]);
        if approvals.is_empty() || approvals.iter().any(|a| a.get("mode").is_none()) {
            return Ok(());
        }
        let root = s(&action["input"][0]);
        let record = &self.ex["records"][s(&action["input"][1])];
        let mut shared = BTreeSet::new();
        let need = |out: &mut BTreeSet<String>, e: &V, from: &str| {
            visit(e, &mut |x| {
                if x[1] != "path" {
                    return;
                }
                if let Some(rest) = s(&x[2]).strip_prefix(from)
                    && (rest.is_empty() || rest.starts_with('.'))
                {
                    out.insert(format!("{root}{rest}"));
                }
            })
        };
        for rule in arr(&action["confirm"]) {
            visit(&rule[1], &mut |x| {
                let proof = &decls[s(&x[2])];
                if x[1] == "call" && proof["kind"] == "evidence" {
                    for r in arr(&proof["confirm"]) {
                        need(&mut shared, &r[1], s(&proof["input"][0]))
                    }
                }
            })
        }
        let sent = arr(&manifest["permittedFields"]).iter().map(s);
        let totals = obj(&manifest["sums"]).keys().map(String::as_str);
        let effects = obj(&self.fields[s(&action["input"][1])])
            .iter()
            .filter(|(_, f)| arr(&f["uses"]).iter().any(|u| u == "effect"))
            .map(|(n, _)| n.as_str());
        for f in sent.chain(totals).chain(effects) {
            if record.get(f).is_some() {
                shared.insert(format!("{root}.{f}"));
            }
        }
        // An approval also covers whatever caused it to be requested.
        for a in approvals {
            need(&mut shared, &a["when"], root);
            for p in obj(decls).values().filter(|d| d["kind"] == "policy") {
                for b in arr(&p["approval"]) {
                    if b[0] == id && b[1] == a["role"] {
                        need(&mut shared, &b[2], "candidate")
                    }
                }
            }
        }
        let bound: Vec<_> = approvals
            .iter()
            .flat_map(|a| arr(&a["bind"]))
            .map(s)
            .collect();
        let missing: Vec<_> = shared
            .into_iter()
            .filter(|n| {
                !bound.iter().any(|b| {
                    n.strip_prefix(b)
                        .is_some_and(|r| r.is_empty() || r.starts_with('.'))
                })
            })
            .collect();
        ensure(
            missing.is_empty(),
            &format!("APPROVAL_MATERIAL {id} omits {}", missing.join(", ")),
        )
    }
    /// Hold rules to what the field descriptions promise.
    fn check_fields(&self, action: &V, manifest: &V) -> Result<(), String> {
        let ty = s(&action["input"][1]);
        for (n, f) in obj(&self.fields[ty]) {
            let disclosable = f
                .get("uses")
                .is_none_or(|u| arr(u).iter().any(|x| x == "disclosure"));
            ensure(
                disclosable || !arr(&manifest["permittedFields"]).iter().any(|x| x == n),
                &format!("FIELD_DISCLOSURE {ty}.{n}"),
            )?;
            let Some(limit) = f["freshness"].as_str() else {
                continue;
            };
            let read = |(r, k, rule): &&(String, String, String)| {
                r == ty && k == n && !rule.ends_with(".bind")
            };
            if !self.reads.iter().any(|x| read(&x)) {
                continue;
            }
            let limit = limit.parse::<i64>().map_err(|_| "DURATION")?;
            let fresh = arr(&action["require"])
                .iter()
                .any(|r| self.fresh_within(&r[1], limit));
            ensure(fresh, &format!("FIELD_FRESHNESS {ty}.{n}"))?;
        }
        Ok(())
    }
    /// Does this requirement always demand an observation younger than `limit`?
    fn fresh_within(&self, e: &V, limit: i64) -> bool {
        match s(&e[1]) {
            "and" => self.fresh_within(&e[2], limit) || self.fresh_within(&e[3], limit),
            "call" => {
                e[2] == "builtin.fresh"
                    && decision::known(&e[3][1], self.ex)
                        .is_some_and(|v| s(&v).parse::<i64>().is_ok_and(|v| v <= limit))
            }
            _ => false,
        }
    }
    fn check_reads(&self) -> Result<(), String> {
        for (record, field, rule) in &self.reads {
            let f = &self.fields[record][field];
            let part = |k: &str| rule.split('.').any(|p| p == k);
            let (needed, bind) = if part("prefer") {
                ("ranking", false)
            } else if part("approval") {
                ("approval", rule.ends_with(".bind"))
            } else if part("acquire") {
                continue;
            } else {
                ("policy", false)
            };
            ensure(
                f.get("uses")
                    .is_none_or(|u| arr(u).iter().any(|x| x == needed)),
                &format!("FIELD_USE {record}.{field} {needed} {rule}"),
            )?;
            ensure(
                f["trust"] != "model" || needed == "ranking" || bind,
                &format!("FIELD_TRUST {record}.{field} {rule}"),
            )?;
        }
        Ok(())
    }
}
fn validate_action(v: &V) -> Result<(), String> {
    let x = &v["execution"];
    let profile = s(&x["profile"]);
    let attempts = s(&x["maxAttempts"]).parse::<u64>().map_err(|_| "COUNT")?;
    let retries = s(&x["retries"]).parse::<u64>().map_err(|_| "COUNT")?;
    ensure(
        matches!(
            profile,
            "ReadOnly"
                | "Transactional"
                | "Idempotent"
                | "Reconcilable"
                | "SingleAttempt"
                | "Simulation"
        ) && retries < attempts
            && (profile != "SingleAttempt" || attempts == 1),
        "PROFILE",
    )?;
    let effects = arr(&v["effect"]);
    let has = |k: &str| effects.iter().any(|x| x == k);
    ensure(
        effects.iter().all(|x| {
            matches!(
                s(x),
                "write"
                    | "read"
                    | "external"
                    | "internal"
                    | "disclose"
                    | "irreversible"
                    | "reversible"
                    | "compensatable"
                    | "reserve"
                    | "commit"
                    | "settle"
            )
        }) && has("read") != has("write")
            && has("external") != has("internal"),
        "EFFECT",
    )?;
    if has("write") {
        ensure(
            profile != "ReadOnly"
                && matches!(s(&x["onUnknown"]), "hold" | "reconcile")
                && !arr(&v["acquire"]).is_empty()
                && ["irreversible", "reversible", "compensatable"]
                    .iter()
                    .filter(|e| has(e))
                    .count()
                    == 1,
            "MUTATION",
        )?
    } else {
        ensure(
            matches!(profile, "ReadOnly" | "Simulation") && x["onUnknown"] == "stop",
            "READ",
        )?
    }
    Ok(())
}

pub fn compile(r: &V) -> Res {
    let module = s(&r["module"]);
    let ex = &r["exports"];
    let pkg = s(&ex["module"]);
    let lock = &r["lock"];
    ensure(
        !module.is_empty()
            && !pkg.is_empty()
            && lock[pkg]["version"] == ex["version"]
            && lock[pkg]["semanticDigest"] == digest(ex),
        "LOCK_MISMATCH",
    )?;
    let ast = syntax::parse(module, s(&r["source"]), s(&r["file"]))?;
    ensure(ast["imports"] == json!([pkg]), "IMPORT")?;
    let mut decls = ast["decls"].clone();
    let mut env = Env {
        ex,
        decls: &ast["decls"],
        module,
        pkg,
        subject: String::new(),
        tracked: BTreeSet::new(),
        deps: Deps::new(),
        reads: vec![],
        features: BTreeSet::new(),
        fields: json!({}),
        checks: vec![],
        copied: 0,
    };
    env.check_cycles()?;
    let mut seen = BTreeSet::new();
    for name in obj(&ex["records"]).keys() {
        env.check_record(name, &mut BTreeSet::new(), &mut seen)?
    }
    let mut global = Scope::new();
    global.insert("history".into(), "History".into());
    let goal = obj(env.decls)
        .values()
        .find(|v| v["kind"] == "goal")
        .ok_or("GOAL")?;
    for (name, f) in obj(&ex["functions"]) {
        ensure(!builtin(name, "fact"), "SHADOW")?;
        let hash = digest(&json!([name, f["args"], f["behavior"]]));
        ensure(
            f["implementationDigest"] == hash
                && (PRIMITIVES.get(&hash).is_some() || valid_expression(&env, f)?),
            "PRIMITIVE_DIGEST",
        )?;
    }
    let mut root = Scope::new();
    env.bind(&mut goal["input"].clone(), &mut root)?;
    env.subject = s(&goal["subject"]).into();
    let ty = env.path(&root, &env.subject)?;
    ensure(ty.starts_with("EntityRef<"), "SUBJECT")?;
    global.insert("subject".into(), ty);
    env.tracked.insert(env.subject.clone());
    for a in arr(&goal["allow"]) {
        for p in arr(&a["track"]) {
            env.tracked.insert(s(p).into());
        }
    }
    for (id, d) in obj(&decls) {
        let name = id.strip_prefix(&format!("{module}.")).ok_or("MODULE")?;
        ensure(
            !["functions", "constants", "readActions", "issuers", "graphs"]
                .iter()
                .any(|k| ex[*k].get(name).is_some()),
            "SHADOW",
        )?;
        if d["kind"] == "action" && arr(&d["effect"]).iter().any(|x| x == "write") {
            ensure(
                arr(&d["confirm"]).iter().any(|r| {
                    r[1][1] == "call" && decls[env.local(s(&r[1][2]))]["kind"] == "evidence"
                }),
                "PROOF_PATH",
            )?;
        }
    }
    let mut checks = vec![];
    let mut graphs = json!({});
    for (id, v) in decls.as_object_mut().unwrap() {
        let mut ctx = global.clone();
        if v["kind"] == "policy" {
            ctx.insert("input".into(), s(&goal["input"][1]).into());
        }
        env.lower(id, v, &ctx).map_err(|e| {
            format!(
                "{e} {id} {} check declaration and locked type",
                ast["sourceMap"][id]
            )
        })?;
        checks.push(json!({"rule":id,"code":"TYPE_CHECK","result":"PROVEN","owner":"compiler","point":"build"}));
        if v["kind"] == "strategy" {
            let name = s(&v["graph"]);
            graphs[name] = ex["graphs"][env.short(name)].clone();
        }
        if matches!(s(&v["kind"]), "action" | "fact" | "evidence") {
            checks.push(json!({"rule":id,"code":"PROVIDER_REQUIRED","result":"RUNTIME_CHECK","owner":"host","point":"activate"}))
        }
    }
    // These have been expanded into the rules that use them, so rewriting a
    // condition as a function leaves the program and its digest unchanged.
    decls
        .as_object_mut()
        .unwrap()
        .retain(|_, v| !matches!(s(&v["kind"]), "function" | "const" | "record" | "contract"));
    env.check_reads()?;
    for (id, v) in obj(&decls) {
        if v["kind"] == "action" {
            let binding = &decls[env.local(&format!(
                "binding.{}",
                id.strip_prefix(&format!("{module}.")).unwrap()
            ))];
            let manifest =
                &ex["connectors"][env.short(s(&decls[s(&binding["connector"])]["manifest"]))];
            ensure(
                manifest.is_object()
                    && manifest["profile"] == v["execution"]["profile"]
                    && manifest["effect"] == v["effect"]
                    && manifest["requires"] == v["requires"]
                    && (if let Some(map) = manifest.get("implementations") {
                        map.get(env.short(s(&binding["implementation"]))) == Some(&json!(id))
                    } else {
                        env.foreign(s(&manifest["implementation"])) == binding["implementation"]
                    }),
                "CAPABILITY",
            )?;
            env.check_material(id, v, manifest, &decls)?;
            env.check_fields(v, manifest)?;
        }
    }
    ensure(!obj(&graphs).is_empty(), "GRAPH_MISSING")?;
    for g in graphs.as_object_mut().unwrap().values_mut() {
        graph::validate(g, ex, &decls)?
    }
    let deps:Vec<_>=env.deps.into_iter().filter(|(_,ids)|!ids.is_empty()).map(|((source,mode),consumers)|json!({"source":source,"mode":mode,"consumers":consumers})).collect();
    ensure(depth(&decls) <= 100, "NESTING")?;
    let mut features = env.features;
    features.extend(["claims", "graph", "typedEvidence"]);
    checks.append(&mut env.checks);
    let program = json!({"language":"1.0","ir":"1.0","minimum":"1.0","features":features,"packages":{(pkg):digest(ex)},"decls":decls,"graphs":graphs,"dependencies":deps});
    let mut bundle = json!({"semantic":program,"sourceMap":ast["sourceMap"],"semanticDigest":digest(&program),"lockDigest":digest(lock),"checks":checks});
    if !obj(&env.fields).is_empty() {
        bundle["fields"] = env.fields;
    }
    Ok(bundle)
}

/// Data-only predicates. Each operand is a typed path rooted at arg0, arg1, ...
/// or a Boolean literal. Evaluation has no ambient snapshot access.
fn valid_expression(env: &Env, f: &V) -> Result<bool, String> {
    let tests = arr(&f["behavior"]["all"]);
    if tests.is_empty()
        || tests.len() > 64
        || obj(&f["behavior"]).len() != 1
        || f["returns"] != "Bool"
        || !f["dependencies"].is_array()
    {
        return Ok(false);
    }
    let mut scope = Scope::new();
    scope.insert("history".into(), "History".into());
    for (i, t) in arr(&f["args"]).iter().enumerate() {
        scope.insert(format!("arg{i}"), env.typ(s(t), 0)?);
    }
    let mut dependencies = BTreeSet::new();
    for t in tests {
        for path in arr(t).iter().map(s).filter(|p| p.starts_with("history.")) {
            dependencies.insert(path);
        }
        ensure(arr(t).len() == 2, "EXPRESSION")?;
        let a = env.path(&scope, s(&t[0]))?;
        let b = if t[1].is_boolean() {
            "Bool".into()
        } else {
            env.path(&scope, s(&t[1]))?
        };
        ensure(a == b, "EXPRESSION_TYPE")?;
    }
    ensure(json!(dependencies) == f["dependencies"], "DEP_UNTRACKABLE")?;
    Ok(true)
}
