use crate::*;
use chrono::{NaiveDate, NaiveDateTime};
use regex::Regex;
use std::sync::LazyLock;
mod newer;
mod suite;
pub use newer::SCALARS;
pub use suite::suite;

static TOKEN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"\A(?:[ \t\n]+|\r\n|[A-Za-z_][a-zA-Z0-9_]*|\$?-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:ms|[smhd])?|"(?:[^"\\\x00-\x1f]|\\.)*"|=>|[=!<>]=|[{}(),.\[\]:<>=+*-])"#).unwrap()
});
/// Byte length of the comment that opens `source`, or `None` if it opens with code.
/// Block comments may span lines and don't nest. They end at the first `*/`.
fn comment(source: &str) -> Result<Option<usize>, String> {
    if source.starts_with("//") {
        return Ok(Some(source.find(['\n', '\r']).unwrap_or(source.len())));
    }
    match source.strip_prefix("/*") {
        Some(body) => {
            let close = body.find("*/").ok_or("UNTERMINATED_COMMENT")?;
            Ok(Some(close + 4))
        }
        None => Ok(None),
    }
}
const RESERVED: &str = "language import goal for subject apply allow as prohibit invariant require prefer track policy approval before when strategy graph fact returns from evidence observes issuer budget confirm action effect authority acquire execution profile maxAttempts retries onUnknown requires bind expires uses claim suppress connector manifest binding implementation List Optional EntityRef true false date instant none or and not in test given inject at run expect history input candidate observation context function const let match decision otherwise";

pub fn literal(token: &str) -> Res {
    if token.starts_with('"') {
        return Ok(json!([
            "Text",
            "lit",
            serde_json::from_str::<String>(token).map_err(|_| "BAD_STRING")?
        ]));
    }
    if matches!(token, "true" | "false") {
        return Ok(json!(["Bool", "lit", token == "true"]));
    }
    if token == "none" {
        return Ok(json!(["?", "lit", null]));
    }
    let num = token.trim_start_matches('$');
    if token.ends_with(|c: char| c.is_ascii_alphabetic()) {
        let n = token.trim_end_matches(|c: char| c.is_ascii_alphabetic());
        let unit = match &token[n.len()..] {
            "ms" => 1,
            "s" => 1000,
            "m" => 60000,
            "h" => 3600000,
            "d" => 86400000,
            _ => return Err("UNIT".into()),
        };
        let ms = n
            .parse::<i64>()
            .ok()
            .and_then(|v| v.checked_mul(unit))
            .filter(|v| *v > 0)
            .ok_or("DURATION")?;
        return Ok(json!(["Duration", "lit", ms.to_string()]));
    }
    let ty = if token.starts_with('$') {
        "USD"
    } else if num.contains('.') {
        "Decimal"
    } else {
        "Int64"
    };
    if ty == "Int64" {
        return Ok(json!([
            ty,
            "lit",
            num.parse::<i64>().map_err(|_| "INTEGER")?.to_string()
        ]));
    }
    let raw = if num.contains('.') {
        num.trim_end_matches('0').trim_end_matches('.')
    } else {
        num
    };
    ensure(
        raw.trim_start_matches('-')
            .replace('.', "")
            .trim_start_matches('0')
            .len()
            <= 38
            && raw.split_once('.').is_none_or(|(_, s)| s.len() <= 18),
        "PRECISION",
    )?;
    let raw = json!(if raw == "-0" { "0" } else { raw });
    ensure(types::valid(ty, &raw), "CENTS")?;
    Ok(json!([ty, "lit", raw]))
}

/// The language a file is in unless it names another.
pub const LANGUAGE: &str = "2.0";
/// Every language this compiler reads, oldest first. A file names one to be refused
/// by a compiler that would read it differently.
pub const LANGUAGES: [&str; 2] = [LANGUAGE, "2.1"];
/// Words that start a declaration.
const DECLARATIONS: &str = "goal plan policy strategy fact claim function const record contract decision connector binding evidence action";
/// Words that start a declaration from language 2.1 on.
const NEWER: &str = "param requirement";
/// Declarations that modules can share by including a file.
const SHARED: &str = "const function fact claim evidence";
/// Attributes accepted after a record field.
const ATTRIBUTES: &str =
    "description unit unchecked source trust freshness uses example counterexample";
/// Upper bound on syntax nodes copied while expanding names in one file.
pub const EXPANSION: usize = 65536;

pub fn nodes(e: &V) -> usize {
    match e {
        V::Array(a) => 1 + a.iter().map(nodes).sum::<usize>(),
        _ => 1,
    }
}
/// Read `fields` from `value`, extending a path instead of nesting where possible.
pub fn project(mut value: V, fields: &[&str]) -> V {
    if fields.is_empty() {
        return value;
    }
    if value[1] == "path" {
        value[2] = json!(format!("{}.{}", s(&value[2]), fields.join(".")));
        return value;
    }
    fields
        .iter()
        .fold(value, |v, f| json!(["?", "field", v, f]))
}

/// A name visible in the current block and what it stands for.
struct Local {
    name: String,
    value: V,
    used: bool,
}
/// Where two dots, or a dot and a name, may follow a number.
#[derive(Clone, Copy, PartialEq)]
enum Dots {
    Never,
    Range,
    Any,
}
struct Parser<'a> {
    /// The language this file is read as.
    language: &'static str,
    ts: Vec<(&'a str, usize, usize)>,
    i: usize,
    file: &'a str,
    source: &'a str,
    spans: V,
    /// What each rule tells a customer it refuses. Published beside the program.
    messages: V,
    /// Why nobody is asked before an action, for whoever reviews the policy.
    unasked: V,
    /// Rules that mix `and` with `or` and leave it to the reader which goes first.
    mixed: BTreeSet<String>,
    rule: String,
    /// The clause being read, or nothing outside of one.
    clause: String,
    /// The operator that joined the last expression, unless parentheses close it off.
    joined: &'a str,
    /// Each action a goal has a block of its own for.
    own: BTreeSet<String>,
    locals: Vec<Local>,
    /// Inside a function, where only parameters and constants resolve.
    closed: bool,
    copied: usize,
}
impl<'a> Parser<'a> {
    fn peek(&self) -> &'a str {
        self.ts[self.i].0
    }
    fn pop(&mut self) -> Result<&'a str, String> {
        let x = self.peek();
        ensure(!x.is_empty(), "UNEXPECTED_EOF")?;
        self.i += 1;
        Ok(x)
    }
    fn take(&mut self, x: &str) -> bool {
        if self.peek() == x {
            self.i += 1;
            true
        } else {
            false
        }
    }
    fn want(&mut self, x: &str) -> Result<(), String> {
        if self.take(x) {
            Ok(())
        } else {
            Err(self.expected(x))
        }
    }
    fn expected(&self, what: &str) -> String {
        let found = match self.peek() {
            "" => "the end of the file",
            t => t,
        };
        format!("SYNTAX expected {what} but found {found}")
    }
    fn word(&mut self) -> Result<&'a str, String> {
        let x = self.pop()?;
        ensure(
            x.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_'),
            "NAME_EXPECTED",
        )?;
        Ok(x)
    }
    fn name(&mut self) -> Result<&'a str, String> {
        let n = self.word()?;
        // The compiler names collection variables `_item0`, `_item1` and so on.
        ensure(
            !RESERVED.split_whitespace().any(|k| k == n) && !n.starts_with("_item"),
            "RESERVED",
        )?;
        Ok(n)
    }
    /// Introduce a name. Shadowing is rejected, so expanding a `let` cannot capture.
    fn declare(&mut self, name: &str, value: V, used: bool) -> Result<(), String> {
        ensure(!self.locals.iter().any(|l| l.name == name), "SHADOW")?;
        self.locals.push(Local {
            name: name.to_owned(),
            value,
            used,
        });
        Ok(())
    }
    fn declare_binder(&mut self, binder: &V) -> Result<(), String> {
        let n = s(&binder[0]).to_owned();
        self.declare(&n, json!(["?", "path", n]), true)
    }
    /// Leave a block. Every `let` must be used, which also guarantees it was type checked.
    fn close(&mut self, mark: usize) -> Result<(), String> {
        let unused = self.locals[mark..].iter().find(|l| !l.used);
        let error = unused.map(|l| format!("LET_UNUSED {}", l.name));
        self.locals.truncate(mark);
        error.map_or(Ok(()), Err)
    }
    fn binding(&mut self) -> Result<(), String> {
        let name = self.name()?;
        self.want("=")?;
        let value = self.expression()?;
        self.declare(name, value, false)
    }
    fn resolve(&mut self, n: String) -> Res {
        let mut parts = n.split('.');
        let root = parts.next().unwrap();
        if let Some(l) = self.locals.iter_mut().find(|l| l.name == root) {
            l.used = true;
            self.copied += nodes(&l.value);
            ensure(self.copied <= EXPANSION, "EXPANSION_LIMIT")?;
            return Ok(project(l.value.clone(), &parts.collect::<Vec<_>>()));
        }
        Ok(json!(["?", if self.closed { "const" } else { "path" }, n]))
    }
    fn reference(&mut self) -> Result<String, String> {
        let mut n = self.word()?.to_owned();
        while self.take(".") {
            n.push('.');
            n.push_str(self.word()?)
        }
        Ok(n)
    }
    fn path(&mut self) -> Result<String, String> {
        let n = self.reference()?;
        ensure(n.contains('.'), "PATH")?;
        Ok(n)
    }
    fn typ(&mut self, d: u8) -> Result<String, String> {
        ensure(d < 16, "NESTING")?;
        if matches!(self.peek(), "Optional" | "List" | "EntityRef") {
            let t = self.pop()?;
            self.want("<")?;
            let inner = self.typ(d + 1)?;
            self.want(">")?;
            Ok(format!("{t}<{inner}>"))
        } else {
            self.reference()
        }
    }
    fn binder(&mut self) -> Res {
        let n = self.name()?;
        self.want(":")?;
        Ok(json!([n, self.typ(0)?]))
    }
    fn count(&mut self, positive: bool) -> Result<&'a str, String> {
        self.fixed()?;
        let x = self.pop()?;
        ensure(
            x.parse::<i64>().is_ok_and(|i| i >= positive as i64) && !x.starts_with('-'),
            "COUNT",
        )?;
        Ok(x)
    }
    fn args(&mut self, end: &str, d: u8) -> Res {
        let mut a = vec![];
        if !self.take(end) {
            loop {
                a.push(self.expr(0, d + 1)?);
                if self.take(end) {
                    break;
                }
                self.want(",")?
            }
        }
        Ok(json!(a))
    }
    fn match_expr(&mut self, d: u8) -> Res {
        let subject = self.expr(0, d + 1)?;
        self.want("{")?;
        let mut arms = vec![];
        let mut fallback = V::Null;
        while !self.take("}") {
            ensure(fallback.is_null(), "MATCH_UNREACHABLE")?;
            if self.take("otherwise") {
                self.want("=>")?;
                fallback = self.expr(0, d + 1)?;
            } else {
                let mut patterns = vec![self.expr(3, d + 1)?];
                while self.take("or") {
                    patterns.push(self.expr(3, d + 1)?)
                }
                self.want("=>")?;
                arms.push(json!([patterns, self.expr(0, d + 1)?]));
            }
            if !self.take(",") {
                self.want("}")?;
                break;
            }
        }
        ensure(!arms.is_empty(), "EMPTY")?;
        Ok(json!(["?", "match", subject, arms, fallback]))
    }
    /// `any(x in list, test)` and its siblings. The variable gets a name that
    /// source cannot spell, so substitution elsewhere cannot capture it.
    fn collection(&mut self, op: &str, d: u8) -> Res {
        let internal = format!("{}#{}", self.peek(), self.i);
        let name = self.name()?;
        self.want("in")?;
        let list = self.expr(3, d + 1)?;
        self.want(",")?;
        let mark = self.locals.len();
        self.declare(name, json!(["?", "path", internal]), true)?;
        let body = self.expr(0, d + 1)?;
        self.close(mark)?;
        self.want(")")?;
        Ok(json!(["?", op, list, internal, body]))
    }
    /// `a matches b on x, y` stands for `a.x == b.x and a.y == b.y`.
    fn matches(&mut self, a: &V, b: &V) -> Res {
        let mut all = V::Null;
        loop {
            let name = self.reference()?;
            let fields: Vec<_> = name.split('.').collect();
            self.copied += nodes(a) + nodes(b);
            ensure(self.copied <= EXPANSION, "EXPANSION_LIMIT")?;
            let left = project(a.clone(), &fields);
            let right = project(b.clone(), &fields);
            let one = json!(["Bool", "==", left, right]);
            all = if all.is_null() {
                one
            } else {
                json!(["Bool", "and", all, one])
            };
            if !self.take(",") {
                return Ok(all);
            }
        }
    }
    fn expr(&mut self, prec: u8, d: u8) -> Res {
        ensure(d < 32, "NESTING")?;
        let t = self.peek();
        let mut v = match t {
            "not" if prec <= 2 => {
                self.pop()?;
                json!(["Bool", "not", self.expr(2, d + 1)?])
            }
            "(" => {
                self.pop()?;
                let e = self.expr(0, d + 1)?;
                self.want(")")?;
                e
            }
            "[" => {
                self.pop()?;
                json!(["?", "list", self.args("]", d)?])
            }
            "date" | "instant" => {
                self.pop()?;
                let s = serde_json::from_str::<String>(self.pop()?).map_err(|_| "TIME")?;
                if t == "date" {
                    ensure(
                        s.len() == 10
                            && NaiveDate::parse_from_str(&s, "%Y-%m-%d").is_ok()
                            && !s.starts_with("0000"),
                        "DATE",
                    )?;
                    json!(["Date", "lit", s])
                } else {
                    ensure(
                        matches!(s.len(), 20 | 22..=24)
                            && s.get(17..19).is_some_and(|v| v < "60")
                            && !s.starts_with("0000"),
                        "INSTANT",
                    )?;
                    let time = NaiveDateTime::parse_from_str(&s, "%Y-%m-%dT%H:%M:%S%.fZ")
                        .map_err(|_| "INSTANT")?;
                    json!([
                        "Instant",
                        "lit",
                        time.format("%Y-%m-%dT%H:%M:%S%.3fZ").to_string()
                    ])
                }
            }
            "true" | "false" | "none" => literal(self.pop()?)?,
            _ if t.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_') => {
                let n = self.reference()?;
                if n == "match" {
                    self.match_expr(d)?
                } else if self.take("(") {
                    let ranges = self.ts.get(self.i + 1).is_some_and(|t| t.0 == "in");
                    if ranges && matches!(n.as_str(), "any" | "all" | "count" | "sum") {
                        self.collection(&n, d)?
                    } else {
                        json!(["?", "call", n, self.args(")", d)?])
                    }
                } else {
                    self.resolve(n)?
                }
            }
            _ => literal(self.pop()?)?,
        };
        while matches!(s(&v[1]), "call" | "field" | "match") && self.take(".") {
            v = project(v, &[self.word()?])
        }
        let mut compared = false;
        let mut joined = "";
        for _ in 0..32 {
            // `a -5` lexes as two operands. Split the sign off again.
            let t = self.peek();
            if prec < 4 && t.len() > 1 && t.starts_with('-') {
                let at = self.i;
                let whole = self.ts[at];
                self.ts[at] = (&t[1..], whole.1 + 1, whole.2);
                let right = self.expr(4, d + 1)?;
                // A block that several actions share is read once for each.
                self.ts[at] = whole;
                v = json!(["?", "-", v, right]);
                continue;
            }
            // Reaches further than a comparison, so `x <= a else b` compares x with either.
            if prec < 4 && self.take("else") {
                let other = self.expr(3, d + 1)?;
                v = json!(["?", "else", v, other]);
                continue;
            }
            if prec < 3 && matches!(t, "is" | "matches") {
                ensure(!compared, "SYNTAX_COMPARE")?;
                compared = true;
                self.i += 1;
                if t == "matches" {
                    let other = self.expr(3, d + 1)?;
                    self.want("on")?;
                    v = self.matches(&v, &other)?;
                    continue;
                }
                let known = match self.peek() {
                    "known" => true,
                    "unknown" => false,
                    _ => return Err(self.expected("known or unknown")),
                };
                self.i += 1;
                v = json!(["?", "call", "present", [v]]);
                if !known {
                    v = json!(["Bool", "not", v]);
                }
                continue;
            }
            let p = match self.peek() {
                "or" => 1,
                "and" => 2,
                "==" | "!=" | "<" | ">" | "<=" | ">=" | "in" => 3,
                "+" | "-" => 4,
                "*" => 5,
                _ => 0,
            };
            if p <= prec {
                self.joined = joined;
                return Ok(v);
            }
            ensure(!compared || p != 3, "SYNTAX_COMPARE")?;
            compared = p == 3;
            let ty = if p > 3 { "?" } else { "Bool" };
            let op = self.pop()?;
            let right = self.expr(p, d + 1)?;
            if op == "or" && (joined == "and" || self.joined == "and") {
                let here = if self.clause.is_empty() {
                    &self.rule
                } else {
                    &self.clause
                };
                self.mixed.insert(here.clone());
            }
            joined = op;
            v = json!([ty, op, v, right])
        }
        Err("NESTING".into())
    }
    fn expression(&mut self) -> Res {
        self.expr(0, 0)
    }
    fn limit(&mut self) -> Res {
        let e = self.expr(3, 0)?;
        ensure(
            matches!(s(&e[1]), "lit" | "path") && !s(&e[2]).starts_with('-'),
            "LIMIT",
        )?;
        Ok(e)
    }
    /// A length of time as whole seconds, for a budget that counts them.
    fn seconds(&mut self) -> Res {
        self.fixed()?;
        let time = literal(self.pop()?)?;
        let ms = s(&time[2]).parse::<i64>().ok();
        let ms = ms.filter(|n| time[0] == "Duration" && n % 1000 == 0);
        let seconds = ms.ok_or("DURATION")? / 1000;
        Ok(json!(["Int64", "lit", seconds.to_string()]))
    }
    fn span(&mut self, id: &str, start: usize) {
        self.spans[id] = json!({"file":self.file,"start":self.ts[start].1.to_string(),"end":self.ts[self.i-1].2.to_string()})
    }
    /// The token after the current one.
    fn after(&self) -> &'a str {
        self.ts.get(self.i + 1).map_or("", |t| t.0)
    }
    /// Give a named clause its ID, which no other clause may have.
    fn unique(&self, id: String) -> Result<String, String> {
        ensure(self.spans.get(&id).is_none(), &format!("DUPLICATE {id}"))?;
        Ok(id)
    }
    /// `because "..."` after a rule is what a customer reads when it refuses.
    fn because(&mut self, id: &str) -> Result<(), String> {
        if self.take("because") {
            self.messages[id] = json!(self.text()?)
        }
        Ok(())
    }
    /// `allow Bid, Book as d { ... }` says the same about each action. An action can
    /// have one block of its own as well, and what both say has to hold.
    fn allow(&mut self, v: &mut V, id: &str, start: usize) -> Result<(), String> {
        let mut actions = vec![self.reference()?];
        while self.take(",") {
            actions.push(self.reference()?)
        }
        let alias = if self.take("as") {
            Some(self.name()?)
        } else {
            None
        };
        let body = self.i;
        for action in &actions {
            self.i = body;
            // Another block of its own is refused later, as ALLOW_DUPLICATE.
            let joins =
                alias.is_some() && (actions.len() > 1 || self.own.insert(format!("{id} {action}")));
            let known = arr(&v["allow"]);
            let place = known
                .iter()
                .position(|a| joins && a["action"] == *action && a["alias"].is_string());
            let key = format!("{id}.allow.{}", place.unwrap_or(known.len()) + 1);
            let mut a = match place {
                Some(n) => v["allow"][n].take(),
                None => {
                    json!({"action":action,"alias":null,"require":[],"prefer":[],"track":[],"budget":{}})
                }
            };
            if let Some(alias) = alias {
                ensure(
                    place.is_none() || a["alias"] == alias,
                    &format!("ALLOW_ALIAS {action} {}", s(&a["alias"])),
                )?;
                a["alias"] = json!(alias);
                let mark = self.locals.len();
                self.declare(alias, json!(["?", "path", alias]), true)?;
                self.want("{")?;
                ensure(self.peek() != "}", "EMPTY")?;
                self.clauses(&mut a, &key, "require prefer track budget")?;
                self.close(mark)?;
                self.want("}")?
            }
            match place {
                Some(n) => v["allow"][n] = a,
                None => {
                    v["allow"].as_array_mut().ok_or("CLAUSE")?.push(a);
                    self.span(&key, start)
                }
            }
        }
        Ok(())
    }
    /// What to tell the person who is asked, if a condition holds.
    fn mention(&mut self, a: &mut V, stem: &str, asked: &str) -> Result<(), String> {
        while self.peek() == "mention" {
            let i = self.i;
            self.pop()?;
            let name = self.name()?;
            let key = self.unique(format!("{stem}.{name}"))?;
            ensure(key != asked, &format!("DUPLICATE {key}"))?;
            self.want(":")?;
            let text = self.text()?;
            self.want("when")?;
            let when = self.expression()?;
            if a["mention"].is_null() {
                a["mention"] = json!([])
            }
            a["mention"]
                .as_array_mut()
                .ok_or("CLAUSE")?
                .push(json!([key, when]));
            self.messages[&key] = json!(text);
            self.span(&key, i);
        }
        Ok(())
    }
    fn clauses(&mut self, v: &mut V, id: &str, keys: &str) -> Result<(), String> {
        // An `allow` block is numbered, so its named rules go by the action instead.
        let stem = match (id.rsplit_once(".allow."), v["action"].as_str()) {
            (Some((goal, _)), Some(action)) => {
                format!("{goal}.{}", action.rsplit('.').next().unwrap())
            }
            _ => id.to_owned(),
        };
        while self.peek() == "let" || keys.split_whitespace().any(|k| k == self.peek()) {
            if self.take("let") {
                self.binding()?;
                continue;
            }
            let i = self.i;
            let k = self.pop()?;
            if k == "approval" && v["kind"] == "action" && self.take("none") {
                self.want("because")?;
                ensure(self.unasked.get(id).is_none(), "DUPLICATE")?;
                self.unasked[id] = json!(self.text()?);
                self.span(&format!("{id}.approval.none"), i);
                continue;
            }
            if k == "allow" {
                self.allow(v, id, i)?;
                continue;
            }
            let ix = arr(&v[k]).len() + 1;
            let named = match k {
                "require" | "invariant" | "prefer" | "confirm" => true,
                "approval" => v["kind"] != "policy",
                _ => false,
            };
            let mut name = None;
            if named && self.after() == ":" {
                name = Some(self.name()?);
                self.want(":")?;
            }
            let key = match name {
                Some(n) => self.unique(format!("{stem}.{n}"))?,
                None => format!("{id}.{k}.{ix}"),
            };
            self.clause = key.clone();
            if k == "budget" {
                self.want("{")?;
                loop {
                    let j = self.i;
                    let mut n = self.word()?;
                    self.want(":")?;
                    let time = n == "elapsed";
                    if time {
                        n = "elapsedSeconds"
                    }
                    ensure(v[k].get(n).is_none(), "DUPLICATE")?;
                    v[k][n] = if time { self.seconds()? } else { self.limit()? };
                    self.span(&format!("{id}.budget.{n}"), j);
                    if self.take("}") {
                        break;
                    }
                }
                self.clause.clear();
                continue;
            }
            let item = match k {
                "prohibit" | "requires" => json!(self.reference()?),
                "track" => json!(self.path()?),
                "approval" => {
                    let role = self.reference()?;
                    let target = if v["kind"] == "policy" {
                        self.want("before")?;
                        Some(self.reference()?)
                    } else {
                        None
                    };
                    let when = if self.take("when") {
                        self.expression()?
                    } else {
                        literal("true")?
                    };
                    if let Some(action) = target {
                        json!([action, role, when])
                    } else {
                        self.because(&key)?;
                        self.want("{")?;
                        let mut a = json!({"role":role,"when":when});
                        if let Some(n) = name {
                            a["name"] = json!(n);
                        }
                        self.mention(&mut a, &stem, &key)?;
                        self.binding_mode(&mut a)?;
                        self.want("expires")?;
                        let expires = self.expr(3, 0)?;
                        ensure(expires[0] == "Duration" || expires[1] == "path", "DURATION")?;
                        a["expires"] = expires;
                        self.want("uses")?;
                        ensure(self.pop()? == "1", "APPROVAL_USES an approval is used once")?;
                        a["uses"] = json!("1");
                        self.want("}")?;
                        a
                    }
                }
                "acquire" => self.expr(3, 0)?,
                _ => {
                    let mut rule = self.expression()?;
                    // `require X when Y` asks for X only where Y holds.
                    if k != "prefer" && self.take("when") {
                        let when = self.expression()?;
                        rule = json!(["Bool", "or", ["Bool", "not", when], rule]);
                    }
                    self.because(&key)?;
                    json!([key, rule])
                }
            };
            v[k].as_array_mut().ok_or("CLAUSE")?.push(item);
            self.span(&key, i);
            self.clause.clear();
        }
        Ok(())
    }
    fn paths(&mut self) -> Res {
        self.want("{")?;
        let mut paths = vec![self.path()?];
        while !self.take("}") {
            paths.push(self.path()?)
        }
        Ok(json!(paths))
    }
    /// `bind all`, `bind material { ... }` or `bind contract Name`.
    fn binding_mode(&mut self, a: &mut V) -> Result<(), String> {
        self.want("bind")?;
        if self.take("all") {
            a["mode"] = json!("all");
            a["bind"] = json!([]);
        } else if self.take("material") {
            a["mode"] = json!("material");
            a["bind"] = self.paths()?;
        } else if self.take("contract") {
            a["mode"] = json!("contract");
            a["contract"] = json!(self.reference()?);
            a["bind"] = json!([]);
        } else {
            return Err("BINDING expected all, material or contract".into());
        }
        Ok(())
    }
    fn text(&mut self) -> Result<String, String> {
        let t = self.pop()?;
        ensure(t.starts_with('"'), "TEXT")?;
        let text: String = serde_json::from_str(t).map_err(|_| "BAD_STRING")?;
        ensure(!text.trim().is_empty(), "EMPTY")?;
        Ok(text)
    }
    fn field(&mut self) -> Res {
        let mut f = json!({});
        if self.take(":") {
            f["type"] = json!(self.typ(0)?);
        }
        // `unit: Text` starts the next field. `unit "seats"` describes this one.
        while ATTRIBUTES.split_whitespace().any(|k| k == self.peek())
            && self.ts[self.i + 1].0 != ":"
        {
            let k = self.pop()?;
            let value = match k {
                "example" | "counterexample" => {
                    let value = self.expr(3, 0)?;
                    if f[k].is_null() {
                        f[k] = json!([])
                    }
                    f[k].as_array_mut().unwrap().push(value);
                    continue;
                }
                "description" | "unit" | "unchecked" => json!(self.text()?),
                "source" => json!(self.reference()?),
                "freshness" => {
                    self.fixed()?;
                    literal(self.pop()?)?
                }
                "uses" => {
                    self.want("[")?;
                    let mut uses = vec![self.word()?];
                    while self.take(",") {
                        uses.push(self.word()?)
                    }
                    self.want("]")?;
                    json!(uses)
                }
                _ => json!(self.word()?),
            };
            ensure(f.get(k).is_none(), "DUPLICATE")?;
            f[k] = value;
        }
        // Mutable lookups above insert nulls for absent keys.
        f.as_object_mut().unwrap().retain(|_, v| !v.is_null());
        ensure(!obj(&f).is_empty(), "EMPTY")?;
        Ok(f)
    }
    fn decision(&mut self, v: &mut V, id: &str) -> Result<(), String> {
        if self.take("returns") {
            v["returns"] = json!(self.reference()?)
        }
        v["exclusive"] = json!(self.take("exclusive"));
        self.want("{")?;
        while self.take("let") {
            self.binding()?
        }
        if self.take("waits") {
            let outcome = self.name()?;
            self.want("until")?;
            let until = self.expression()?;
            self.want("=>")?;
            v["waits"] = json!([outcome, until, self.name()?]);
        }
        let mut rules = vec![];
        loop {
            if self.take("let") {
                self.binding()?;
                continue;
            }
            let i = self.i;
            if !self.take("when") {
                break;
            }
            let key = format!("{id}.when.{}", rules.len() + 1);
            let test = self.expression()?;
            self.want("=>")?;
            rules.push(json!([key, test, self.name()?]));
            self.span(&key, i);
        }
        ensure(!rules.is_empty(), "EMPTY")?;
        v["rules"] = json!(rules);
        let i = self.i;
        if self.take("otherwise") {
            self.want("=>")?;
            let key = format!("{id}.otherwise.1");
            v["otherwise"] = json!([key, self.name()?]);
            self.span(&key, i);
            ensure(
                self.peek() != "when",
                "DECISION_UNREACHABLE after otherwise",
            )?;
        }
        Ok(())
    }
    /// Several actions in order, each with the one that undoes it.
    fn plan(&mut self, v: &mut V, id: &str) -> Result<(), String> {
        self.want("{")?;
        v["steps"] = json!([]);
        v["budget"] = json!({});
        v["approval"] = V::Null;
        v["undo"] = V::Null;
        loop {
            let i = self.i;
            match self.peek() {
                "step" => {
                    self.pop()?;
                    let name = self.name()?;
                    let key = self.unique(format!("{id}.{name}"))?;
                    self.want(":")?;
                    let action = self.reference()?;
                    // `undo within` sets the limit for the whole plan.
                    let undo = if self.peek() == "undo" && self.after() != "within" {
                        self.pop()?;
                        json!(self.reference()?)
                    } else {
                        V::Null
                    };
                    let steps = v["steps"].as_array_mut().ok_or("STEPS")?;
                    steps.push(json!([name, action, undo]));
                    self.span(&key, i);
                }
                "budget" => self.clauses(v, id, "budget")?,
                "approval" => {
                    self.pop()?;
                    ensure(v["approval"].is_null(), "DUPLICATE")?;
                    let role = self.reference()?;
                    self.want("{")?;
                    self.want("expires")?;
                    let expires = self.expr(3, 0)?;
                    self.want("}")?;
                    v["approval"] = json!({"role":role,"expires":expires});
                    self.span(&format!("{id}.approval"), i);
                }
                "undo" => {
                    self.pop()?;
                    self.want("within")?;
                    ensure(v["undo"].is_null(), "DUPLICATE")?;
                    v["undo"] = self.limit()?;
                    let key = self.unique(format!("{id}.undo"))?;
                    self.span(&key, i);
                }
                "}" => break,
                "" => return Err("UNEXPECTED_EOF".into()),
                found => {
                    return Err(format!(
                        "SYNTAX expected a step, budget, approval or undo but found {found}"
                    ));
                }
            }
        }
        ensure(!v["approval"].is_null(), "PLAN_APPROVAL")
    }
    /// A standard workflow, and what this policy puts in it.
    fn workflow(&mut self, id: &str) -> Res {
        let start = self.i;
        self.want("use")?;
        let name = self.name()?;
        self.want("version")?;
        let version = self.count(true)?;
        self.span(&format!("{id}.use"), start);
        let mut clauses = json!({});
        let mut limits = json!({});
        self.want("{")?;
        ensure(self.peek() != "}", "EMPTY")?;
        while !self.take("}") {
            let start = self.i;
            let clause = self.word()?;
            if clause == "limit" {
                self.want("{")?;
                loop {
                    let start = self.i;
                    let mut limit = self.word()?;
                    self.want(":")?;
                    let time = limit == "elapsed";
                    if time {
                        limit = "elapsedSeconds"
                    }
                    ensure(limits.get(limit).is_none(), "DUPLICATE")?;
                    limits[limit] = if time {
                        self.seconds()?[2].clone()
                    } else {
                        json!(self.count(true)?)
                    };
                    self.span(&format!("{id}.limit.{limit}"), start);
                    if self.take("}") {
                        break;
                    }
                }
                continue;
            }
            ensure(clauses.get(clause).is_none(), "DUPLICATE")?;
            let with = self.take("with");
            let mut names = vec![self.name()?];
            while self.take(",") {
                names.push(self.name()?)
            }
            clauses[clause] = json!({"with":with,"names":names});
            self.span(&format!("{id}.{clause}"), start);
        }
        Ok(json!({"name":name,"version":version,"clauses":clauses,"limits":limits}))
    }
    /// Read every declaration left in this file. A broken one is reported and
    /// skipped, so one run can report a mistake in each.
    fn declarations(&mut self, module: &str, decls: &mut V) -> Vec<Problem> {
        let mut problems = vec![];
        while !self.peek().is_empty() {
            if let Err(e) = self.declaration(module, decls) {
                problems.push(self.problem(e));
                self.locals.clear();
                self.clause.clear();
                self.closed = false;
                self.i += 1;
                while self.i < self.ts.len() - 1 && !self.declares() {
                    self.i += 1
                }
                self.i = self.i.min(self.ts.len() - 1);
            }
        }
        problems
    }
    /// Read a file of declarations that several modules share, as if this module had
    /// written them.
    fn include(&mut self, module: &str, file: &str, library: &V, decls: &mut V) -> Vec<Problem> {
        let fail = |text: String| {
            vec![Problem {
                file: Some(file.into()),
                ..unread(module, &text)
            }]
        };
        let Some(source) = library[file].as_str() else {
            return vec![self.problem(format!("INCLUDE_MISSING {file}"))];
        };
        let mut shared = match parser(module, source, file, self.language, Dots::Range) {
            Ok(p) => p,
            Err(e) => return fail(e),
        };
        let mut none = (vec![], vec![]);
        let mut problems = match shared.header(&mut none.0, &mut none.1) {
            Err(e) => vec![shared.problem(e)],
            // Older text keeps its own grammar. Newer text needs a newer module.
            Ok(()) if rank(shared.language) > rank(self.language) => {
                return fail(format!("INCLUDE_LANGUAGE {}", shared.language));
            }
            Ok(()) if !none.0.is_empty() || !none.1.is_empty() => {
                return fail("INCLUDE_NESTED".into());
            }
            Ok(()) => shared.declarations(module, decls),
        };
        for p in &mut problems {
            p.file = Some(file.into())
        }
        for (all, more) in [
            (&mut self.spans, &shared.spans),
            (&mut self.messages, &shared.messages),
        ] {
            for (id, x) in obj(more) {
                all[id] = x.clone()
            }
        }
        self.mixed.append(&mut shared.mixed);
        problems
    }
    /// Keep the shared declarations that this module uses. The others are for the
    /// modules that need them, and may not even fit this one's types.
    fn prune(&mut self, module: &str, shared: &BTreeSet<String>, decls: &mut V) {
        let last = |id: &str| id.rsplit('.').next().unwrap().to_owned();
        let mut waiting: Vec<String> = obj(decls)
            .keys()
            .filter(|id| !shared.contains(*id))
            .cloned()
            .collect();
        let mut kept: BTreeSet<String> = waiting.iter().cloned().collect();
        while let Some(id) = waiting.pop() {
            let mut names = BTreeSet::new();
            lint::mentions(&decls[&id], module, &mut names);
            for other in shared {
                if names.contains(&last(other)) && kept.insert(other.clone()) {
                    waiting.push(other.clone())
                }
            }
        }
        for id in shared.iter().filter(|id| !kept.contains(*id)) {
            let gone = |key: &str| key == id || key.starts_with(&format!("{id}."));
            for map in [&mut *decls, &mut self.spans, &mut self.messages] {
                if let Some(map) = map.as_object_mut() {
                    map.retain(|key, _| !gone(key))
                }
            }
            self.mixed.retain(|key| !gone(key));
        }
    }
    /// Read a whole file and what it includes.
    fn module(&mut self, module: &str, library: &V) -> Result<V, Vec<Problem>> {
        let mut imports = vec![];
        let mut includes = vec![];
        let mut decls = json!({});
        if let Err(e) = self.header(&mut imports, &mut includes) {
            return Err(vec![self.problem(e)]);
        }
        let mut problems = vec![];
        for file in &includes {
            problems.extend(self.include(module, file, library, &mut decls))
        }
        let mut shared = BTreeSet::new();
        for (id, d) in obj(&decls) {
            let kind = s(&d["kind"]);
            if !SHARED.split_whitespace().any(|k| k == kind) {
                let span = &self.spans[id];
                let n = |k: &str| s(&span[k]).parse::<usize>().unwrap_or(0);
                problems.push(Problem {
                    text: format!("INCLUDE_KIND {kind}"),
                    rule: id.clone(),
                    file: Some(s(&span["file"]).into()),
                    at: Some((n("start"), n("end"))),
                    ..Default::default()
                });
            }
            shared.insert(id.clone());
        }
        problems.extend(self.declarations(module, &mut decls));
        if problems.is_empty() {
            for (id, d) in obj(&decls).iter().filter(|(_, d)| d["kind"] == "action") {
                let missing = if d.get("observes").is_none() {
                    format!("ACTION_INCOMPLETE {}", id.rsplit('.').next().unwrap())
                } else if d.get("authority").is_none() {
                    "MISSING_AUTHORITY".into()
                } else {
                    continue;
                };
                let n = |k: &str| s(&self.spans[id][k]).parse::<usize>().unwrap_or(0);
                problems.push(Problem {
                    text: missing,
                    rule: id.clone(),
                    at: Some((n("start"), n("end"))),
                    ..Default::default()
                });
            }
        }
        self.prune(module, &shared, &mut decls);
        if problems.is_empty() && obj(&decls).is_empty() {
            problems.push(self.problem("EMPTY".into()));
        }
        if !problems.is_empty() {
            return Err(problems);
        }
        let mut ast = json!({"imports":imports,"decls":decls,"sourceMap":self.spans});
        if self.newer() {
            ast["language"] = json!(self.language);
        }
        if !obj(&self.messages).is_empty() {
            ast["messages"] = self.messages.clone();
        }
        if !obj(&self.unasked).is_empty() {
            ast["unasked"] = self.unasked.clone();
        }
        if !self.mixed.is_empty() {
            ast["mixed"] = json!(self.mixed);
        }
        Ok(ast)
    }
    fn problem(&self, text: String) -> Problem {
        let (_, start, end) = self.ts[self.i.min(self.ts.len() - 1)];
        Problem {
            text,
            rule: self.rule.clone(),
            at: Some((start, end)),
            ..Default::default()
        }
    }
    /// Does a declaration start here, at the beginning of a line?
    fn declares(&self) -> bool {
        let (t, start, _) = self.ts[self.i];
        (start == 0 || self.source.as_bytes()[start - 1] == b'\n') && self.starts(t)
    }
    /// Whether this word starts a declaration in the language of this file.
    fn starts(&self, word: &str) -> bool {
        let known = |words: &str| words.split_whitespace().any(|k| k == word);
        known(DECLARATIONS) || self.newer() && known(NEWER)
    }
    fn header(
        &mut self,
        imports: &mut Vec<String>,
        includes: &mut Vec<String>,
    ) -> Result<(), String> {
        if self.take("language") {
            let version = self.peek();
            let known = LANGUAGES.into_iter().find(|v| *v == version);
            self.language =
                known.ok_or_else(|| format!("LANGUAGE_VERSION {version} is not supported"))?;
            self.pop()?;
        }
        while self.take("import") {
            imports.push(self.reference()?)
        }
        while self.take("include") {
            let file = self.text()?;
            ensure(!includes.contains(&file), &format!("DUPLICATE {file}"))?;
            includes.push(file)
        }
        Ok(())
    }
    fn no_confirm(&self) -> String {
        match self.peek() {
            "}" => "MISSING_CONFIRM".into(),
            found => format!("SYNTAX expected a clause but found {found}"),
        }
    }
    /// One action, or what several have in common. A shared block says no more than
    /// `action Bid, Book for d: Deal { ... }`. Each of them still needs a declaration of
    /// its own that says what it observes and what confirms it.
    fn action(
        &mut self,
        module: &str,
        first: String,
        start: usize,
        decls: &mut V,
    ) -> Result<(), String> {
        let mut names = vec![first];
        while self.take(",") {
            names.push(self.name()?.to_owned())
        }
        let own = names.len() == 1;
        let end = if own { "confirm" } else { "}" };
        self.closed = false;
        let body = self.i;
        for name in &names {
            self.i = body;
            let id = format!("{module}.{name}");
            self.rule = id.clone();
            let mut v = match decls.get(&id) {
                Some(known) => known.clone(),
                None => {
                    json!({"kind":"action","require":[],"approval":[],"acquire":[],"requires":[]})
                }
            };
            ensure(
                v["kind"] == "action" && (!own || v.get("observes").is_none()),
                "DUPLICATE",
            )?;
            self.want("for")?;
            let input = self.binder()?;
            ensure(
                v.get("input").is_none_or(|known| *known == input),
                &format!("ACTION_INPUT {name}"),
            )?;
            self.declare_binder(&input)?;
            v["input"] = input;
            if own {
                self.want("observes")?;
                let observes = self.binder()?;
                self.declare_binder(&observes)?;
                v["observes"] = observes;
            }
            self.want("{")?;
            // Clauses may come in any order. What the connector's manifest
            // already says can be left out.
            while self.peek() != end {
                let k = self.peek();
                if matches!(k, "effect" | "authority" | "execution") {
                    self.pop()?;
                    ensure(v.get(k).is_none(), "DUPLICATE")?;
                }
                match k {
                    "effect" => {
                        self.want("{")?;
                        let mut eff = vec![self.word()?];
                        while !self.take("}") {
                            eff.push(self.word()?)
                        }
                        v[k] = json!(eff);
                    }
                    "authority" => v[k] = json!(self.reference()?),
                    "satisfy" if self.newer() => {
                        let i = self.i;
                        let (group, binder) = self.satisfy()?;
                        let short = group.rsplit('.').next().unwrap();
                        let key = self.unique(format!("{id}.{short}"))?;
                        if v.get(k).is_none() {
                            v[k] = json!([]);
                        }
                        v[k].as_array_mut()
                            .ok_or("CLAUSE")?
                            .push(json!([key, group, binder]));
                        self.span(&key, i);
                    }
                    "execution" => {
                        self.want("{")?;
                        self.want("profile")?;
                        let p = self.word()?;
                        self.want("maxAttempts")?;
                        let m = self.count(true)?;
                        self.want("retries")?;
                        let r = self.count(false)?;
                        self.want("onUnknown")?;
                        let u = self.word()?;
                        self.want("}")?;
                        v[k] = json!({"profile":p,"maxAttempts":m,"retries":r,"onUnknown":u});
                    }
                    _ => {
                        let i = self.i;
                        self.clauses(&mut v, &id, "require approval acquire requires")?;
                        if self.i == i {
                            return Err(match (own, k) {
                                (false, "confirm") => format!("ACTION_SHARED {name}"),
                                _ => self.no_confirm(),
                            });
                        }
                    }
                }
            }
            ensure(
                arr(&v["approval"]).is_empty() || self.unasked.get(&id).is_none(),
                "APPROVAL_NONE",
            )?;
            if own {
                v["confirm"] = json!([]);
                self.clauses(&mut v, &id, "confirm")?
            }
            self.close(0)?;
            self.want("}")?;
            if own || self.spans.get(&id).is_none() {
                self.span(&id, start)
            }
            decls[&id] = v;
        }
        Ok(())
    }
    fn declaration(&mut self, module: &str, decls: &mut V) -> Result<(), String> {
        let start = self.i;
        let kind = self.peek();
        ensure(self.starts(kind), &format!("DECLARATION {kind}"))?;
        self.pop()?;
        let name = if kind == "binding" {
            format!("binding.{}", self.reference()?)
        } else {
            self.name()?.to_owned()
        };
        if kind == "action" {
            return self.action(module, name, start, decls);
        }
        let id = format!("{module}.{name}");
        self.rule = id.clone();
        ensure(decls.get(&id).is_none(), "DUPLICATE")?;
        let mut v = json!({"kind":kind});
        self.closed = matches!(kind, "function" | "const" | "decision");
        if matches!(
            kind,
            "goal" | "plan" | "evidence" | "fact" | "decision" | "requirement"
        ) {
            self.want("for")?;
            v["input"] = self.binder()?;
            self.declare_binder(&v["input"])?;
        }
        if kind == "evidence" {
            self.want("observes")?;
            v["observes"] = self.binder()?;
            self.declare_binder(&v["observes"])?;
        }
        match kind {
            "goal" => {
                self.want("{")?;
                self.want("subject")?;
                v["subject"] = json!(self.path()?);
                self.want("apply")?;
                let mut apply = vec![self.reference()?];
                while !matches!(
                    self.peek(),
                    "let" | "allow" | "prohibit" | "invariant" | "budget" | "confirm" | "}"
                ) {
                    apply.push(self.reference()?)
                }
                v["apply"] = json!(apply);
                v["allow"] = json!([]);
                v["prohibit"] = json!([]);
                v["invariant"] = json!([]);
                v["budget"] = json!({});
                self.clauses(&mut v, &id, "allow prohibit invariant budget")?
            }
            "policy" => {
                ensure(self.peek() != "scope", "SCOPE_REMOVED")?;
                v = json!({"kind":kind,"prohibit":[],"invariant":[],"approval":[],"budget":{}});
                self.want("{")?;
                ensure(self.peek() != "}", "EMPTY")?;
                self.clauses(&mut v, &id, "prohibit invariant approval budget")?
            }
            "strategy" => {
                self.want("for")?;
                v["goal"] = json!(self.reference()?);
                self.want("{")?;
                if self.peek() == "use" {
                    v["use"] = self.workflow(&id)?
                } else {
                    self.want("graph")?;
                    v["graph"] = json!(self.reference()?)
                }
            }
            "fact" => {
                self.want("returns")?;
                v["returns"] = json!(self.typ(0)?);
                self.want("from")?;
                v["from"] = json!(self.reference()?);
                let i = self.i;
                if self.take("fresh") {
                    let key = format!("{id}.fresh");
                    v["fresh"] = self.expr(3, 0)?;
                    self.because(&key)?;
                    self.span(&key, i);
                }
            }
            "claim" => {
                self.want("(")?;
                let mut ps = vec![self.binder()?];
                while self.take(",") {
                    ps.push(self.binder()?)
                }
                self.want(")")?;
                self.want("{")?;
                self.want("suppress")?;
                // The IR spells out the only claim semantics there are.
                v = json!({"kind":kind,"params":ps,"scope":"tenant","identity":"canonical","conflicts":"overlap","suppress":self.limit()?,"onUnknown":"retain"});
            }
            "function" => {
                self.want("(")?;
                let mut ps = vec![];
                while !self.take(")") {
                    if !ps.is_empty() {
                        self.want(",")?
                    }
                    let p = self.binder()?;
                    self.declare_binder(&p)?;
                    ps.push(p);
                }
                ensure(!ps.is_empty(), "NO_PARAMETERS")?;
                v["params"] = json!(ps);
                v["returns"] = json!("Bool");
                if self.take("returns") {
                    v["returns"] = json!(self.typ(0)?);
                }
                self.want("{")?;
                while self.take("let") {
                    self.binding()?
                }
                v["body"] = self.expression()?;
            }
            "const" => {
                self.want("=")?;
                v["body"] = self.expression()?;
            }
            "param" => self.parameter(&mut v, &id)?,
            "requirement" => v["of"] = self.needs(&id, 0)?,
            "record" => {
                self.want("{")?;
                let mut fields = json!({});
                while self.peek() != "}" {
                    let n = self.word()?;
                    ensure(fields.get(n).is_none(), "DUPLICATE")?;
                    fields[n] = self.field()?;
                }
                ensure(!obj(&fields).is_empty(), "EMPTY")?;
                v["fields"] = fields;
            }
            "contract" => {
                self.want("version")?;
                v["version"] = json!(self.count(true)?);
                self.want("for")?;
                v["input"] = self.binder()?;
                v["bind"] = self.paths()?;
            }
            "decision" => self.decision(&mut v, &id)?,
            "plan" => self.plan(&mut v, &id)?,
            "connector" => {
                self.want("{")?;
                self.want("manifest")?;
                v["manifest"] = json!(self.reference()?)
            }
            "binding" => {
                v["action"] = json!(&name[8..]);
                self.want("{")?;
                self.want("connector")?;
                v["connector"] = json!(self.reference()?);
                self.want("implementation")?;
                v["implementation"] = json!(self.reference()?)
            }
            "evidence" => {
                self.want("{")?;
                self.want("issuer")?;
                v["issuer"] = json!(self.reference()?);
                v["require"] = json!([]);
                self.clauses(&mut v, &id, "require")?
            }
            _ => return Err("DECLARATION".into()),
        }
        if matches!(kind, "goal" | "evidence") {
            if self.peek() != "confirm" {
                return Err(self.no_confirm());
            }
            v["confirm"] = json!([]);
            self.clauses(&mut v, &id, "confirm")?
        }
        self.close(0)?;
        if !matches!(
            kind,
            "fact" | "const" | "contract" | "param" | "requirement"
        ) {
            self.want("}")?
        }
        self.span(&id, start);
        decls[&id] = v;
        Ok(())
    }
}

/// One mistake, the rule it is in and the bytes it covers when known.
#[derive(Default)]
pub struct Problem {
    pub text: String,
    pub rule: String,
    /// The included file it is in, or `None` for the module's own.
    pub file: Option<Box<str>>,
    pub at: Option<(usize, usize)>,
    /// A path that shows the mistake, for a workflow graph.
    pub counterexample: V,
}
/// An error found while splitting the text. It may end in the offset.
fn unread(module: &str, e: &str) -> Problem {
    let split = e
        .rsplit_once(" at ")
        .and_then(|(text, n)| Some((text, n.parse::<usize>().ok()?)));
    Problem {
        text: split.map_or(e, |(text, _)| text).into(),
        rule: module.into(),
        at: split.map(|(_, n)| (n, n + 1)),
        ..Default::default()
    }
}
/// `library` has the text of each file the module may include.
pub fn parse(module: &str, source: &str, file: &str, library: &V) -> Result<V, Vec<Problem>> {
    parser(module, source, file, LANGUAGE, Dots::Range)
        .map_err(|e| vec![unread(module, &e)])?
        .module(module, library)
}
pub fn test(source: &str) -> Res {
    parser("test", source, "fixture", LANGUAGE, Dots::Never)?.test_contract(source)
}
fn rank(language: &str) -> usize {
    LANGUAGES.iter().position(|v| *v == language).unwrap_or(0)
}
/// Split a file into words. It is in `language` unless its header says otherwise.
fn parser<'a>(
    module: &str,
    source: &'a str,
    file: &'a str,
    language: &'static str,
    dots: Dots,
) -> Result<Parser<'a>, String> {
    ensure(source.len() <= 262144, "SOURCE_SIZE")?;
    let mut ts: Vec<(&str, usize, usize)> = vec![];
    let mut i = 0;
    while i < source.len() {
        if let Some(len) = comment(&source[i..]).map_err(|e| format!("{e} at {i}"))? {
            i += len;
            continue;
        }
        let m = TOKEN
            .find(&source[i..])
            .filter(|_| !source[i..].starts_with("*/"))
            .ok_or_else(|| format!("TOKEN at {i}"))?;
        let t = m.as_str();
        let end = i + t.len();
        ensure(t.len() <= 8192 && ts.len() < 32768, "TOKEN_LIMIT")?;
        if t != "-" && t.starts_with(|c: char| c.is_ascii_digit() || c == '-' || c == '$') {
            let rest = &source[end..];
            let dotted = match dots {
                Dots::Never => false,
                Dots::Any => rest.starts_with('.'),
                Dots::Range => {
                    let named = matches!(ts.as_slice(), [first, _, ..] if first.0 == "language");
                    let read = if named { ts[1].0 } else { language };
                    read != LANGUAGE && rest.starts_with("..")
                }
            };
            ensure(
                dotted
                    || !rest
                        .starts_with(|c: char| c.is_ascii_alphanumeric() || c == '_' || c == '.'),
                "NUMBER",
            )?
        }
        if !t.trim().is_empty() {
            ts.push((t, i, end))
        }
        i = end
    }
    ts.push(("", i, i));
    Ok(Parser {
        language,
        ts,
        i: 0,
        file,
        source,
        spans: json!({}),
        messages: json!({}),
        unasked: json!({}),
        mixed: BTreeSet::new(),
        rule: module.into(),
        clause: String::new(),
        joined: "",
        own: BTreeSet::new(),
        locals: vec![],
        closed: false,
        copied: 0,
    })
}

impl Parser<'_> {
    fn newline(&self, source: &str) -> Result<(), String> {
        ensure(
            source[self.ts[self.i - 1].2..self.ts[self.i].1].contains('\n'),
            "EXPECT_NEWLINE",
        )
    }
    fn test_contract(&mut self, source: &str) -> Res {
        self.want("test")?;
        let name = self.name()?;
        self.want("for")?;
        let goal = self.reference()?;
        self.want("{")?;
        self.want("given")?;
        let given = self.reference()?;
        let mut injections = vec![];
        while self.take("inject") {
            let fault = self.reference()?;
            self.want("at")?;
            injections.push([fault, self.reference()?]);
        }
        self.want("run")?;
        let script = self.reference()?;
        let mut checkpoints = json!({});
        loop {
            self.want("at")?;
            let cp = self.reference()?;
            ensure(checkpoints.get(&cp).is_none(), "DUPLICATE")?;
            self.want("expect")?;
            self.want("{")?;
            self.newline(source)?;
            let mut rules = vec![];
            loop {
                let start = self.ts[self.i].1;
                rules.push(self.expression()?);
                ensure(
                    !source[start..self.ts[self.i - 1].2].contains('\n'),
                    "EXPECT_LINE",
                )?;
                self.newline(source)?;
                if self.take("}") {
                    break;
                }
            }
            checkpoints[cp] = json!(rules);
            if self.take("}") {
                break;
            }
        }
        ensure(self.peek().is_empty(), "TRAILING_INPUT")?;
        Ok(
            json!({"name":name,"goal":goal,"given":given,"injections":injections,"script":script,"checkpoints":checkpoints}),
        )
    }
}
