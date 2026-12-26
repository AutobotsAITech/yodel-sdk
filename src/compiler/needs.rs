//! Evidence requirements. A group says which looked-up facts permit an action, and is
//! written out in full inside each action that satisfies it.
use super::*;
use crate::engine::{DEPTH, LEAVES};

/// The proposal a group is about: its name in the group, its type and its name in the
/// action that the group is written into.
struct About<'a> {
    binder: &'a str,
    ty: &'a str,
    root: &'a str,
}

impl Env<'_> {
    /// Refuse a group that needs itself, and work out how large each one gets before
    /// any is written out. Two uses of a group count twice.
    pub(super) fn check_requirements(&self) -> Result<BTreeMap<String, (usize, usize)>, Problem> {
        let mut sizes = BTreeMap::new();
        for (id, d) in obj(self.decls) {
            if d["kind"] == "requirement" {
                self.size(id, &mut vec![], &mut sizes)
                    .map_err(|text| Problem {
                        text,
                        rule: id.clone(),
                        ..Default::default()
                    })?;
            }
        }
        Ok(sizes)
    }
    /// How many facts a group asks for, and how deep its blocks go.
    fn size(
        &self,
        id: &str,
        open: &mut Vec<String>,
        sizes: &mut BTreeMap<String, (usize, usize)>,
    ) -> Result<(usize, usize), String> {
        if let Some(known) = sizes.get(id) {
            return Ok(*known);
        }
        if let Some(first) = open.iter().position(|x| x == id) {
            let mut path = open[first..].to_vec();
            path.push(id.to_owned());
            return Err(format!("REQUIREMENT_CYCLE {}", path.join(" -> ")));
        }
        ensure(
            open.len() < 256,
            &format!("REQUIREMENT_LIMIT {id} nests too deep"),
        )?;
        open.push(id.to_owned());
        let found = self.weigh(&self.decls[id]["of"], open, sizes)?;
        open.pop();
        sizes.insert(id.to_owned(), found);
        Ok(found)
    }
    fn weigh(
        &self,
        items: &V,
        open: &mut Vec<String>,
        sizes: &mut BTreeMap<String, (usize, usize)>,
    ) -> Result<(usize, usize), String> {
        let (mut leaves, mut depth) = (0usize, 0);
        for item in arr(items) {
            let (n, d) = match s(&item["op"]) {
                "need" => (1, 0),
                "satisfy" => self.size(&self.requirement(s(&item["group"]))?, open, sizes)?,
                _ => self.weigh(&item["of"], open, sizes)?,
            };
            leaves = leaves.saturating_add(n);
            depth = depth.max(d);
        }
        Ok((leaves, depth + 1))
    }
    fn requirement(&self, name: &str) -> Result<String, String> {
        let known = self.local_kind(name) == "requirement";
        ensure(known, &format!("NAME_UNKNOWN requirement {name}"))?;
        Ok(self.local(name))
    }
    /// Check a group where it is declared, whether or not an action satisfies it.
    pub(super) fn group(&mut self, id: &str, d: &V) -> Result<(), String> {
        let ty = self.typ(s(&d["input"][1]))?;
        let record = self.ex["records"][&ty].is_object();
        ensure(record, "TYPE_UNKNOWN")?;
        let root = s(&d["input"][0]);
        let about = About {
            binder: root,
            ty: &ty,
            root,
        };
        // Only the actions that satisfy it depend on what it reads.
        let before = (self.deps.clone(), self.reads.len(), self.used.clone());
        self.items(&d["of"], &about, id, None)?;
        (self.deps, self.used) = (before.0, before.2);
        self.reads.truncate(before.1);
        Ok(())
    }
    /// Write out what an action has to satisfy.
    pub(super) fn satisfy(&mut self, id: &str, v: &mut V) -> Result<(), String> {
        let Some(wanted) = v.as_object_mut().and_then(|m| m.remove("satisfy")) else {
            return Ok(());
        };
        // Only a proposal that is about to be sent is held to these.
        ensure(
            arr(&v["effect"]).iter().any(|e| e == "write"),
            &format!("REQUIREMENT_EFFECT {id}"),
        )?;
        let (root, ty) = (s(&v["input"][0]).to_owned(), s(&v["input"][1]).to_owned());
        let (mut leaves, mut groups) = (0usize, BTreeSet::new());
        let mut out = vec![];
        for w in arr(&wanted) {
            let (key, name, binder) = (s(&w[0]), s(&w[1]), s(&w[2]));
            let group = self.requirement(name)?;
            ensure(
                groups.insert(group.clone()),
                &format!("REQUIREMENT_DUPLICATE {name}"),
            )?;
            let (n, depth) = self.sizes[&group];
            leaves = leaves.saturating_add(n);
            ensure(
                leaves <= LEAVES && depth <= DEPTH,
                &format!("REQUIREMENT_LIMIT {id} asks for {leaves} facts, {depth} blocks deep"),
            )?;
            let about = About {
                binder: &root,
                ty: &ty,
                root: &root,
            };
            self.passes(&group, binder, &about)?;
            out.push(self.expand(&group, &about, key)?);
        }
        self.features.insert("requirements");
        v["requirements"] = json!(out);
        Ok(())
    }
    /// A group is only ever given the whole proposal, under the name it has here.
    fn passes(&self, group: &str, binder: &str, about: &About) -> Result<(), String> {
        ensure(
            binder == about.binder,
            &format!("REQUIREMENT_BINDER {binder} should be {}", about.binder),
        )?;
        let wants = self.typ(s(&self.decls[group]["input"][1]))?;
        ensure(
            wants == about.ty,
            &format!("TYPE expected {wants} got {}", about.ty),
        )
    }
    fn expand(&mut self, group: &str, about: &About, id: &str) -> Res {
        let d = &self.decls[group];
        let inner = About {
            binder: s(&d["input"][0]),
            ..*about
        };
        let of = self.items(&d["of"], &inner, id, Some(group))?;
        Ok(json!({"id":id,"op":"all","name":group,"of":of}))
    }
    /// Check the items of one block. If `site` says where the block was written, also
    /// write out the groups it names, and note where each part came from.
    fn items(&mut self, items: &V, about: &About, id: &str, site: Option<&str>) -> Res {
        let mut seen = BTreeSet::new();
        let mut out = vec![];
        for (i, item) in arr(items).iter().enumerate() {
            let key = format!("{id}.{}", i + 1);
            let from = site.map(|site| format!("{site}.{}", i + 1));
            if let Some(from) = &from {
                self.sites.push((key.clone(), from.clone()));
            }
            let mut once = |what: String, name: &V| {
                ensure(
                    seen.insert(what),
                    &format!("REQUIREMENT_DUPLICATE {}", s(name)),
                )
            };
            out.push(match s(&item["op"]) {
                "need" => {
                    once(
                        format!("{}({})", self.local(s(&item["fact"])), s(&item["key"])),
                        &item["fact"],
                    )?;
                    self.need(item, about, &key)?
                }
                "satisfy" => {
                    let group = self.requirement(s(&item["group"]))?;
                    once(group.clone(), &item["group"])?;
                    self.passes(&group, s(&item["binder"]), about)?;
                    if site.is_some() {
                        self.expand(&group, about, &key)?
                    } else {
                        V::Null
                    }
                }
                _ => {
                    let mut branches = vec![];
                    for (n, branch) in arr(&item["of"]).iter().enumerate() {
                        ensure(
                            !arr(&item["of"])[..n].contains(branch),
                            "REQUIREMENT_DUPLICATE branch",
                        )?;
                        let key = format!("{key}.{}", n + 1);
                        let from = from.as_ref().map(|from| format!("{from}.{}", n + 1));
                        if let Some(from) = &from {
                            self.sites.push((key.clone(), from.clone()));
                        }
                        let of = self.items(&branch["of"], about, &key, from.as_deref())?;
                        branches.push(json!({"id":key,"op":"all","of":of}));
                    }
                    json!({"id":key,"op":"any","of":branches})
                }
            });
        }
        Ok(json!(out))
    }
    /// One fact, the key to find it by and the least age that anything allows it.
    fn need(&mut self, item: &V, about: &About, id: &str) -> Res {
        let name = s(&item["fact"]);
        ensure(
            self.local_kind(name) == "fact",
            &format!("NAME_UNKNOWN fact {name}"),
        )?;
        let fact = self.local(name);
        let path = s(&item["key"]);
        let rest = path.strip_prefix(about.binder);
        let rest = rest.filter(|r| r.starts_with('.')).ok_or_else(|| {
            format!(
                "REQUIREMENT_KEY {path} has to be a field of {}",
                about.binder
            )
        })?;
        let scope = Scope::from([(about.root.to_owned(), about.ty.to_owned())]);
        let key = format!("{}{rest}", about.root);
        let ty = self.path(&scope, &key)?;
        let wants = self.typ(s(&self.decls[&fact]["input"][1]))?;
        ensure(
            optional(&ty).is_none(),
            &format!("REQUIREMENT_KEY {path} may be missing"),
        )?;
        ensure(
            ty == wants,
            &format!("REQUIREMENT_KEY {path} is {ty} but {name} is found by {wants}"),
        )?;
        let mut age = item["age"].clone();
        if age[1] == "path" {
            let name = s(&age[2]);
            let known = self.decls[&self.local(name)]["param"] == true;
            ensure(known, &format!("REQUIREMENT_AGE {name}"))?;
            self.expr(&mut age, &Scope::new(), id, "Duration")?;
        }
        ensure(
            age[0] == "Duration",
            &format!("TYPE expected Duration got {}", s(&age[0])),
        )?;
        let limit = |e: &V| s(&e[2]).parse::<i64>().ok().filter(|n| *n > 0);
        let mut least = limit(&age).ok_or("DURATION")?;
        if self.decls[&fact].get("fresh").is_some() {
            let declared = self.age(&json!(["?", "call", fact]))?;
            self.spread(&fact, id);
            least = least.min(limit(&declared).ok_or("DURATION")?);
        }
        let issuer = self.foreign(s(&self.decls[&fact]["from"]));
        self.part = Part::Rule;
        self.read(&scope, &key, id)?;
        self.dep(&key, id, "current");
        self.dep(&issuer, id, "continuous");
        Ok(
            json!({"id":id,"op":"need","fact":fact,"key":key,"age":least.to_string(),"issuer":issuer}),
        )
    }
    /// Whether an action can only pass with an observation of its own proposal that is
    /// younger than `limit`. A choice promises that only if every branch does.
    pub(super) fn grouped_within(&self, node: &V, ty: &str, limit: i64) -> bool {
        let mut of = arr(&node["of"]).iter();
        match s(&node["op"]) {
            "need" => {
                let returns = self.typ(s(&self.decls[s(&node["fact"])]["returns"]));
                returns.is_ok_and(|t| t == ty)
                    && s(&node["age"]).parse::<i64>().is_ok_and(|n| n <= limit)
            }
            "any" => of.all(|x| self.grouped_within(x, ty, limit)),
            _ => of.any(|x| self.grouped_within(x, ty, limit)),
        }
    }
}
