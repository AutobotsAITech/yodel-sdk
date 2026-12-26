//! Read `scenarios.test`. A scenario is data: nothing in it is run, imported or
//! worked out, so reading one can't do anything.
use super::*;

const SCENARIOS: usize = 512;
const PATCHES: usize = 64;
const ASSERTIONS: usize = 32;
const SEGMENTS: usize = 16;

impl<'a> Parser<'a> {
    fn line(&self, i: usize) -> usize {
        let at = self.ts[i.min(self.ts.len() - 1)].1;
        self.source[..at].matches('\n').count() + 1
    }
    /// A name with its numbered parts, as in `BuyItem.allow.1.require.4`.
    fn qualified(&mut self) -> Result<String, String> {
        let mut name = self.word()?.to_owned();
        while self.take(".") {
            let part = self.pop()?;
            // `Group.1.2` reaches here as the one number 1.2.
            let plain = part
                .split('.')
                .all(|p| !p.is_empty() && p.chars().all(|c| c.is_ascii_alphanumeric() || c == '_'));
            ensure(plain, "NAME_EXPECTED")?;
            name.push('.');
            name.push_str(part);
        }
        Ok(name)
    }
    fn patch(&mut self) -> Res {
        let i = self.i;
        let mut path = vec![json!(self.word()?)];
        loop {
            ensure(path.len() <= SEGMENTS, "SCENARIO_LIMIT")?;
            if self.take(".") {
                path.push(json!(self.word()?));
            } else if self.take("[") {
                let t = self.pop()?;
                let n = t
                    .parse::<u32>()
                    .ok()
                    .filter(|_| t.bytes().all(|c| c.is_ascii_digit()));
                path.push(json!(n.ok_or_else(|| format!("SCENARIO_INDEX {t}"))?));
                self.want("]")?;
            } else {
                break;
            }
        }
        self.want("=")?;
        let t = self.peek();
        let value = if matches!(t, "date" | "instant") {
            self.expr(5, 0)?
        } else {
            let plain = t.starts_with(|c: char| c.is_ascii_digit() || matches!(c, '-' | '$' | '"'))
                || matches!(t, "true" | "false");
            ensure(plain, &format!("SCENARIO_LITERAL {t}"))?;
            literal(self.pop()?)?
        };
        Ok(json!({"path":path,"type":value[0],"value":value[2],"line":self.line(i)}))
    }
    fn chosen(&mut self, among: &[&str], what: &str) -> Result<&'a str, String> {
        let t = self.pop()?;
        ensure(
            among.contains(&t),
            &format!("SCENARIO_{what} {t} is not one of {}", among.join(", ")),
        )?;
        Ok(t)
    }
    fn assertion(&mut self) -> Res {
        let i = self.i;
        let kind = self.word()?;
        let mut out = match kind {
            "rule" => {
                let name = self.qualified()?;
                self.want("failed")?;
                json!({"name":name})
            }
            "approval" | "refresh" => json!({"name":self.reference()?}),
            "fact" => {
                let name = self.reference()?;
                self.want("is")?;
                json!({"name":name,"is":self.chosen(&engine::STATUSES, "STATUS")?})
            }
            "requirement" => {
                let name = self.qualified()?;
                self.want("is")?;
                json!({"name":name,"is":self.chosen(&engine::GROUPS, "STATUS")?})
            }
            _ => return Err(format!("SCENARIO_ASSERTION {kind}")),
        };
        out["kind"] = json!(kind);
        out["line"] = json!(self.line(i));
        Ok(out)
    }
    fn scenario(&mut self) -> Res {
        let i = self.i;
        self.want("test")?;
        let title = self.text()?;
        self.rule = title.clone();
        self.want("for")?;
        let goal = self.reference()?;
        self.want("{")?;
        self.want("given")?;
        self.want("fixture")?;
        self.want("(")?;
        let fixture = self.text()?;
        self.want(")")?;
        let mut patches: Vec<V> = vec![];
        if self.take("with") {
            self.want("{")?;
            loop {
                ensure(patches.len() < PATCHES, "SCENARIO_LIMIT")?;
                let patch = self.patch()?;
                let path = arr(&patch["path"]);
                let overlaps = |other: &V| {
                    let other = arr(&other["path"]);
                    path.starts_with(other) || other.starts_with(path)
                };
                ensure(!patches.iter().any(overlaps), "SCENARIO_OVERLAP")?;
                patches.push(patch);
                if !self.take(",") {
                    break;
                }
            }
            self.want("}")?;
        }
        let mut approve: Vec<V> = vec![];
        while self.take("approve") {
            let role = json!(self.reference()?);
            ensure(!approve.contains(&role), "DUPLICATE")?;
            approve.push(role);
        }
        self.want("expect")?;
        let verdict = self.chosen(&engine::VERDICTS, "VERDICT")?;
        let mut assertions = vec![];
        while self.take("expect") {
            ensure(assertions.len() < ASSERTIONS, "SCENARIO_LIMIT")?;
            assertions.push(self.assertion()?);
        }
        self.want("}")?;
        let span =
            json!({"start":self.ts[i].1.to_string(),"end":self.ts[self.i - 1].2.to_string()});
        Ok(
            json!({"title":title,"goal":goal,"fixture":fixture,"patches":patches,"approve":approve,"verdict":verdict,"assertions":assertions,"line":self.line(i),"span":span}),
        )
    }
    fn suite(&mut self) -> Res {
        let mut titles = BTreeSet::new();
        let mut found = vec![];
        while !self.peek().is_empty() {
            ensure(found.len() < SCENARIOS, "SCENARIO_LIMIT")?;
            let i = self.i;
            let one = self.scenario()?;
            if !titles.insert(s(&one["title"]).to_owned()) {
                self.i = i;
                return Err("SCENARIO_DUPLICATE".into());
            }
            found.push(one);
        }
        ensure(!found.is_empty(), "EMPTY")?;
        Ok(json!({"version":"1","scenarios":found}))
    }
}

pub fn suite(source: &str) -> Result<V, Problem> {
    let mut p =
        parser("", source, "scenarios.test", LANGUAGE, Dots::Any).map_err(|e| unread("", &e))?;
    p.suite().map_err(|e| p.problem(e))
}
