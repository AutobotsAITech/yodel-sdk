//! Static analysis of decision tables.
//!
//! Each typed condition becomes a formula over finite domains. An enum field
//! ranges over its members, a Boolean over two values, and an ordered value over
//! the regions between the literals it is compared with. Anything else is an
//! independent unknown. That only ever adds states, so a branch reported as
//! unreachable really is, while an overlap or a missing case can name a state
//! the application never produces.
use crate::*;

const STATES: usize = 1 << 16;
/// Outcome names read as "nothing happened yet".
const HOLDS: [&str; 5] = ["Wait", "Hold", "Pending", "Retry", "Defer"];

enum Node {
    Is(bool),
    Not(Box<Node>),
    And(Box<Node>, Box<Node>),
    Or(Box<Node>, Box<Node>),
    /// Variable index and, per region of its domain, whether the test holds.
    Test(usize, Vec<bool>),
}
impl Node {
    fn eval(&self, state: &[usize]) -> bool {
        match self {
            Node::Is(b) => *b,
            Node::Not(a) => !a.eval(state),
            Node::And(a, b) => a.eval(state) && b.eval(state),
            Node::Or(a, b) => a.eval(state) || b.eval(state),
            Node::Test(v, holds) => holds[state[*v]],
        }
    }
}
fn or(a: Node, b: Node) -> Node {
    Node::Or(Box::new(a), Box::new(b))
}
fn and(a: Node, b: Node) -> Node {
    Node::And(Box::new(a), Box::new(b))
}
fn not(a: Node) -> Node {
    Node::Not(Box::new(a))
}

struct Domain {
    label: String,
    regions: Vec<String>,
    /// The expression that varies, if it is one.
    subject: V,
    /// One value from each region, or null where none can be written down.
    values: Vec<V>,
}
struct Table<'a> {
    ex: &'a V,
    /// Literals each expression is compared with, gathered before translation.
    points: BTreeMap<String, Vec<V>>,
    index: BTreeMap<String, usize>,
    domains: Vec<Domain>,
}
pub fn ordered(ty: &str) -> bool {
    matches!(
        ty,
        "USD" | "Int64" | "Decimal" | "Date" | "Instant" | "Duration"
    )
}
/// The value of a literal, named constant or enum member.
pub fn known(e: &V, ex: &V) -> Option<V> {
    let name = s(&e[2]);
    match s(&e[1]) {
        "lit" => Some(e[2].clone()),
        "const" => {
            let local = name
                .strip_prefix(&format!("{}.", s(&ex["module"])))
                .unwrap_or(name);
            match local.split_once('.') {
                Some((_, member)) => Some(json!(member)),
                None => ex["constants"][local].get(1).cloned(),
            }
        }
        _ => None,
    }
}
pub fn label(e: &V) -> String {
    match s(&e[1]) {
        "path" => s(&e[2]).to_owned(),
        "lit" | "const" => e[2].to_string().trim_matches('"').to_owned(),
        "field" => format!("{}.{}", label(&e[2]), s(&e[3])),
        "call" => {
            let args: Vec<_> = arr(&e[3]).iter().map(label).collect();
            format!(
                "{}({})",
                s(&e[2]).rsplit('.').next().unwrap(),
                args.join(", ")
            )
        }
        "not" => format!("not {}", label(&e[2])),
        "any" | "all" | "count" | "sum" => format!("{}({}, ...)", s(&e[1]), label(&e[2])),
        "match" => format!("match {}", label(&e[2])),
        "list" => "[...]".into(),
        op => format!("{} {op} {}", label(&e[2]), label(&e[3])),
    }
}
impl Table<'_> {
    fn gather(&mut self, e: &V) {
        let op = s(&e[1]);
        let mut note = |subject: &V, value: V| {
            let list = self.points.entry(subject.to_string()).or_default();
            if !list.contains(&value) {
                list.push(value)
            }
        };
        match op {
            "==" | "!=" | "<" | "<=" | ">" | ">=" => {
                match (known(&e[2], self.ex), known(&e[3], self.ex)) {
                    (None, Some(v)) => note(&e[2], v),
                    (Some(v), None) => note(&e[3], v),
                    _ => (),
                }
            }
            "in" if e[3][1] == "list" => {
                for v in arr(&e[3][2]).iter().filter_map(|x| known(x, self.ex)) {
                    note(&e[2], v)
                }
            }
            "match" => {
                for arm in arr(&e[3]) {
                    for v in arr(&arm[0]).iter().filter_map(|x| known(x, self.ex)) {
                        note(&e[2], v)
                    }
                }
                arr(&e[3]).iter().for_each(|arm| self.gather(&arm[1]));
                self.gather(&e[4]);
            }
            "not" => self.gather(&e[2]),
            "and" | "or" => {
                self.gather(&e[2]);
                self.gather(&e[3]);
            }
            _ => (),
        }
    }
    fn variable(&mut self, key: String, label: String, regions: Vec<String>) -> usize {
        *self.index.entry(key).or_insert_with(|| {
            self.domains.push(Domain {
                label,
                regions,
                subject: V::Null,
                values: vec![],
            });
            self.domains.len() - 1
        })
    }
    fn sampled(&mut self, v: usize, subject: &V, values: Vec<V>) -> usize {
        self.domains[v].subject = subject.clone();
        self.domains[v].values = values;
        v
    }
    fn flag(&mut self, e: &V) -> Node {
        let v = self.variable(e.to_string(), label(e), vec!["false".into(), "true".into()]);
        let v = self.sampled(v, e, vec![json!(false), json!(true)]);
        Node::Test(v, vec![false, true])
    }
    /// `subject op value` where the right side is known at compile time.
    fn against(&mut self, op: &str, subject: &V, value: &V) -> Result<Node, String> {
        let ty = s(&subject[0]).to_owned();
        if ty == "Bool" {
            let f = self.formula(subject)?;
            return Ok(if (op == "==") == (*value == true) {
                f
            } else {
                not(f)
            });
        }
        let key = subject.to_string();
        let mut points = self.points.get(&key).cloned().unwrap_or_default();
        if let Some(members) = self.ex["enums"][&ty].as_array() {
            let names = members.iter().map(|m| s(m).to_owned()).collect();
            let holds = members
                .iter()
                .map(|m| (m == value) == (op == "=="))
                .collect();
            let values = members.clone();
            let v = self.variable(key, label(subject), names);
            return Ok(Node::Test(self.sampled(v, subject, values), holds));
        }
        if !ordered(&ty) {
            let mut names: Vec<_> = points.iter().map(|p| p.to_string()).collect();
            names.push("any other value".into());
            let mut holds: Vec<_> = points
                .iter()
                .map(|p| (p == value) == (op == "=="))
                .collect();
            holds.push(op != "==");
            points.push(V::Null);
            let v = self.variable(key, label(subject), names);
            return Ok(Node::Test(self.sampled(v, subject, points), holds));
        }
        let cmp = |a: &V, b: &V| engine::order(a, b, &ty).unwrap_or(std::cmp::Ordering::Equal);
        points.sort_by(cmp);
        let at = points.iter().position(|p| p == value).ok_or("POINT")?;
        let mut names = vec![];
        let mut holds = vec![];
        let mut values = vec![];
        // Regions alternate: below the first point, the point, up to the next point.
        for r in 0..=points.len() * 2 {
            let i = r / 2;
            if r % 2 == 0 && i > 0 && i < points.len() && ty == "Int64" {
                let n = |k: usize| s(&points[k]).parse::<i64>().unwrap_or(0);
                if n(i - 1).checked_add(1) == Some(n(i)) {
                    continue;
                }
            }
            names.push(if r % 2 == 1 {
                s(&points[i]).to_owned()
            } else if i == 0 {
                format!("below {}", s(&points[0]))
            } else if i == points.len() {
                format!("above {}", s(&points[i - 1]))
            } else {
                format!("between {} and {}", s(&points[i - 1]), s(&points[i]))
            });
            values.push(sample(&points, r, &ty));
            let side = r.cmp(&(at * 2 + 1));
            holds.push(match op {
                "==" => side.is_eq(),
                "!=" => side.is_ne(),
                "<" => side.is_lt(),
                "<=" => side.is_le(),
                ">" => side.is_gt(),
                _ => side.is_ge(),
            });
        }
        let v = self.variable(key, label(subject), names);
        Ok(Node::Test(self.sampled(v, subject, values), holds))
    }
    fn formula(&mut self, e: &V) -> Result<Node, String> {
        if let Some(v) = known(e, self.ex) {
            return Ok(Node::Is(v == true));
        }
        let op = s(&e[1]);
        Ok(match op {
            "not" => not(self.formula(&e[2])?),
            "and" => and(self.formula(&e[2])?, self.formula(&e[3])?),
            "or" => or(self.formula(&e[2])?, self.formula(&e[3])?),
            "match" => {
                let mut earlier = Node::Is(false);
                let mut result = Node::Is(false);
                for arm in arr(&e[3]) {
                    // Patterns never repeat, so arms cannot shadow each other.
                    let test = |t: &mut Self| -> Result<Node, String> {
                        let mut any = Node::Is(false);
                        for p in arr(&arm[0]) {
                            let v = known(p, t.ex).ok_or("PATTERN")?;
                            any = or(any, t.against("==", &e[2], &v)?);
                        }
                        Ok(any)
                    };
                    result = or(result, and(test(self)?, self.formula(&arm[1])?));
                    earlier = or(earlier, test(self)?);
                }
                if e[4].is_array() {
                    result = or(result, and(not(earlier), self.formula(&e[4])?));
                }
                result
            }
            "in" if e[3][1] == "list"
                && arr(&e[3][2]).iter().all(|x| known(x, self.ex).is_some()) =>
            {
                let mut any = Node::Is(false);
                for x in arr(&e[3][2]) {
                    let v = known(x, self.ex).ok_or("PATTERN")?;
                    any = or(any, self.against("==", &e[2], &v)?);
                }
                any
            }
            "==" | "!=" | "<" | "<=" | ">" | ">=" => {
                let flipped = match op {
                    "<" => ">",
                    "<=" => ">=",
                    ">" => "<",
                    ">=" => "<=",
                    _ => op,
                };
                match (known(&e[2], self.ex), known(&e[3], self.ex)) {
                    (None, Some(v)) => self.against(op, &e[2], &v)?,
                    (Some(v), None) => self.against(flipped, &e[3], &v)?,
                    (Some(a), Some(b)) => {
                        let c = engine::order(&a, &b, s(&e[2][0])).map_err(|_| "ORDER")?;
                        Node::Is(match op {
                            "==" => a == b,
                            "!=" => a != b,
                            "<" => c.is_lt(),
                            "<=" => c.is_le(),
                            ">" => c.is_gt(),
                            _ => c.is_ge(),
                        })
                    }
                    _ => {
                        // Two unknowns are below, equal to or above each other.
                        let keys = (e[2].to_string(), e[3].to_string());
                        let swap = keys.0 > keys.1;
                        let (a, b) = if swap { (&e[3], &e[2]) } else { (&e[2], &e[3]) };
                        let name = |r: &str| r.to_owned();
                        let regions = if ordered(s(&e[2][0])) {
                            vec![name("less"), name("equal"), name("greater")]
                        } else {
                            vec![name("different"), name("equal")]
                        };
                        let holds = match if swap { flipped } else { op } {
                            "==" => [false, true, false],
                            "!=" => [true, false, true],
                            "<" => [true, false, false],
                            "<=" => [true, true, false],
                            ">" => [false, false, true],
                            _ => [false, true, true],
                        };
                        let holds = holds[..regions.len()].to_vec();
                        let text = format!("{} compared with {}", label(a), label(b));
                        let v = self.variable(json!([a, b]).to_string(), text, regions);
                        Node::Test(v, holds)
                    }
                }
            }
            _ => self.flag(e),
        })
    }
    fn describe(&self, state: &[usize]) -> String {
        let parts: Vec<_> = self
            .domains
            .iter()
            .zip(state)
            .map(|(d, r)| format!("{} is {}", d.label, d.regions[*r]))
            .collect();
        parts.join(", ")
    }
}

/// A value in region `r` of the points, or null if none can be written down.
fn sample(points: &[V], r: usize, ty: &str) -> V {
    let i = r / 2;
    if r % 2 == 1 {
        return points[i].clone();
    }
    if !matches!(ty, "USD" | "Int64" | "Decimal") {
        return V::Null;
    }
    let unit = json!(if ty == "USD" { "0.01" } else { "1" });
    let near = if i == 0 {
        arithmetic::apply("-", &points[0], ty, &unit, ty)
    } else {
        arithmetic::apply("+", &points[i - 1], ty, &unit, ty)
    };
    let below = |v: &V| {
        i == 0 || i == points.len() || engine::order(v, &points[i], ty).is_ok_and(|o| o.is_lt())
    };
    near.filter(below).unwrap_or(V::Null)
}

/// A case in which a condition holds.
pub struct Witness {
    /// Each value the condition depends on.
    pub assign: V,
    /// The same values as a record, where they are fields of the proposal.
    pub proposal: V,
}
/// Find a case where `rule` holds and `limits` do too. `None` means no case can.
/// Limits too large to combine are dropped, which only finds more cases.
pub fn witness(rule: &V, limits: &[&V], ex: &V) -> Result<Option<Witness>, String> {
    let all: Vec<_> = std::iter::once(rule)
        .chain(limits.iter().copied())
        .collect();
    let found = match solve(&all, ex)? {
        Found::Unknown => solve(&[rule], ex)?,
        found => found,
    };
    let (domains, state) = match found {
        Found::Never => return Ok(None),
        Found::Unknown => (vec![], vec![]),
        Found::Case(table, state) => (table.domains, state),
    };
    let mut out = Witness {
        assign: json!({}),
        proposal: json!({}),
    };
    let mut names = BTreeSet::new();
    compiler::visit(rule, &mut |e| {
        names.insert(e.to_string());
    });
    for (d, r) in domains.iter().zip(state) {
        // Leave out what only the other requirements depend on.
        if !names.contains(&d.subject.to_string()) {
            continue;
        }
        let value = d.values.get(r).unwrap_or(&V::Null);
        if value.is_null() {
            out.assign[&d.label] = json!(d.regions[r]);
            continue;
        }
        out.assign[&d.label] = value.clone();
        if d.subject[1] == "path"
            && let Some((_, fields)) = s(&d.subject[2]).split_once('.')
        {
            let mut at = &mut out.proposal;
            for f in fields.split('.') {
                at = &mut at[f];
            }
            *at = value.clone();
        }
    }
    Ok(Some(out))
}

enum Found<'a> {
    Never,
    Case(Table<'a>, Vec<usize>),
    /// There are too many cases to try.
    Unknown,
}
/// Can every rule hold at once? `None` when there are too many cases to say.
pub fn satisfiable(rules: &[&V], ex: &V) -> Result<Option<bool>, String> {
    Ok(match solve(rules, ex)? {
        Found::Never => Some(false),
        Found::Case(..) => Some(true),
        Found::Unknown => None,
    })
}
fn solve<'a>(rules: &[&V], ex: &'a V) -> Result<Found<'a>, String> {
    let mut table = Table {
        ex,
        points: BTreeMap::new(),
        index: BTreeMap::new(),
        domains: vec![],
    };
    rules.iter().for_each(|r| table.gather(r));
    let tests = rules
        .iter()
        .map(|r| table.formula(r))
        .collect::<Result<Vec<_>, _>>()?;
    let sizes: Vec<_> = table.domains.iter().map(|d| d.regions.len()).collect();
    let size = sizes.iter().try_fold(1usize, |a, n| a.checked_mul(*n));
    let Some(size) = size.filter(|n| *n <= STATES) else {
        return Ok(Found::Unknown);
    };
    let found = (0..size).find_map(|mut n| {
        let state: Vec<_> = sizes
            .iter()
            .map(|d| {
                let region = n % d;
                n /= d;
                region
            })
            .collect();
        tests.iter().all(|t| t.eval(&state)).then_some(state)
    });
    Ok(found.map_or(Found::Never, |state| Found::Case(table, state)))
}

/// What replacing one condition with another lets through. `null` means unknown.
pub fn compare(r: &V) -> Res {
    let differs = |a: &V, b: &V| {
        let not = json!(["Bool", "not", b]);
        satisfiable(&[a, &not], &r["exports"])
    };
    Ok(json!({"gains":differs(&r["new"], &r["old"])?,"losses":differs(&r["old"], &r["new"])?}))
}

/// Can evaluation end without a Boolean, for example on overflow or `none`?
fn partial(e: &V) -> bool {
    match s(&e[1]) {
        "lit" | "path" | "const" => false,
        "+" | "-" | "*" | "sum" | "count" | "any" | "all" => true,
        "call" => e[2] != "builtin.present" && e[2] != "builtin.known",
        "list" => arr(&e[2]).iter().any(partial),
        "not" | "field" => partial(&e[2]),
        "match" => {
            partial(&e[2])
                || arr(&e[3]).iter().any(|a| partial(&a[1]))
                || e[4].is_array() && partial(&e[4])
        }
        _ => partial(&e[2]) || partial(&e[3]),
    }
}

fn note(rule: &str, code: &str, result: &str, detail: String) -> V {
    json!({"rule":rule,"code":code,"result":result,"owner":"compiler","point":"build","detail":detail})
}

/// Reject tables with dead or missing branches and report the ones to review.
pub fn analyze(id: &str, d: &V, ex: &V) -> Result<Vec<V>, String> {
    let rules = arr(&d["rules"]);
    ensure(rules.len() <= 64, "DECISION_SIZE")?;
    let mut table = Table {
        ex,
        points: BTreeMap::new(),
        index: BTreeMap::new(),
        domains: vec![],
    };
    rules.iter().for_each(|r| table.gather(&r[1]));
    let tests = rules
        .iter()
        .map(|r| table.formula(&r[1]))
        .collect::<Result<Vec<_>, _>>()?;
    let mut checks = vec![];
    let n = rules.len();
    let size = table
        .domains
        .iter()
        .try_fold(1usize, |a, x| a.checked_mul(x.regions.len()));
    if size.is_some_and(|x| x <= STATES) {
        let mut first = vec![false; n];
        // both[i][j]: a state satisfying rules i and j. beyond[i][j]: i without j.
        let mut both: Vec<Vec<Option<String>>> = vec![vec![None; n]; n];
        let mut beyond = vec![vec![false; n]; n];
        let mut missing: Option<String> = None;
        let mut state = vec![0; table.domains.len()];
        loop {
            let hits: Vec<_> = (0..n).filter(|i| tests[*i].eval(&state)).collect();
            match hits.first() {
                Some(i) => first[*i] = true,
                None if missing.is_none() => missing = Some(table.describe(&state)),
                None => (),
            }
            for i in &hits {
                for j in 0..n {
                    if !hits.contains(&j) {
                        beyond[*i][j] = true;
                    } else if j > *i && both[*i][j].is_none() {
                        both[*i][j] = Some(table.describe(&state));
                    }
                }
            }
            let mut k = 0;
            while k < state.len() {
                state[k] += 1;
                if state[k] < table.domains[k].regions.len() {
                    break;
                }
                state[k] = 0;
                k += 1;
            }
            if k == state.len() {
                break;
            }
        }
        for (i, reached) in first.iter().enumerate() {
            ensure(
                *reached,
                &format!("DECISION_UNREACHABLE {}", s(&rules[i][0])),
            )?;
        }
        if let Some(witness) = &missing {
            ensure(
                d["otherwise"].is_array(),
                &format!("DECISION_MISSING_CASE when {witness}"),
            )?;
        } else {
            ensure(
                d["otherwise"].is_null(),
                "DECISION_UNREACHABLE otherwise, every case is covered",
            )?;
        }
        for i in 0..n {
            for j in i + 1..n {
                let Some(witness) = &both[i][j] else { continue };
                let (a, b) = (s(&rules[i][0]), s(&rules[j][0]));
                ensure(
                    d["exclusive"] != true,
                    &format!("DECISION_OVERLAP {a} and {b} when {witness}"),
                )?;
                checks.push(if rules[i][2] == rules[j][2] {
                    note(b, "OVERLAP", "PROVEN", format!("Same outcome as {a}."))
                } else if !beyond[i][j] {
                    note(b, "OVERLAP", "PROVEN", format!("{a} is a special case."))
                } else {
                    let text = format!("{a} wins by order alone when {witness}.");
                    note(b, "AMBIGUOUS_PRIORITY", "WARNING", text)
                });
            }
        }
    } else {
        ensure(d["exclusive"] != true, "DECISION_SIZE")?;
        ensure(d["otherwise"].is_array(), "DECISION_MISSING_CASE unproven")?;
        let text = "Too many combinations to prove. Split the table.".into();
        checks.push(note(id, "DECISION_UNPROVEN", "WARNING", text));
    }
    let waits = s(&d["waits"][0]);
    for outcome in arr(&d["outcomes"]).iter().map(s) {
        if outcome != waits && HOLDS.contains(&outcome) {
            let text = format!("Bound {outcome} with a waits clause.");
            checks.push(note(id, "UNBOUNDED_WAIT", "WARNING", text));
        }
    }
    if waits.is_empty() {
        for r in rules.iter().filter(|r| partial(&r[1])) {
            let text = "The condition may not evaluate. Add a waits clause.".into();
            checks.push(note(s(&r[0]), "UNRESOLVED_INPUT", "WARNING", text));
        }
    }
    let unused: Vec<_> = arr(&ex["enums"][s(&d["returns"])])
        .iter()
        .filter(|m| !arr(&d["outcomes"]).contains(m))
        .map(s)
        .collect();
    if !unused.is_empty() {
        let text = format!("Never returns {}.", unused.join(", "));
        checks.push(note(id, "OUTCOME_UNUSED", "WARNING", text));
    }
    Ok(checks)
}
