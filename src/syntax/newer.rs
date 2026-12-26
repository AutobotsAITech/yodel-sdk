//! Declarations that language 2.1 adds. Their words are ordinary names in 2.0.
use super::*;

/// The types a parameter may have.
pub const SCALARS: &str = "Bool Text Int64 Decimal USD Duration";

impl<'a> Parser<'a> {
    pub(super) fn newer(&self) -> bool {
        self.language != LANGUAGE
    }
    /// Refuse a name where only a literal is read. A parameter would look like it works.
    pub(super) fn fixed(&self) -> Result<(), String> {
        let t = self.peek();
        let name = t.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_');
        ensure(!self.newer() || !name, &format!("PARAM_POSITION {t}"))
    }
    fn scalar(&mut self) -> Res {
        let t = self.peek();
        let plain = t.starts_with(|c: char| c.is_ascii_digit() || matches!(c, '-' | '$' | '"'))
            || matches!(t, "true" | "false" | "none");
        ensure(plain, &format!("PARAM_LITERAL {t}"))?;
        literal(self.pop()?)
    }
    /// `param Limit: USD = $100 within [$0 .. $300]`, up to the type and the values.
    /// Whether they fit each other is checked together with what the project sets.
    pub(super) fn parameter(&mut self, v: &mut V, id: &str) -> Result<(), String> {
        let i = self.i;
        self.want(":")?;
        let ty = self.reference()?;
        ensure(
            SCALARS.split_whitespace().any(|k| k == ty),
            &format!("PARAM_SCALAR {ty}"),
        )?;
        v["type"] = json!(ty);
        self.span(&format!("{id}.type"), i);
        self.want("=")?;
        let i = self.i;
        v["default"] = self.scalar()?;
        self.span(&format!("{id}.default"), i);
        v["bounds"] = V::Null;
        let i = self.i;
        if self.take("within") {
            self.want("[")?;
            let low = self.scalar()?;
            self.want(".")?;
            let joined = self.ts[self.i - 1].2 == self.ts[self.i].1;
            ensure(joined, &self.expected(".."))?;
            self.want(".")?;
            v["bounds"] = json!([low, self.scalar()?]);
            self.want("]")?;
            self.span(&format!("{id}.bounds"), i);
        }
        Ok(())
    }
    /// `satisfy Group(p)`, as the group and the name it is given.
    pub(super) fn satisfy(&mut self) -> Result<(String, String), String> {
        self.want("satisfy")?;
        let group = self.reference()?;
        self.want("(")?;
        let binder = self.name()?.to_owned();
        self.want(")")?;
        Ok((group, binder))
    }
    /// What has to hold together between one pair of braces.
    pub(super) fn needs(&mut self, id: &str, depth: u8) -> Res {
        ensure(depth < 32, "NESTING")?;
        self.want("{")?;
        let mut items = vec![];
        while !self.take("}") {
            let i = self.i;
            let key = format!("{id}.{}", items.len() + 1);
            items.push(match self.peek() {
                "need" => {
                    self.pop()?;
                    let fact = self.reference()?;
                    self.want("(")?;
                    let path = self.path()?;
                    self.want(")")?;
                    self.want("fresh")?;
                    let age = self.peek();
                    let age = if age.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_') {
                        json!(["?", "path", self.reference()?])
                    } else {
                        literal(self.pop()?)?
                    };
                    json!({"op":"need","fact":fact,"key":path,"age":age})
                }
                "either" => {
                    self.pop()?;
                    let mut branches = vec![];
                    loop {
                        let i = self.i;
                        let branch = format!("{key}.{}", branches.len() + 1);
                        let of = self.needs(&branch, depth + 1)?;
                        self.span(&branch, i);
                        branches.push(json!({"op":"all","of":of}));
                        if !self.take("or") {
                            break;
                        }
                    }
                    ensure(branches.len() > 1, &self.expected("or"))?;
                    json!({"op":"any","of":branches})
                }
                "satisfy" => {
                    let (group, binder) = self.satisfy()?;
                    json!({"op":"satisfy","group":group,"binder":binder})
                }
                _ => return Err(self.expected("need, either or satisfy")),
            });
            self.span(&key, i);
        }
        ensure(!items.is_empty(), "REQUIREMENT_EMPTY")?;
        Ok(json!(items))
    }
}
