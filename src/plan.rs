//! A plan carries out several actions, each in a run of its own, and undoes what it
//! did if a later one fails. One answer from a person covers all of them.
use crate::*;

/// The field of an action's proposal that says how much of a meter it uses.
fn amount<'a>(meter: &str, action: &V, decls: &'a V, ex: &'a V) -> Result<Option<&'a str>, String> {
    Ok(engine::manifest(s(action), decls, ex)?["amounts"][meter].as_str())
}
/// The checks that need the connectors' manifests.
pub fn check(plan: &V, decls: &V, ex: &V) -> Result<(), String> {
    for step in arr(&plan["steps"]) {
        for meter in obj(&plan["budget"]).keys() {
            ensure(
                amount(meter, &step[1], decls, ex)?.is_some(),
                &format!("BUDGET_UNMETERED {meter} {}", s(&step[1])),
            )?
        }
        if step[2].is_null() {
            continue;
        }
        // The plan's yes stands in for this approval while the cost is within its
        // limit. An undo that didn't always ask would go ahead at any cost.
        let asks = arr(&decls[s(&step[2])]["approval"]).iter().any(|a| {
            a["role"] == plan["approval"]["role"] && a["when"] == json!(["Bool", "lit", true])
        });
        ensure(asks, &format!("PLAN_UNASKED {}", s(&step[2])))?;
        // Otherwise nothing says how much of the limit an undo uses.
        if !plan["undo"].is_null() {
            ensure(
                amount("liability", &step[2], decls, ex)?.is_some(),
                &format!("BUDGET_UNMETERED liability {}", s(&step[2])),
            )?
        }
    }
    Ok(())
}
fn find(r: &V) -> Result<(&str, &V), String> {
    let program = &r["program"];
    engine::supported(program, &r["exports"])?;
    let id = s(&r["plan"]);
    let plan = &program["decls"][id];
    ensure(plan["kind"] == "plan", "NAME_UNKNOWN plan")?;
    Ok((id, plan))
}
fn evaluate(r: &V, snap: &V) -> Res {
    engine::run(
        &json!({"op":"evaluate","program":r["program"],"exports":r["exports"],"snapshot":snap}),
    )
}
/// Decide one proposal as if `role` had just approved it. The policy's other rules
/// still apply, and so do answers from other roles and an earlier no.
fn granted(r: &V, snap: &V, found: &V, role: &V) -> Res {
    let mut snap = snap.clone();
    let mut approvals = arr(&snap["approvals"]).to_vec();
    approvals.push(json!({"role":role,"issued":snap["cutoff"],"fingerprint":found["fingerprint"],"declined":false,"revoked":false,"used":false}));
    snap["approvals"] = json!(approvals);
    evaluate(r, &snap)
}
fn add(a: &V, b: &V) -> Res {
    arithmetic::apply("+", a, "USD", b, "USD").ok_or_else(|| "AMOUNT".into())
}
fn over(total: &V, limit: &V) -> Result<bool, String> {
    Ok(engine::order(total, limit, "USD")?.is_gt())
}
/// A negative amount would make room for another under a limit.
fn positive(v: &V, what: &str) -> Result<(), String> {
    ensure(!s(v).starts_with('-'), &format!("PLAN_AMOUNT {what}"))
}
/// The most that undoing may cost without asking again, or null to always ask.
fn cap(plan: &V, request: &V, ex: &V) -> Res {
    if plan["undo"].is_null() {
        return Ok(V::Null);
    }
    engine::value(&plan["undo"], s(&plan["input"][0]), request, ex)
        .ok_or_else(|| "PLAN_LIMIT".into())
}

/// Judge every step before any of them runs. `steps` holds one snapshot for each, in
/// order and with one candidate, and `approvals` the answers to the whole plan.
///
/// Each step counts what the ones before it will have spent. If a step only needs
/// the role that approves the plan, the answer to the plan covers it.
pub fn review(r: &V) -> Res {
    let (id, plan) = find(r)?;
    let ex = &r["exports"];
    let decls = &r["program"]["decls"];
    let snaps = arr(&r["steps"]);
    ensure(
        !snaps.is_empty() && snaps.len() == arr(&plan["steps"]).len(),
        "PLAN_STEPS Give one snapshot for each step",
    )?;
    engine::check_approvals(&r["approvals"], ex)?;
    let first = &snaps[0];
    let role = &plan["approval"]["role"];
    let mut totals = json!({"spend":"0","liability":"0"});
    let mut claims = BTreeSet::new();
    let mut operations = BTreeSet::new();
    let mut reasons = BTreeSet::new();
    let mut steps = vec![];
    let mut terms = vec![];
    for (i, (step, given)) in arr(&plan["steps"]).iter().zip(snaps).enumerate() {
        let name = s(&step[0]);
        for key in [
            "request",
            "tenant",
            "subject",
            "principal",
            "spendCap",
            "epoch",
            "deadline",
            "instant",
            "cutoff",
        ] {
            ensure(
                given[key] == first[key],
                &format!("PLAN_SCOPE {name} {key}"),
            )?
        }
        ensure(given["action"] == step[1], &format!("PLAN_ACTION {name}"))?;
        let count = arr(&given["candidates"]).len();
        ensure(count == 1, &format!("PLAN_CANDIDATE {name}"))?;
        let mut snap = given.clone();
        for meter in ["spend", "liability"] {
            if let Some(used) = given["usage"].get(meter) {
                snap["usage"][meter] = add(used, &totals[meter])?
            }
        }
        let mut found = evaluate(r, &snap)?;
        let mut covered = false;
        if found["decision"]["verdict"] == "NEEDS_APPROVAL" {
            // Show what else is wrong, because a yes wouldn't help with that.
            let again = granted(r, &snap, &found, role)?;
            if again["decision"]["verdict"] != "NEEDS_APPROVAL" {
                covered = again["decision"]["verdict"] == "ALLOW";
                found = again
            }
        }
        let verdict = engine::rank(s(&found["decision"]["verdict"]));
        for reason in arr(&found["decision"]["reasons"]) {
            reasons.insert((
                verdict,
                i,
                s(&reason[0]).to_owned(),
                s(&reason[1]).to_owned(),
            ));
        }
        // Distinct claims can still address the same provider operation.
        // Reject the plan before the first irreversible effect.
        // A rejected step can have an ID derived from a null selection.
        if let Some(operation) = found["operation"].as_str()
            && !found["selected"].is_null()
            && !operations.insert(operation.to_owned())
        {
            reasons.insert((
                1,
                i,
                s(&step[1]).to_owned(),
                "OPERATION_CONFLICT".to_owned(),
            ));
        }
        // Two steps with one claim would block each other halfway.
        for claim in arr(&found["decision"]["claims"]) {
            if !claims.insert(s(claim).to_owned()) {
                reasons.insert((1, i, s(&step[1]).to_owned(), "CLAIM_CONFLICT".to_owned()));
            }
        }
        for meter in ["spend", "liability"] {
            if let Some(field) = amount(meter, &step[1], decls, ex)? {
                let used = &given["candidates"][0][field];
                positive(used, name)?;
                totals[meter] = add(&totals[meter], used)?
            }
        }
        terms.push(json!([name, found["operation"], found["fingerprint"]]));
        steps.push(json!({"step":name,"action":step[1],"undo":step[2],"covered":covered,"selected":found["selected"],"operation":found["operation"],"fingerprint":found["fingerprint"],"decision":found["decision"]}));
        if found["mentions"].is_array()
            && let Some(shown) = steps.last_mut()
        {
            shown["mentions"] = found["mentions"].clone()
        }
    }
    let last = steps.len();
    // Each step was held to this by itself, so hold them to it together too.
    if let Some(most) = first.get("spendCap")
        && over(&totals["spend"], most)?
    {
        let rule = "principal.spendCap".to_owned();
        reasons.insert((1, last, rule, "LIMIT_EXCEEDED".to_owned()));
    }
    for (meter, limit) in obj(&plan["budget"]) {
        let limit = engine::value(limit, s(&plan["input"][0]), &first["request"], ex)
            .ok_or("PLAN_LIMIT")?;
        if over(&totals[meter.as_str()], &limit)? {
            let rule = format!("{id}.budget.{meter}");
            reasons.insert((5, last, rule, "BUDGET_EXHAUSTED".to_owned()));
        }
    }
    let undo = cap(plan, &first["request"], ex)?;
    let fingerprint = digest(&json!([
        "plan",
        digest(&r["program"]),
        id,
        terms,
        totals,
        undo
    ]));
    let answers =
        json!({"approvals":r["approvals"],"cutoff":first["cutoff"],"instant":first["instant"]});
    let expires = &plan["approval"]["expires"][2];
    let missing = engine::unapproved(&answers, role, &fingerprint, expires);
    // Don't ask anybody to agree to a plan that can't go ahead.
    let possible = reasons.iter().all(|x| x.0 == 4);
    if let Some((priority, code)) = missing.filter(|x| possible || x.0 == 1) {
        reasons.insert((priority, last, format!("{id}.approval"), code.to_owned()));
    }
    let verdict = engine::verdict(reasons.first().map_or(6, |x| x.0));
    let reasons: Vec<_> = reasons.iter().map(|x| json!([x.2, x.3])).collect();
    Ok(
        json!({"plan":id,"decision":{"verdict":verdict,"reasons":reasons},"steps":steps,"totals":totals,"undo":undo,"fingerprint":fingerprint}),
    )
}

/// Decide whether to undo one step. `consent` is the yes to the plan, `fingerprint`
/// the plan it was given for and `paid` what earlier undos have cost.
///
/// The yes covers an undo while the total stays within the plan's limit. Past that,
/// or if the yes was revoked, the verdict stays NEEDS_APPROVAL. It also does if the
/// undo has something to tell whoever agreed, because the review didn't show it.
pub fn undo(r: &V) -> Res {
    let (_, plan) = find(r)?;
    let ex = &r["exports"];
    let snap = &r["snapshot"];
    let consent = &r["consent"];
    let step = arr(&plan["steps"])
        .iter()
        .find(|x| x[0] == r["step"])
        .ok_or("PLAN_STEP")?;
    ensure(
        step[2].is_string() && snap["action"] == step[2],
        &format!("PLAN_ACTION {}", s(&step[0])),
    )?;
    ensure(arr(&snap["candidates"]).len() == 1, "PLAN_CANDIDATE")?;
    engine::check_approvals(&json!([consent]), ex)?;
    types::check(&r["paid"], "USD", ex, &V::Null)?;
    positive(&r["paid"], "paid")?;
    let mut found = evaluate(r, snap)?;
    let limit = cap(plan, &snap["request"], ex)?;
    let field = amount("liability", &step[2], &r["program"]["decls"], ex)?;
    let mut total = V::Null;
    let mut covered = false;
    if let Some(field) = field {
        let fee = &snap["candidates"][0][field];
        total = add(&r["paid"], fee)?;
        positive(fee, s(&step[0]))?;
        let agreed = consent["role"] == plan["approval"]["role"]
            && consent["fingerprint"] == r["fingerprint"]
            && consent["declined"] != true
            && consent["revoked"] != true;
        let untold = arr(&r["program"]["decls"][s(&step[2])]["approval"])
            .iter()
            .enumerate()
            .filter(|(_, a)| a["role"] == plan["approval"]["role"])
            .map(|(i, a)| engine::approval_id(s(&step[2]), i, a))
            .any(|id| arr(&found["mentions"]).iter().any(|m| m[0] == id));
        if found["decision"]["verdict"] == "NEEDS_APPROVAL"
            && agreed
            && !untold
            && !limit.is_null()
            && !over(&total, &limit)?
        {
            let again = granted(r, snap, &found, &plan["approval"]["role"])?;
            if again["decision"]["verdict"] == "ALLOW" {
                covered = true;
                found = again
            }
        }
    }
    found["covered"] = json!(covered);
    found["undo"] = json!({"total":total,"limit":limit});
    Ok(found)
}

/// What `yodel verify` can say about a plan: its claim, verdict and what it rests on.
pub fn claims(id: &str, plan: &V, decls: &V) -> Vec<(&'static str, String, V)> {
    let short = |v: &V| s(v).rsplit('.').next().unwrap().to_owned();
    let name = id.rsplit('.').next().unwrap();
    let mut rows = vec![
        (
            "PROVEN",
            format!("Every step of {name} but the last has a way back"),
            json!({"rule":id}),
        ),
        (
            "RUNTIME_CHECK",
            format!("{name} undoes nothing while a request is open"),
            json!({"rule":id,"guard":"yodel.plan.Plan settles the request first"}),
        ),
    ];
    let rule = format!("{id}.undo");
    let guard = json!({"rule":rule,"guard":"The evaluator adds up what each undo costs"});
    if !plan["undo"].is_null() {
        let limit = decision::label(&plan["undo"]);
        rows.push((
            "RUNTIME_CHECK",
            format!("Undoing {name} never costs more than {limit} without asking"),
            guard,
        ));
    }
    let mut seen = BTreeSet::new();
    for step in arr(&plan["steps"]) {
        if step[2].is_null() || !seen.insert((s(&step[1]), s(&step[2]))) {
            continue;
        }
        let needs = arr(&decls[s(&step[2])]["requires"]);
        let depends: Vec<_> = needs.iter().map(short).collect();
        let (does, undoes) = (short(&step[1]), short(&step[2]));
        rows.push((
            "EXTERNAL",
            format!("The provider lets {undoes} undo {does}"),
            json!({"depends":depends}),
        ));
    }
    rows
}
