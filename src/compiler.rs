use crate::syntax::Problem;
use crate::*;
use std::sync::LazyLock;
type Scope = BTreeMap<String, String>;
/// The host functions the engine carries out, and the sources each one reads.
pub static PRIMITIVES: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("primitive_dependencies.json")).unwrap());

/// Standard functions as name, group and description. `fact` names cannot be
/// redefined. A package may define its own function with a `value` name.
pub const BUILTINS: [(&str, &str, &str); 10] = [
    (
        "fresh",
        "fact",
        "Bool, checks age and an exact proposal match when the fact returns its type",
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
#[derive(Clone, Copy, PartialEq)]
enum Part {
    Rule,
    Prefer,
    Approval,
    /// The terms an approval covers.
    Bind,
    Acquire,
}
/// A record field, the rule that reads it and what the rule reads it for.
struct Read {
    record: String,
    field: String,
    rule: String,
    part: Part,
}
struct Env<'a> {
    ex: &'a V,
    decls: &'a V,
    module: &'a str,
    pkg: &'a str,
    /// Record fields read by each rule, for checks against field descriptions.
    reads: Vec<Read>,
    /// The kind of clause being checked. A rule's name doesn't say.
    part: Part,
    /// IR features beyond the original 1.0 set.
    features: BTreeSet<&'static str>,
    /// Described records, published beside the program rather than inside it.
    fields: V,
    checks: Vec<V>,
    /// Mistakes found so far, so one run can report several.
    problems: Vec<Problem>,
    /// Values that are known to be there at this point of a rule.
    guards: Vec<V>,
    /// Inside a function, where only the rule that calls it can say what is there.
    deferred: bool,
    /// The rules that each parameter has a part in.
    used: BTreeMap<String, BTreeSet<String>>,
    copied: usize,
}
/// What an `Optional` holds, if this is one.
fn optional(ty: &str) -> Option<&str> {
    ty.strip_prefix("Optional<")?.strip_suffix('>')
}
/// Whether this is a literal or a name, or a list of them, and not `none`.
fn simple(e: &V) -> bool {
    match s(&e[1]) {
        "lit" => !e[2].is_null(),
        "path" | "const" => true,
        "list" => arr(&e[2]).iter().all(simple),
        _ => false,
    }
}
/// Collect the values that must be there for a condition to come out this way.
fn there(e: &V, holds: bool, out: &mut Vec<V>) {
    match (s(&e[1]), holds) {
        ("call", true) if e[2] == "builtin.present" => out.push(e[3][0].clone()),
        ("==", false) | ("!=", true) => {
            for (a, b) in [(2usize, 3usize), (3, 2)] {
                if e[b][1] == "lit" && e[b][2].is_null() {
                    out.push(e[a].clone())
                }
            }
        }
        ("not", _) => there(&e[2], !holds, out),
        ("and", true) | ("or", false) => {
            there(&e[2], holds, out);
            there(&e[3], holds, out)
        }
        _ => (),
    }
}
/// The type a declaration means, with a bare entity as the reference it stands for.
fn entity(t: &str, ex: &V) -> String {
    if let Some((base, arg)) = t.strip_suffix('>').and_then(|x| x.split_once('<')) {
        return if base == "EntityRef" {
            t.to_owned()
        } else {
            format!("{base}<{}>", entity(arg, ex))
        };
    }
    let prefix = format!("{}.", s(&ex["module"]));
    let n = t.strip_prefix(&prefix).unwrap_or(t);
    let listed = |k: &str| arr(&ex[k]).iter().any(|x| x == n);
    let other = types::primitive(n)
        || listed("nominalIds")
        || ["records", "enums", "aliases"]
            .iter()
            .any(|k| ex[*k].get(n).is_some());
    if listed("entities") && !other {
        format!("EntityRef<{n}>")
    } else {
        t.to_owned()
    }
}
fn entities(decls: &mut V, ex: &V) {
    let fix = |t: Option<&mut V>| {
        if let Some(t) = t
            && t.is_string()
        {
            *t = json!(entity(s(t), ex))
        }
    };
    for d in decls
        .as_object_mut()
        .into_iter()
        .flat_map(|m| m.values_mut())
    {
        for k in ["input", "observes"] {
            fix(d.get_mut(k).and_then(|b| b.get_mut(1)))
        }
        fix(d.get_mut("returns"));
        let params = d.get_mut("params").and_then(V::as_array_mut);
        for p in params.into_iter().flatten() {
            fix(p.get_mut(1))
        }
        let fields = d.get_mut("fields").and_then(V::as_object_mut);
        for f in fields.into_iter().flat_map(|m| m.values_mut()) {
            fix(f.get_mut("type"))
        }
    }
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
pub fn visit<'a>(e: &'a V, f: &mut impl FnMut(&'a V)) {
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
    fn typ(&self, t: &str) -> Result<String, String> {
        let n = types::resolve(t, self.ex, 0)?;
        self.known(&n)?;
        Ok(n)
    }
    fn known(&self, n: &str) -> Result<(), String> {
        if let Some((base, arg)) = n.strip_suffix('>').and_then(|x| x.split_once('<')) {
            if base == "EntityRef" {
                return ensure(arr(&self.ex["entities"]).iter().any(|x| x == arg), "ENTITY");
            }
            self.known(arg)?;
            return ensure(
                base == "List" || base == "Optional" && !arg.starts_with("Optional<"),
                "GENERIC",
            );
        }
        ensure(
            types::primitive(n)
                || arr(&self.ex["nominalIds"]).iter().any(|x| x == n)
                || self.ex["records"][n].is_object()
                || self.ex["enums"][n].is_array(),
            "TYPE_UNKNOWN",
        )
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
            let ty = self.typ(s(t))?;
            let inner = ty.trim_end_matches('>').rsplit('<').next().unwrap();
            if self.ex["records"][inner].is_object() {
                self.check_record(inner, visiting, seen)?
            }
        }
        visiting.remove(n);
        seen.insert(n.to_owned());
        Ok(())
    }
    /// Paths in a record that hold a value of `key`'s type, nearest first.
    fn keys(&self, record: &str, key: &str) -> Result<Vec<String>, String> {
        let mut level = vec![(String::new(), record.to_owned())];
        for _ in 0..4 {
            let mut found = vec![];
            let mut next = vec![];
            for (prefix, record) in &level {
                for (n, t) in obj(&self.ex["records"][record]) {
                    let ty = self.typ(s(t))?;
                    let path = format!("{prefix}{n}");
                    if ty == key {
                        found.push(path)
                    } else if self.ex["records"][&ty].is_object() {
                        next.push((path + ".", ty))
                    }
                }
            }
            if !found.is_empty() {
                return Ok(found);
            }
            level = next;
        }
        Err(format!("FACT_KEY {record} has no {key}"))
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
                        .ok_or_else(|| format!("FIELD {f} of {ty}"))?,
                )?
            }
        }
        Ok((ty, steps))
    }
    fn read(&mut self, ctx: &Scope, n: &str, id: &str) -> Result<String, String> {
        let (ty, steps) = self.steps(ctx, n)?;
        for (record, field) in steps {
            self.record(record, field, id);
        }
        Ok(ty)
    }
    fn record(&mut self, record: String, field: String, id: &str) {
        self.reads.push(Read {
            record,
            field,
            rule: id.to_owned(),
            part: self.part,
        });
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
        let before = self.reads.len();
        let mut map = BTreeMap::new();
        for (a, p) in arr(&e[3]).iter().zip(params) {
            self.spend(a)?;
            let want = self.typ(s(&p[1]))?;
            self.expr(&mut a.clone(), ctx, id, &want)?;
            map.insert(s(&p[0]).to_owned(), a.clone());
        }
        self.reads.truncate(before);
        let ret = self.typ(s(&d["returns"]))?;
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
        let on = e[2].clone();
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
            let held = self.guards.len();
            if subject == "Bool"
                && let [only] = arr(&arm[0])
                && let Some(V::Bool(holds)) = decision::known(only, self.ex)
            {
                there(&on, holds, &mut self.guards)
            }
            let found = self.expr(&mut arm[1], ctx, id, &ty);
            self.guards.truncate(held);
            ty = found?;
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
        let list = self.plain(&mut e[2], ctx, id)?;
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
        let ty = self.plain(&mut args[0], ctx, id)?;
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
    /// The type of an operand that has to be there.
    fn plain(&mut self, e: &mut V, ctx: &Scope, id: &str) -> Result<String, String> {
        let ty = self.expr(e, ctx, id, "")?;
        match optional(&ty) {
            Some(inner) => self.unwrap(e, inner),
            None => Ok(ty),
        }
    }
    /// Read a value that may be missing, where the rule has made sure that it isn't.
    fn unwrap(&self, e: &mut V, inner: &str) -> Result<String, String> {
        ensure(
            self.deferred || self.guards.contains(e),
            &format!("UNCHECKED {}", decision::label(e)),
        )?;
        let held = e.take();
        *e = json!([inner, "call", "builtin.value", [held]]);
        Ok(inner.to_owned())
    }
    /// Whether an expression has a type of its own. A literal, or an enum member by
    /// itself, takes the one that is needed.
    fn typed(e: &V, ctx: &Scope) -> bool {
        match s(&e[1]) {
            "path" => ctx.contains_key(s(&e[2]).split('.').next().unwrap()),
            "field" | "call" | "else" | "+" | "-" | "*" => true,
            _ => false,
        }
    }
    /// `a else b` is a if it is there, and otherwise b. If b may be missing too, so
    /// may the result.
    fn fallback(&mut self, e: &mut V, ctx: &Scope, id: &str) -> Result<String, String> {
        self.features.insert("expressions");
        let first = self.expr(&mut e[2], ctx, id, "")?;
        let inner = optional(&first).ok_or_else(|| format!("ELSE_ALWAYS {first}"))?;
        let ty = if Self::typed(&e[3], ctx) {
            let ty = self.expr(&mut e[3], ctx, id, "")?;
            ensure(
                ty == inner || ty == first,
                &format!("TYPE expected {inner} got {ty}"),
            )?;
            ty
        } else if e[3] == json!(["?", "lit", null]) {
            self.expr(&mut e[3], ctx, id, &first)?
        } else {
            self.expr(&mut e[3], ctx, id, inner)?
        };
        let (a, b) = (e[2].take(), e[3].take());
        self.spend(&a)?;
        let read = if ty == first {
            a.clone()
        } else {
            json!([inner, "call", "builtin.value", [a]])
        };
        let test = json!(["Bool", "call", "builtin.present", [a]]);
        let arms = json!([
            [[["Bool", "lit", true]], read],
            [[["Bool", "lit", false]], b]
        ]);
        *e = json!([ty, "match", test, arms, null]);
        Ok(ty)
    }
    fn resolve_action(&self, n: &str) -> Result<(String, String), String> {
        let name = self.local(n);
        // An exclusion wins over a declaration, whether it is here or in the exports.
        let own = n.strip_prefix(&format!("{}.", self.module));
        let item = own.unwrap_or_else(|| self.short(n));
        ensure(
            !arr(&self.ex["excluded"]).iter().any(|x| x == item),
            &format!("ACTION_EXCLUDED {item}"),
        )?;
        let d = &self.decls[&name];
        if d["kind"] == "action" {
            return Ok((name, self.typ(s(&d["input"][1]))?));
        }
        let a = &self.ex["readActions"][self.short(n)];
        if a.is_object() {
            return Ok((self.foreign(n), self.typ(s(&a["input"]))?));
        }
        Err("NAME_UNKNOWN action".into())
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
                    self.read(ctx, &n, id)?
                } else if self.local_kind(&n) == "const" {
                    let name = self.local(&n);
                    *e = self.decls[&name]["body"].clone();
                    if self.decls[&name]["param"] == true {
                        self.used.entry(name).or_default().insert(id.to_owned());
                    }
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
                    .ok_or_else(|| format!("FIELD {field} of {record}"))?;
                let ty = self.typ(ty)?;
                self.record(record, field, id);
                ty
            }
            "match" => self.match_expr(e, ctx, id, expected)?,
            "else" => self.fallback(e, ctx, id)?,
            "any" | "all" | "count" | "sum" => self.collection(e, ctx, id)?,
            "+" | "-" | "*" => {
                self.features.insert("expressions");
                let left = self.plain(&mut e[2], ctx, id)?;
                let right = self.plain(&mut e[3], ctx, id)?;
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
            // What `x is known` stands for.
            "call" if n == "builtin.present" => {
                let ty = self.expr(&mut e[3][0], ctx, id, "")?;
                ensure(optional(&ty).is_some(), "OPTIONAL")?;
                "Bool".into()
            }
            "call" => {
                let local = self.local(&n);
                let d = &self.decls[&local];
                let f = &self.ex["functions"][self.short(&n)];
                let mut sig = vec![];
                let mut name = local.clone();
                let ret = match s(&d["kind"]) {
                    "fact" => {
                        sig.push(s(&d["input"][1]));
                        self.typ(s(&d["returns"]))?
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
                    _ if n == "fresh" => {
                        let fact = &e[3][0];
                        let called = s(&fact[2]);
                        ensure(
                            fact[1] != "call"
                                || !self.local_kind(called).is_empty()
                                || self.ex["functions"].get(called).is_some(),
                            &format!("NAME_UNKNOWN {called}"),
                        )?;
                        ensure(
                            fact[1] == "call" && self.local_kind(called) == "fact",
                            "FRESH_FACT",
                        )?;
                        name = "builtin.fresh".into();
                        sig.extend(["", "Duration"]);
                        "Bool".into()
                    }
                    _ => {
                        if matches!(
                            n.as_str(),
                            "known" | "present" | "value" | "verified" | "complete"
                        ) {
                            ensure(f.is_object(), &format!("REMOVED {n}"))?
                        }
                        ensure(f.is_object(), &format!("NAME_UNKNOWN {n}"))?;
                        name = self.foreign(&n);
                        sig.extend(arr(&f["args"]).iter().map(s));
                        self.typ(s(&f["returns"]))?
                    }
                };
                ensure(sig.len() == arr(&e[3]).len(), "ARITY")?;
                for (a, t) in e[3].as_array_mut().unwrap().iter_mut().zip(sig) {
                    let want = if t.is_empty() {
                        String::new()
                    } else {
                        self.typ(t)?
                    };
                    self.expr(a, ctx, id, &want)?;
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
            "not" => self.expr(&mut e[2], ctx, id, "Bool")?,
            "and" | "or" => {
                self.expr(&mut e[2], ctx, id, "Bool")?;
                // The right side only decides if the left one left it open.
                let held = self.guards.len();
                there(&e[2], op == "and", &mut self.guards);
                let right = self.expr(&mut e[3], ctx, id, "Bool");
                self.guards.truncate(held);
                right?
            }
            _ => {
                let left = if e[2][0] == "?" && e[2][1] == "lit" {
                    let right = self.expr(&mut e[3], ctx, id, "")?;
                    self.expr(&mut e[2], ctx, id, &right)?
                } else if !matches!(op.as_str(), "==" | "!=" | "in") {
                    let left = self.plain(&mut e[2], ctx, id)?;
                    self.expr(&mut e[3], ctx, id, &left)?;
                    left
                } else {
                    let left = self.expr(&mut e[2], ctx, id, "")?;
                    let base = optional(&left).unwrap_or(&left).to_owned();
                    let (want, plain) = if op == "in" {
                        (format!("List<{left}>"), format!("List<{base}>"))
                    } else {
                        (left.clone(), base.clone())
                    };
                    let right = if Self::typed(&e[3], ctx) {
                        self.expr(&mut e[3], ctx, id, "")?
                    } else if simple(&e[3]) {
                        self.expr(&mut e[3], ctx, id, &plain)?
                    } else {
                        self.expr(&mut e[3], ctx, id, &want)?
                    };
                    // A missing value isn't equal to anything, so `!=` would let it
                    // pass. If only one side may be missing, it has to be checked.
                    if right == want {
                        left
                    } else if right == plain {
                        self.unwrap(&mut e[2], &base)?
                    } else {
                        ensure(
                            optional(&right) == Some(&want),
                            &format!("TYPE expected {want} got {right}"),
                        )?;
                        self.unwrap(&mut e[3], &want)?;
                        left
                    }
                };
                ensure(
                    matches!(op.as_str(), "==" | "!=" | "in") || decision::ordered(&left),
                    "ORDER",
                )?;
                "Bool".into()
            }
        };
        if !expected.is_empty() && optional(&ty) == Some(expected) {
            e[0] = json!(ty);
            return self.unwrap(e, expected);
        }
        ensure(
            expected.is_empty() || ty == expected,
            &format!("TYPE expected {expected} got {ty}"),
        )?;
        e[0] = json!(ty);
        Ok(ty)
    }
    fn rules(&mut self, v: &mut V, ctx: &Scope, id: &str) -> Result<(), String> {
        for key in ["require", "prefer", "confirm"] {
            if let Some(xs) = v.get_mut(key).and_then(V::as_array_mut) {
                self.part = if key == "prefer" {
                    Part::Prefer
                } else {
                    Part::Rule
                };
                for r in xs {
                    let rid = s(&r[0]).to_owned();
                    if let Err(text) = self.expr(&mut r[1], ctx, &rid, "Bool") {
                        self.problems.push(Problem {
                            text,
                            rule: rid,
                            ..Default::default()
                        })
                    }
                }
            }
        }
        self.part = Part::Rule;
        if let Some(b) = v.get_mut("budget").and_then(V::as_object_mut) {
            for (k, e) in b {
                let ty = types::meter(k).ok_or_else(|| format!("UNIT {k} is not a budget"))?;
                let rule = format!("{id}.budget.{k}");
                let found = if k == "elapsedSeconds" && e[0] == "Duration" {
                    self.isolated(e, ctx, &rule, "Duration")
                        .and_then(|_| syntax::whole(&self.literal(e)))
                        .map(|seconds| *e = seconds)
                } else {
                    self.expr(e, ctx, &rule, ty).map(|_| ())
                };
                if let Err(text) = found {
                    self.problems.push(Problem {
                        text,
                        rule,
                        ..Default::default()
                    });
                    continue;
                }
                ensure(!s(&e[2]).starts_with('-'), "LIMIT")?;
            }
        }
        Ok(())
    }
    fn bind(&self, b: &mut V, ctx: &mut Scope) -> Result<(), String> {
        let ty = self.typ(s(&b[1]))?;
        ensure(
            ctx.insert(s(&b[0]).into(), ty.clone()).is_none(),
            &format!("SHADOW {}", s(&b[0])),
        )?;
        b[1] = json!(ty);
        Ok(())
    }
    fn lower(&mut self, id: &str, v: &mut V, global: &Scope) -> Result<(), String> {
        self.part = Part::Rule;
        let kind = s(&v["kind"]).to_owned();
        let mut ctx = if matches!(kind.as_str(), "action" | "goal") {
            global.clone()
        } else {
            Scope::new()
        };
        ctx.insert("context".into(), "Context".into());
        if v["input"].is_array() {
            self.bind(&mut v["input"], &mut ctx)?
        }
        match kind.as_str() {
            "function" => {
                let mut params = Scope::new();
                for p in v["params"].as_array_mut().unwrap() {
                    self.bind(p, &mut params)?
                }
                let ret = self.typ(s(&v["returns"]))?;
                self.deferred = true;
                let found = self.isolated(&mut v["body"], &params, id, &ret);
                self.deferred = false;
                return found.map(|_| ());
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
            "plan" => return self.plan(id, v, &ctx),
            "goal" => {
                let mut allowed = BTreeSet::new();
                for a in arr(&v["allow"]) {
                    ensure(
                        allowed.insert(self.local(self.short(s(&a["action"])))),
                        &format!("ALLOW_DUPLICATE {}", s(&a["action"])),
                    )?
                }
                for (i, a) in v["allow"].as_array_mut().unwrap().iter_mut().enumerate() {
                    let (name, ty) = self.resolve_action(s(&a["action"]))?;
                    a["action"] = json!(name);
                    let mut scope = ctx.clone();
                    if let Some(alias) = a["alias"].as_str() {
                        ensure(
                            scope.insert(alias.into(), ty).is_none(),
                            &format!("SHADOW {alias}"),
                        )?;
                    }
                    self.rules(a, &scope, &format!("{id}.allow.{}", i + 1))?;
                }
            }
            "strategy" => {
                let goal = self.local(s(&v["goal"]));
                ensure(self.decls[&goal]["kind"] == "goal", "GOAL")?;
                v["goal"] = json!(goal);
                v["graph"] = json!(self.symbol(s(&v["graph"]), "graphs")?)
            }
            "fact" => {
                let ty = self.typ(s(&v["returns"]))?;
                let src = self.symbol(s(&v["from"]), "issuers")?;
                ensure(self.ex["issuers"][self.short(&src)] == ty, "ISSUER")?;
                ensure(
                    self.ex["records"][&ty].is_object(),
                    &format!("FACT_KEY {ty} is not a record"),
                )?;
                if let Some(age) = v.get_mut("fresh") {
                    let clause = format!("{id}.fresh");
                    self.expr(age, &Scope::new(), &clause, "Duration")?;
                    let literal = self.literal(age);
                    ensure(literal[1] == "lit", "DURATION")?;
                    // The evaluator reads this wherever a rule reads the fact.
                    v["fresh"] = literal[2].clone()
                }
                v["keys"] = json!(self.keys(&ty, s(&v["input"][1]))?);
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
                    v["issuer"] = json!(src);
                    ctx = after;
                } else {
                    for x in v["requires"].as_array_mut().unwrap() {
                        *x = json!(self.foreign(s(x)))
                    }
                    set(&mut v["requires"])?;
                    set(&mut v["effect"])?;
                    validate_action(v)?;
                    let input = v["input"].clone();
                    for (i, a) in v["approval"].as_array_mut().unwrap().iter_mut().enumerate() {
                        let rid = engine::approval_id(id, i, a);
                        if a.get("quorum").is_some() {
                            self.features.insert("identityApprovals");
                            engine::quorum(a)?;
                        }
                        self.part = Part::Approval;
                        a["role"] = json!(self.symbol(s(&a["role"]), "roles")?);
                        self.expr(&mut a["when"], &ctx, &rid, "Bool")?;
                        if let Some(mentions) = a.get_mut("mention").and_then(V::as_array_mut) {
                            self.features.insert("mentions");
                            for m in mentions {
                                let rid = s(&m[0]).to_owned();
                                self.expr(&mut m[1], &ctx, &rid, "Bool")?;
                            }
                        }
                        self.expr(&mut a["expires"], &ctx, &rid, "Duration")?;
                        a["expires"] = self.literal(&a["expires"]);
                        ensure(a["expires"][1] == "lit", "DURATION")?;
                        self.binding(a, &input, &ctx)?;
                        set(&mut a["bind"])?;
                        self.part = Part::Bind;
                        for p in arr(&a["bind"]) {
                            self.read(&ctx, s(p), &format!("{rid}.bind"))?;
                        }
                    }
                    self.part = Part::Acquire;
                    for (i, a) in v["acquire"].as_array_mut().unwrap().iter_mut().enumerate() {
                        self.expr(a, &ctx, &format!("{id}.acquire.{}", i + 1), "Claim")?;
                    }
                    self.proofs(v)?;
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
        self.rules(v, &ctx, id)?;
        Ok(())
    }
    /// One record answers every proof, so each must ask the same issuer about it.
    fn proofs(&self, action: &V) -> Result<(), String> {
        let proofs = arr(&action["confirm"]).iter().map(|r| s(&r[1][2]));
        let issuers: BTreeSet<_> = proofs
            .map(|name| self.foreign(s(&self.decls[&self.local(name)]["issuer"])))
            .collect();
        let names: Vec<_> = issuers.into_iter().collect();
        ensure(
            names.len() < 2,
            &format!("PROOF_ISSUER {}", names.join(", ")),
        )
    }
    /// Type check an expression that is not a rule, so it has no consumers.
    fn isolated(&mut self, e: &mut V, ctx: &Scope, id: &str, ty: &str) -> Result<String, String> {
        let before = self.reads.len();
        let ty = self.expr(e, ctx, id, ty)?;
        self.reads.truncate(before);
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
                let ty = self.typ(s(&input[1]))?;
                let fields = obj(&self.ex["records"][&ty]).keys();
                a["bind"] = fields.map(|f| json!(format!("{root}.{f}"))).collect();
                a.as_object_mut().unwrap().remove("mode");
                return Ok(());
            }
            "" => return Ok(()),
            "contract" => {
                let named = s(&a["contract"]);
                let name = self.local(named);
                let c = &self.decls[&name];
                ensure(
                    c["kind"] == "contract",
                    &format!("NAME_UNKNOWN contract {named}"),
                )?;
                ensure(
                    self.typ(s(&c["input"][1]))? == self.typ(s(&input[1]))?,
                    "CONTRACT_TYPE",
                )?;
                let own = format!("{}.", s(&c["input"][0]));
                self.terms(
                    &c["bind"],
                    s(&c["input"][0]),
                    &Scope::from([(s(&c["input"][0]).into(), self.typ(s(&c["input"][1]))?)]),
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
            let ty = self.typ(exported[n].as_str().ok_or(&*mismatch)?)?;
            if let Some(t) = f.get("type") {
                ensure(ty == self.typ(s(t))?, &mismatch)?;
            }
            f["type"] = json!(ty);
            if let Some(uses) = f.get_mut("uses") {
                set(uses)?;
                let known = |w: &V| {
                    let mut all =
                        "policy approval ranking disclosure effect model reviewer log export"
                            .split(' ');
                    all.any(|k| w == k)
                };
                ensure(
                    arr(uses).iter().all(known),
                    &format!("FIELD_ATTRIBUTE {n} uses"),
                )?;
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
        if v["unique"] == true {
            self.features.insert("uniqueDecisions");
        }
        let mut ctx = Scope::new();
        self.bind(&mut v["input"], &mut ctx)?;
        ensure(
            self.ex["records"][s(&v["input"][1])].is_object(),
            "TYPE_UNKNOWN",
        )?;
        for key in ["returns", "otherwise"] {
            v[key] = v.get(key).cloned().unwrap_or(V::Null)
        }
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
        if v["returns"].is_string() {
            let ty = self.typ(s(&v["returns"]))?;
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
    /// A plan names actions the goal allows. If a step fails, what came before it
    /// has to be undone, so every step but the last needs a way back.
    fn plan(&mut self, id: &str, v: &mut V, ctx: &Scope) -> Result<(), String> {
        self.features.insert("plans");
        let decls = self.decls;
        let (_, goal) = engine::only(decls, "goal")?;
        let asked = self.typ(s(&goal["input"][1]))?;
        ensure(v["input"][1] == asked, &format!("PLAN_INPUT {asked}"))?;
        let allowed: BTreeSet<String> = arr(&goal["allow"])
            .iter()
            .map(|a| self.local(s(&a["action"])))
            .collect();
        let steps = v["steps"].as_array_mut().ok_or("PLAN_STEPS")?;
        let count = steps.len();
        ensure((2..=16).contains(&count), "PLAN_STEPS")?;
        let mut done = BTreeSet::new();
        let mut undone = BTreeSet::new();
        for (i, step) in steps.iter_mut().enumerate() {
            ensure(
                !step[2].is_null() || i + 1 == count,
                &format!("PLAN_STRANDED {}", s(&step[0])),
            )?;
            for k in [1usize, 2] {
                if step[k].is_null() {
                    continue;
                }
                let action = self.local(s(&step[k]));
                let writes = arr(&decls[&action]["effect"]).iter().any(|e| e == "write");
                ensure(
                    allowed.contains(&action) && writes,
                    &format!("PLAN_ACTION {}", s(&step[k])),
                )?;
                step[k] = json!(action);
                if k == 1 {
                    done.insert(action);
                } else {
                    undone.insert(action);
                }
            }
        }
        if let Some(both) = done.intersection(&undone).next() {
            return Err(format!("PLAN_UNDO {both}"));
        }
        for (meter, limit) in v["budget"].as_object_mut().ok_or("LIMIT")? {
            ensure(
                matches!(meter.as_str(), "spend" | "liability"),
                &format!("PLAN_BUDGET {meter}"),
            )?;
            self.isolated(limit, ctx, id, "USD")?;
        }
        let role = self.symbol(s(&v["approval"]["role"]), "roles")?;
        v["approval"]["role"] = json!(role);
        let expires = &mut v["approval"]["expires"];
        self.isolated(expires, ctx, id, "Duration")?;
        *expires = self.literal(expires);
        ensure(expires[1] == "lit", "DURATION")?;
        if !v["undo"].is_null() {
            ensure(!undone.is_empty(), "PLAN_UNDO nothing to undo")?;
            self.isolated(&mut v["undo"], ctx, id, "USD")?;
        }
        Ok(())
    }
    /// A decision sees only its input. Facts and evidence belong in that record.
    fn pure(&self, e: &V) -> Result<(), String> {
        let mut bad = None;
        visit(e, &mut |x| {
            let n = s(&x[2]);
            if x[1] == "call"
                && !n
                    .strip_prefix("builtin.")
                    .is_some_and(|n| matches!(n, "present" | "value") || builtin(n, "value"))
            {
                bad = Some(n)
            }
        });
        bad.map_or(Ok(()), |n| Err(format!("DECISION_IMPURE {n}")))
    }
    /// Material terms must cover whatever defines the effect being approved. The
    /// fingerprint hashes the terms of every approval on the action together, so
    /// they are checked together. One approval that binds everything covers all.
    fn check_material(&self, action: &V, manifest: &V, decls: &V) -> Result<(), String> {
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
            let proof = &decls[s(&rule[1][2])];
            for r in arr(&proof["require"]) {
                need(&mut shared, &r[1], s(&proof["input"][0]))
            }
        }
        // The approval covers the arguments of each claim by itself.
        let claimed: Vec<_> = arr(&action["acquire"])
            .iter()
            .flat_map(|c| arr(&c[3]))
            .filter(|a| a[1] == "path")
            .map(|a| s(&a[2]))
            .collect();
        shared.retain(|n| !claimed.iter().any(|c| within(n, c)));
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
        }
        let bound: Vec<_> = approvals
            .iter()
            .flat_map(|a| arr(&a["bind"]))
            .map(s)
            .collect();
        let missing: Vec<_> = shared
            .into_iter()
            .filter(|n| !bound.iter().any(|b| within(n, b)))
            .collect();
        ensure(
            missing.is_empty(),
            &format!("APPROVAL_MATERIAL omits {}", missing.join(", ")),
        )
    }
    /// A money budget needs a field that says how much an action spends.
    fn check_metered(&self, id: &str, manifest: &V, goal: &V, decls: &V) -> Result<(), String> {
        let record = &self.ex["records"][s(&decls[id]["input"][1])];
        let amounts = obj(&manifest["amounts"]);
        for (meter, field) in amounts {
            ensure(
                matches!(meter.as_str(), "spend" | "liability") && record[s(field)] == "USD",
                &format!("BUDGET_AMOUNT {meter}"),
            )?
        }
        if !arr(&decls[id]["effect"]).iter().any(|e| e == "write") {
            return Ok(());
        }
        let own = arr(&goal["allow"]).iter().filter(|a| a["action"] == id);
        for owner in own.chain([goal]) {
            for meter in ["spend", "liability"] {
                ensure(
                    owner["budget"].get(meter).is_none() || amounts.contains_key(meter),
                    &format!("BUDGET_UNMETERED {meter} {id}"),
                )?
            }
        }
        Ok(())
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
        }
        Ok(())
    }
    fn check_reads(&self) -> Result<(), String> {
        for x in &self.reads {
            let (record, field, rule) = (&x.record, &x.field, &x.rule);
            let f = &self.fields[record][field];
            let needed = match x.part {
                Part::Prefer => "ranking",
                Part::Approval | Part::Bind => "approval",
                Part::Acquire => continue,
                Part::Rule => "policy",
            };
            ensure(
                f.get("uses")
                    .is_none_or(|u| arr(u).iter().any(|x| x == needed)),
                &format!("FIELD_USE {record}.{field} {needed} {rule}"),
            )?;
        }
        Ok(())
    }
}
/// Whether a path is this one or a part of it.
fn within(path: &str, whole: &str) -> bool {
    let rest = path.strip_prefix(whole);
    rest.is_some_and(|r| r.is_empty() || r.starts_with('.'))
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

/// Fill in what the connectors' manifests and the evidence say about each action.
fn defaults(decls: &mut V, ex: &V, module: &str) -> Result<(), Problem> {
    let prefix = format!("{module}.");
    let actions: Vec<_> = obj(decls)
        .iter()
        .filter(|(_, d)| d["kind"] == "action")
        .map(|(id, _)| id.clone())
        .collect();
    for id in &actions {
        let problem = |text: String| Problem {
            text,
            rule: id.clone(),
            ..Default::default()
        };
        let name = id.rsplit('.').next().unwrap();
        let found: Vec<_> = obj(&ex["connectors"])
            .iter()
            .filter_map(|(m, c)| match c["implementations"].as_object() {
                Some(map) => map
                    .iter()
                    .find(|(_, a)| *a == id)
                    .map(|(i, _)| (m, json!(i))),
                None if actions.len() == 1 => Some((m, c["implementation"].clone())),
                None => None,
            })
            .collect();
        let [(manifest, implementation)] = found.as_slice() else {
            return Err(problem(format!(
                "BINDING_REQUIRED {} manifests could serve {name}",
                found.len()
            )));
        };
        let connector = format!("{module}.connector.{manifest}");
        decls[&connector] = json!({"kind":"connector","manifest":manifest});
        decls[format!("{module}.binding.{name}")] = json!({"kind":"binding","action":id,"connector":connector,"implementation":implementation});
        let manifest = &ex["connectors"][*manifest];
        let write = arr(&manifest["effect"]).iter().any(|e| e == "write");
        let requires = manifest.get("requires").cloned().unwrap_or(json!([]));
        let execution = json!({"profile":manifest["profile"],"maxAttempts":"1","retries":"0","onUnknown":if write {"reconcile"} else {"stop"}});

        // The proof says what the action observes, and is given the action's own two.
        let mut observes = V::Null;
        let mut confirm = decls[id]["confirm"].clone();
        let input = s(&decls[id]["input"][0]).to_owned();
        for rule in confirm.as_array_mut().into_iter().flatten() {
            let called = s(&rule[1][2]);
            let proof = &decls[if called.starts_with(&prefix) {
                called.to_owned()
            } else {
                format!("{prefix}{called}")
            }];
            if proof["kind"] != "evidence" {
                return Err(Problem {
                    text: format!("NAME_UNKNOWN evidence {called}"),
                    rule: s(&rule[0]).into(),
                    ..Default::default()
                });
            }
            if observes.is_null() {
                observes = proof["observes"].clone();
                if observes[0] == *input {
                    observes[0] = json!(if input == "record" {
                        "receipt"
                    } else {
                        "record"
                    })
                }
            }
            rule[1][3] = json!([["?", "path", input], ["?", "path", observes[0]]]);
        }
        let d = &mut decls[id];
        d["observes"] = observes;
        d["confirm"] = confirm;
        d["effect"] = manifest["effect"].clone();
        d["execution"] = execution;
        d["requires"] = requires;
    }
    Ok(())
}

pub fn compile(r: &V) -> Res {
    match build(r, graph::validate) {
        Ok((bundle, _)) => Ok(bundle),
        Err(problems) => Ok(diagnose::report(r, &problems.0)),
    }
}
/// Judge a program's graph, including one that `compile` refuses.
pub fn verify(r: &V) -> Res {
    let prepare = |_: &str, g: &mut V, ex: &V, decls: &V| {
        graph::prepare(g, ex, decls).map_err(|text| Problem {
            text,
            ..Default::default()
        })
    };
    match build(r, prepare) {
        Ok((bundle, full)) => explore::report(r, full.as_ref().unwrap_or(&r["exports"]), &bundle),
        Err(problems) => Ok(diagnose::report(r, &problems.0)),
    }
}
pub struct Problems(pub Vec<Problem>);
impl From<String> for Problems {
    fn from(text: String) -> Self {
        Problems(vec![Problem {
            text,
            rule: String::new(),
            ..Default::default()
        }])
    }
}
impl From<&str> for Problems {
    fn from(text: &str) -> Self {
        text.to_owned().into()
    }
}
impl From<Problem> for Problems {
    fn from(p: Problem) -> Self {
        Problems(vec![p])
    }
}
/// The compiled program and, if it uses a standard workflow, the exports with that
/// workflow added.
fn build(
    r: &V,
    check: impl Fn(&str, &mut V, &V, &V) -> Result<(), Problem>,
) -> Result<(V, Option<V>), Problems> {
    let module = s(&r["module"]);
    let own = &r["exports"];
    let pkg = s(&own["module"]);
    let lock = &r["lock"];
    ensure(
        !module.is_empty()
            && !pkg.is_empty()
            && lock[pkg]["version"] == own["version"]
            && lock[pkg]["semanticDigest"] == digest(own),
        "LOCK_MISMATCH",
    )?;
    let mut ast =
        syntax::parse(module, s(&r["source"]), s(&r["file"]), &r["includes"]).map_err(Problems)?;
    ensure(ast["imports"] == json!([pkg]), &format!("IMPORT {pkg}"))?;
    let set = params::resolve(&mut ast, &r["parameters"], module).map_err(Problems)?;
    entities(&mut ast["decls"], own);
    let full = workflow::install(&mut ast["decls"], own)?;
    let ex = full.as_ref().unwrap_or(own);
    let written = ast["decls"].clone();
    defaults(&mut ast["decls"], ex, module)?;
    if let Some(files) = r.get("restrictions") {
        syntax::restrict(module, &mut ast, files)?;
    }
    if syntax::expand(s(&r["source"]))?.is_some() {
        let shop = engine::manifest(&format!("{module}.PlaceOrder"), &ast["decls"], ex)?;
        let fields = arr(&shop["permittedFields"]);
        ensure(
            shop["amounts"]["spend"] == "total"
                && shop["costs"]["writes"] == "1"
                && arr(&shop["effect"]).iter().any(|x| x == "write")
                && fields.len() == 2
                && fields.contains(&json!("item"))
                && fields.contains(&json!("quantity"))
                && [
                    "AtomicGuard",
                    "AuthoritativeProof",
                    "IntentCoverage",
                    "OperationLookup",
                ]
                .iter()
                .all(|cap| arr(&shop["requires"]).contains(&json!(format!("{pkg}.{cap}")))),
            "PURCHASE_MANIFEST",
        )?;
    }
    let mut decls = ast["decls"].clone();
    let mut env = Env {
        ex,
        decls: &ast["decls"],
        module,
        pkg,
        reads: vec![],
        part: Part::Rule,
        features: BTreeSet::new(),
        fields: json!({}),
        checks: vec![],
        problems: vec![],
        guards: vec![],
        deferred: false,
        used: BTreeMap::new(),
        copied: 0,
    };
    env.check_cycles()?;
    let mut seen = BTreeSet::new();
    for name in obj(&ex["records"]).keys() {
        env.check_record(name, &mut BTreeSet::new(), &mut seen)?
    }
    for (name, c) in obj(&ex["constants"]) {
        let ty = env.typ(s(&c[0]))?;
        types::check(&c[1], &ty, ex, &V::Null).map_err(|_| format!("CONSTANT {name}"))?
    }
    let mut global = Scope::new();
    global.insert("history".into(), "History".into());
    let goals: Vec<_> = obj(env.decls)
        .iter()
        .filter(|(_, v)| v["kind"] == "goal")
        .collect();
    if let Some((id, _)) = goals.get(1) {
        return Err(Problem {
            text: format!("GOAL_MULTIPLE {}", goals.len()),
            rule: id.to_string(),
            ..Default::default()
        }
        .into());
    }
    let (goal_id, goal) = *goals.first().ok_or("GOAL")?;
    for (name, f) in obj(&ex["functions"]) {
        ensure(name != "fresh", &format!("SHADOW {name}"))?;
        let hash = digest(&json!([name, f["args"], f["behavior"]]));
        ensure(
            f["implementationDigest"] == hash && PRIMITIVES.get(&hash).is_some(),
            "PRIMITIVE_DIGEST",
        )?;
    }
    let mut root = Scope::new();
    env.bind(&mut goal["input"].clone(), &mut root)?;
    let ty = env.path(&root, s(&goal["subject"]))?;
    ensure(ty.starts_with("EntityRef<"), "SUBJECT")?;
    global.insert("subject".into(), ty);
    for id in obj(&decls).keys() {
        let name = id.strip_prefix(&format!("{module}.")).ok_or("MODULE")?;
        if ["functions", "constants", "readActions", "issuers", "graphs"]
            .iter()
            .any(|k| own[*k].get(name).is_some())
        {
            return Err(Problem {
                text: format!("SHADOW {name}"),
                rule: id.clone(),
                ..Default::default()
            }
            .into());
        }
    }
    let mut checks = vec![];
    let mut graphs = json!({});
    for (id, v) in decls.as_object_mut().unwrap() {
        if let Err(text) = env.lower(id, v, &global) {
            env.problems.push(Problem {
                text,
                rule: id.clone(),
                ..Default::default()
            });
            continue;
        }
        checks.push(json!({"rule":id,"code":"TYPE_CHECK","result":"PROVEN","owner":"compiler","point":"build"}));
        if v["kind"] == "strategy" {
            let name = s(&v["graph"]);
            graphs[name] = ex["graphs"][env.short(name)].clone();
        }
        if matches!(s(&v["kind"]), "action" | "fact" | "evidence") {
            checks.push(json!({"rule":id,"code":"PROVIDER_REQUIRED","result":"RUNTIME_CHECK","owner":"host","point":"activate"}))
        }
    }
    if !env.problems.is_empty() {
        return Err(Problems(env.problems));
    }
    let spans = ast["sourceMap"].clone();
    let messages = ast["messages"].clone();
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
            let about = |text: String| Problem {
                text,
                rule: id.clone(),
                ..Default::default()
            };
            let goal = &decls[goal_id];
            env.check_metered(id, manifest, goal, &decls)
                .and_then(|_| env.check_material(v, manifest, &decls))
                .and_then(|_| env.check_fields(v, manifest))
                .map_err(about)?;
        }
    }
    for (id, v) in obj(&decls).iter().filter(|(_, d)| d["kind"] == "plan") {
        plan::check(v, &decls, ex).map_err(|text| Problem {
            text,
            rule: id.clone(),
            ..Default::default()
        })?;
    }
    if obj(&graphs).is_empty() {
        checks.push(json!({"rule":goal_id,"code":"GRAPH_ABSENT","result":"RUNTIME_CHECK","owner":"host","point":"run"}));
    }
    for (name, g) in graphs.as_object_mut().unwrap() {
        if own["graphs"].get(env.short(name)).is_some() {
            check(name, g, ex, &decls)?;
            continue;
        }
        // A standard workflow is named after its strategy, so errors can point there.
        let id = env.local(env.short(name));
        workflow::budget(g, &decls).map_err(|text| Problem {
            text,
            rule: format!("{id}.use"),
            ..Default::default()
        })?;
        check(name, g, ex, &decls).map_err(|p| Problem { rule: id, ..p })?
    }
    ensure(depth(&decls) <= 100, "NESTING")?;
    let mut features = env.features;
    features.extend(["claims", "graph", "typedEvidence"]);
    if r.get("restrictions").is_some() {
        features.insert("restrictions");
    }
    if let Some(strict) = r.get("strictArithmetic") {
        ensure(strict.is_boolean(), "STRICT_ARITHMETIC")?;
        if strict == true {
            features.insert("strictArithmetic");
        }
    }
    if set.is_some() {
        features.insert("parameters");
    }
    if !obj(&graphs).is_empty() {
        features.insert("graphContracts");
    }
    checks.append(&mut env.checks);
    checks.extend(lint::review(&written, &decls, ex, module)?);
    checks.extend(lint::unexplained(&messages, &decls));
    checks.extend(lint::mixed(&ast["mixed"]));
    let mut unasked = ast["unasked"].clone();
    if let Some(review) = r.get("review")
        && review["sourceDigest"] == digest(&r["source"])
    {
        lint::answers(review, ex, &decls, &mut env.fields, &mut unasked)?;
    }
    checks.extend(lint::unanswered(&decls, ex, &env.fields, &unasked, module));
    let language = syntax::LANGUAGE;
    let mut program = json!({"language":language,"ir":language,"minimum":language,"features":features,"packages":{(pkg):digest(own)},"decls":decls,"graphs":graphs});
    let mut sources = V::Null;
    if let Some((values, origins)) = set {
        program["parameters"] = values;
        sources = origins;
        for (id, rules) in env.used {
            // Whatever a definition is built from shows up in the rules that use it.
            let rules: Vec<_> = rules
                .into_iter()
                .filter(|r| {
                    let kind = s(&ast["decls"][r]["kind"]);
                    !matches!(kind, "function" | "const" | "fact")
                })
                .collect();
            sources[&id]["rules"] = json!(rules);
        }
    }
    let mut bundle = json!({"semantic":program,"sourceMap":spans,"semanticDigest":digest(&program),"lockDigest":digest(lock),"checks":checks});
    if !obj(&env.fields).is_empty() {
        bundle["fields"] = env.fields;
    }
    if !obj(&messages).is_empty() {
        bundle["messages"] = messages;
    }
    if !sources.is_null() {
        bundle["parameterSources"] = sources;
    }
    if unasked.is_object() {
        bundle["unasked"] = unasked;
    }
    Ok((bundle, full))
}
