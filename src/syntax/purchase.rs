//! A versioned source expansion. Only identifiers and checked literals are
//! substituted. The result goes through the ordinary parser and compiler.
use super::*;

impl Parser<'_> {
    fn purchase(&mut self) -> Result<String, String> {
        let mut imports = Vec::new();
        let mut includes = Vec::new();
        self.header(&mut imports, &mut includes)?;
        ensure(imports.len() == 1 && includes.is_empty(), "PURCHASE_IMPORT")?;
        self.want("goal")?;
        let goal = self.name()?;
        self.want("for")?;
        let request = self.name()?;
        self.want(":")?;
        self.want("Request")?;
        self.want("{")?;
        self.want("use")?;
        self.want("SingleItemPurchase")?;
        self.want("version")?;
        ensure(self.pop()? == "1", "PURCHASE_VERSION")?;
        self.want("{")?;
        self.want("item")?;
        self.want(request)?;
        self.want(".")?;
        let item = self.name()?;
        self.want("maximum")?;
        let maximum = self.pop()?;
        self.want("ask")?;
        let buyer = self.name()?;
        self.want("above")?;
        let threshold = self.pop()?;
        let (cap, ask) = (literal(maximum)?, literal(threshold)?);
        ensure(
            cap[0] == "USD"
                && ask[0] == "USD"
                && !s(&ask[2]).starts_with('-')
                && !engine::order(&ask[2], &cap[2], "USD")?.is_gt(),
            "PURCHASE_LIMITS",
        )?;
        self.want("prefer")?;
        self.want("delivery")?;
        self.want("within")?;
        let delivery = self.pop()?;
        ensure(literal(delivery)?[0] == "Duration", "PURCHASE_DELIVERY")?;
        self.want("}")?;
        self.want("}")?;
        ensure(self.peek().is_empty(), "PURCHASE_EXPAND_FIRST")?;
        let offer = if request == "p" { "offer" } else { "p" };
        let package = &imports[0];
        Ok(format!(
            r#"language 2.1
import {package}

goal {goal} for {request}: Request {{
    subject {request}.subject
    require history.clear
    budget {{ writes: 1 spend: {maximum} }}
    allow PlaceOrder as {offer} {{
        require {offer}.intent == {request}.subject
        require {offer}.item == {request}.{item}
        require {offer}.quantity == 1
        require {offer}.total <= {maximum}
        prefer {offer}.delivery <= {delivery}
    }}
}}

action PlaceOrder for p: Offer {{
    require p == Current(p.intent)
    approval {buyer} when p.total > {threshold} {{ expires 30m }}
    acquire Once(p.intent)
    confirm Placed
}}

fact Current for intent: Purchase returns Offer from Catalog fresh 15m
claim Once(intent: Purchase) {{ suppress 24h }}

evidence Placed for p: Offer observes e: Order {{
    issuer Shop
    require e matches p on intent, item
    require e.accepted and e.charged == p.total
}}
"#
        ))
    }
}

pub fn expand(source: &str) -> Result<Option<String>, String> {
    if !source.contains("SingleItemPurchase") {
        return Ok(None);
    }
    let mut reader = parser("", source, "", false)?;
    if reader
        .ts
        .windows(2)
        .any(|w| w[0].0 == "use" && w[1].0 == "SingleItemPurchase")
    {
        return reader.purchase().map(Some);
    }
    Ok(None)
}
