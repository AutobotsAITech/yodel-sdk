use crate::*;
use chrono::{NaiveDate, NaiveDateTime};
use regex::Regex;
use std::sync::LazyLock;

static TOKEN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"\A(?:[ \t\n]+|\r\n|[A-Za-z_][a-zA-Z0-9_]*|\$?-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:ms|[smhd])?|"(?:[^"\\\x00-\x1f]|\\.)*"|[=!<>]=|[{}(),.\[\]:<>])"#).unwrap()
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
const RESERVED: &str = "import goal for subject apply allow as prohibit invariant require prefer track policy scope approval before when strategy graph fact returns from evidence observes issuer budget confirm action effect authority acquire execution profile maxAttempts retries onUnknown requires bind expires uses claim identity canonical conflicts overlap suppress retain connector manifest binding implementation List Optional EntityRef true false date instant none or and not in test given inject at run expect history input candidate observation context";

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
    Ok(json!([ty, "lit", if raw == "-0" { "0" } else { raw }]))
}

struct Parser<'a> {
    ts: Vec<(&'a str, usize, usize)>,
    i: usize,
    file: &'a str,
    spans: V,
    rule: String,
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
            Err(format!("SYNTAX expected {x}"))
        }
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
        ensure(!RESERVED.split_whitespace().any(|k| k == n), "RESERVED")?;
        Ok(n)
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
                if self.take("(") {
                    json!(["?", "call", n, self.args(")", d)?])
                } else {
                    json!(["?", "path", n])
                }
            }
            _ => literal(self.pop()?)?,
        };
        let mut compared = false;
        for _ in 0..32 {
            let p = match self.peek() {
                "or" => 1,
                "and" => 2,
                "==" | "!=" | "<" | ">" | "<=" | ">=" | "in" => 3,
                _ => 0,
            };
            if p <= prec {
                return Ok(v);
            }
            ensure(!compared || p != 3, "SYNTAX_COMPARE")?;
            compared = p == 3;
            v = json!(["Bool", self.pop()?, v, self.expr(p, d + 1)?])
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
    fn span(&mut self, id: &str, start: usize) {
        self.spans[id] = json!({"file":self.file,"start":self.ts[start].1.to_string(),"end":self.ts[self.i-1].2.to_string()})
    }
    fn clauses(&mut self, v: &mut V, id: &str, keys: &str) -> Result<(), String> {
        while keys.split_whitespace().any(|k| k == self.peek()) {
            let i = self.i;
            let k = self.pop()?;
            let ix = arr(&v[k]).len() + 1;
            let key = format!("{id}.{k}.{ix}");
            if k == "budget" {
                self.want("{")?;
                loop {
                    let j = self.i;
                    let n = self.word()?;
                    self.want(":")?;
                    ensure(v[k].get(n).is_none(), "DUPLICATE")?;
                    v[k][n] = self.limit()?;
                    self.span(&format!("{id}.budget.{n}"), j);
                    if self.take("}") {
                        break;
                    }
                }
                continue;
            }
            let item = match k {
                "prohibit" | "requires" => json!(self.reference()?),
                "track" => json!(self.path()?),
                "allow" => {
                    let mut a = json!({"action":self.reference()?,"alias":null,"require":[],"prefer":[],"track":[],"budget":{}});
                    if self.take("as") {
                        a["alias"] = json!(self.name()?);
                        self.want("{")?;
                        ensure(self.peek() != "}", "EMPTY")?;
                        self.clauses(&mut a, &key, "require prefer track budget")?;
                        self.want("}")?
                    }
                    a
                }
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
                        self.want("{")?;
                        let mut bind = vec![];
                        loop {
                            self.want("bind")?;
                            bind.push(self.path()?);
                            if self.peek() != "bind" {
                                break;
                            }
                        }
                        self.want("expires")?;
                        let expires = literal(self.pop()?)?;
                        ensure(expires[0] == "Duration", "DURATION")?;
                        self.want("uses")?;
                        let uses = self.count(true)?;
                        self.want("}")?;
                        json!({"role":role,"when":when,"bind":bind,"expires":expires,"uses":uses})
                    }
                }
                "acquire" => self.expr(3, 0)?,
                _ => json!([key, self.expression()?]),
            };
            v[k].as_array_mut().ok_or("CLAUSE")?.push(item);
            self.span(&key, i);
        }
        Ok(())
    }
    fn module(&mut self, module: &str) -> Res {
        let mut imports = vec![];
        while self.take("import") {
            imports.push(self.reference()?)
        }
        let mut decls = json!({});
        while !self.peek().is_empty() {
            let start = self.i;
            let kind = self.pop()?;
            let name = if kind == "binding" {
                format!("binding.{}", self.reference()?)
            } else {
                self.name()?.to_owned()
            };
            let id = format!("{module}.{name}");
            self.rule = id.clone();
            ensure(decls.get(&id).is_none(), "DUPLICATE")?;
            let mut v = json!({"kind":kind});
            if matches!(kind, "action" | "goal" | "evidence" | "fact") {
                self.want("for")?;
                v["input"] = self.binder()?;
            }
            if matches!(kind, "action" | "evidence") {
                self.want("observes")?;
                v["observes"] = self.binder()?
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
                        "allow" | "prohibit" | "invariant" | "budget" | "confirm" | "}"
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
                    self.want("scope")?;
                    let scope = self.word()?;
                    ensure(
                        matches!(
                            scope,
                            "platform"
                                | "organization"
                                | "tenant"
                                | "principal"
                                | "delegation"
                                | "objective"
                                | "action"
                        ),
                        "SCOPE",
                    )?;
                    v = json!({"kind":kind,"scope":scope,"prohibit":[],"require":[],"invariant":[],"approval":[],"budget":{}});
                    self.want("{")?;
                    ensure(self.peek() != "}", "EMPTY")?;
                    self.clauses(&mut v, &id, "prohibit require invariant approval budget")?
                }
                "strategy" => {
                    self.want("for")?;
                    v["goal"] = json!(self.reference()?);
                    self.want("{")?;
                    self.want("graph")?;
                    v["graph"] = json!(self.reference()?)
                }
                "fact" => {
                    self.want("returns")?;
                    v["returns"] = json!(self.typ(0)?);
                    self.want("from")?;
                    v["from"] = json!(self.reference()?)
                }
                "claim" => {
                    self.want("(")?;
                    let mut ps = vec![self.binder()?];
                    while self.take(",") {
                        ps.push(self.binder()?)
                    }
                    self.want(")")?;
                    self.want("{")?;
                    for w in "scope tenant identity canonical conflicts overlap suppress"
                        .split_whitespace()
                    {
                        self.want(w)?
                    }
                    v = json!({"kind":kind,"params":ps,"scope":"tenant","identity":"canonical","conflicts":"overlap","suppress":self.limit()?,"onUnknown":"retain"});
                    self.want("onUnknown")?;
                    self.want("retain")?
                }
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
                "action" => {
                    self.want("{")?;
                    self.want("effect")?;
                    self.want("{")?;
                    let mut eff = vec![self.word()?];
                    while !self.take("}") {
                        eff.push(self.word()?)
                    }
                    v["effect"] = json!(eff);
                    self.want("authority")?;
                    v["authority"] = json!(self.reference()?);
                    for k in ["require", "approval", "acquire", "requires"] {
                        v[k] = json!([])
                    }
                    for k in ["require", "approval", "acquire"] {
                        self.clauses(&mut v, &id, k)?
                    }
                    self.want("execution")?;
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
                    v["execution"] = json!({"profile":p,"maxAttempts":m,"retries":r,"onUnknown":u});
                    self.clauses(&mut v, &id, "requires")?
                }
                _ => return Err("DECLARATION".into()),
            }
            if matches!(kind, "goal" | "action" | "evidence") {
                ensure(self.peek() == "confirm", "MISSING_CONFIRM")?;
                v["confirm"] = json!([]);
                self.clauses(&mut v, &id, "confirm")?
            }
            if kind != "fact" {
                self.want("}")?
            }
            self.span(&id, start);
            decls[&id] = v;
        }
        ensure(!obj(&decls).is_empty(), "EMPTY")?;
        Ok(json!({"imports":imports,"decls":decls,"sourceMap":self.spans}))
    }
}

pub fn parse(module: &str, source: &str, file: &str) -> Res {
    parse_file(module, source, file, false)
}
pub fn test(source: &str) -> Res {
    parse_file("test", source, "fixture", true)
}
fn parse_file(module: &str, source: &str, file: &str, test: bool) -> Res {
    ensure(source.len() <= 262144, "SOURCE_SIZE")?;
    let mut ts = vec![];
    let mut i = 0;
    while i < source.len() {
        if let Some(len) = comment(&source[i..]).map_err(|e| format!("{e} at {i}"))? {
            i += len;
            continue;
        }
        let m = TOKEN
            .find(&source[i..])
            .ok_or_else(|| format!("TOKEN at {i}"))?;
        let t = m.as_str();
        let end = i + t.len();
        ensure(t.len() <= 8192 && ts.len() < 32768, "TOKEN_LIMIT")?;
        if t.starts_with(|c: char| c.is_ascii_digit() || c == '-' || c == '$') {
            ensure(
                !source[end..]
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
    let mut p = Parser {
        ts,
        i: 0,
        file,
        spans: json!({}),
        rule: module.into(),
    };
    if test {
        return p.test_contract(source);
    }
    p.module(module)
        .map_err(|e| format!("{e} {} at {file}:{}..{}", p.rule, p.ts[p.i].1, p.ts[p.i].2))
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
