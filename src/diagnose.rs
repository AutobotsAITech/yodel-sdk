//! Turn compiler errors into something a person can act on: where the mistake
//! is, what it means and, where there is an obvious one, the fix.
use crate::syntax::Problem;
use crate::*;

fn distance(a: &str, b: &str) -> usize {
    let b: Vec<_> = b.chars().collect();
    let mut row: Vec<_> = (0..=b.len()).collect();
    for (i, x) in a.chars().enumerate() {
        let mut corner = i;
        row[0] = i + 1;
        for (j, y) in b.iter().enumerate() {
            let next = (corner + usize::from(x != *y))
                .min(row[j] + 1)
                .min(row[j + 1] + 1);
            corner = row[j + 1];
            row[j + 1] = next;
        }
    }
    row[b.len()]
}
fn nearest<'a>(name: &str, options: impl Iterator<Item = &'a str>) -> Option<&'a str> {
    let close = |o: &&str| distance(&name.to_lowercase(), &o.to_lowercase());
    options
        .min_by_key(close)
        .filter(|o| close(o) * 3 <= name.len().max(3))
}
const CLAUSES: &str = "subject apply allow prohibit invariant budget confirm require prefer track approval effect authority acquire execution requires issuer bind expires uses because mention fresh step undo within graph version satisfy need either";

/// Explain a message, given the source text of the rule it is about.
fn explain(text: &str, r: &V, names: &V) -> Option<String> {
    let ex = &r["exports"];
    let words: Vec<_> = text.split(' ').collect();
    let second = words.get(1).copied().unwrap_or("");
    let last = *words.last()?;
    Some(match words[0] {
        "FIELD" if words.len() == 4 => {
            let names = obj(&ex["records"][last]).keys().map(String::as_str);
            let hint = nearest(second, names).map(|n| format!(" Did you mean {n}?"));
            format!("{last} has no field {second}.{}", hint.unwrap_or_default())
        }
        "TYPE" if text.starts_with("TYPE expected USD got ") => {
            "Money needs a dollar sign, as in $300.".into()
        }
        "TYPE" if text.starts_with("TYPE expected Duration got ") => {
            "Durations need a unit, as in 30m, 4h or 7200s.".into()
        }
        "TYPE" if words.len() == 5 => format!("This is {last}, but {} is needed here.", words[2]),
        "SYNTAX" => match last {
            "=" => "Use == to compare two values.".into(),
            "," => "Write numbers without separators, as in $1300.".into(),
            word => {
                let near = nearest(word, CLAUSES.split(' ')).filter(|n| *n != word);
                let near = near.map(|n| format!("Did you mean {n}?"));
                return near.or_else(|| {
                    (word == "requires").then(|| "Did you mean require?".into())
                });
            }
        },
        "TOKEN" => match second {
            "&" => "Use and.".into(),
            "|" => "Use or.".into(),
            "!" => "Use not.".into(),
            "/" | "%" => "There is no division. Multiply by a Decimal instead.".into(),
            "'" => "Use double quotes.".into(),
            _ => "This character isn't part of the language.".into(),
        },
        "NAME_UNKNOWN" => {
            let local: Vec<_> = arr(names).iter().map(s).collect();
            let ours = ["functions", "constants", "readActions", "issuers", "graphs", "connectors", "enums"]
                .iter()
                .flat_map(|k| obj(&ex[*k]).keys().map(String::as_str))
                .chain(local.iter().copied())
                .chain(["roles", "authorities", "entities"].iter().flat_map(|k| arr(&ex[*k]).iter().map(s)));
            let hint = nearest(last, ours).filter(|n| *n != last);
            format!(
                "Nothing called {last} is declared here.{}",
                hint.map(|n| format!(" Did you mean {n}?")).unwrap_or_default()
            )
        }
        "PLAN_STRANDED" => format!("If a later step fails, nothing takes {second} back. Name an action after `undo`, or make this the last step."),
        "PLAN_ACTION" => format!("{second} has to be an action that writes and that the goal allows."),
        "PLAN_UNASKED" => format!("Give {second} an approval from the role that agrees to the plan, without `when`. The plan's yes covers it up to `undo within`, and anything above that asks."),
        "PLAN_UNDO" => "An action either does something in this plan or undoes it, not both.".into(),
        "PLAN_APPROVAL" => "Say who agrees to the whole plan, as in `approval Traveler { expires 30m }`.".into(),
        "PLAN_STEPS" => "A plan has between 2 and 16 steps, and a review needs a snapshot for each.".into(),
        "PLAN_INPUT" => format!("A plan takes the same request as the goal, which is {second}."),
        "PLAN_BUDGET" => "A plan limits spend or liability. Put other limits in a policy.".into(),
        "DUPLICATE" if words.len() == 2 => format!("Something else is already called {second}."),
        "SCOPE_REMOVED" => "Policies no longer take a scope. Write `policy Name {`.".into(),
        "LANGUAGE_VERSION" => format!("This compiler reads language {}.", syntax::LANGUAGES.join(" and ")),
        "INCLUDE_LANGUAGE" => format!("The module that includes this is older. Start it with `language {second}`, or write this file in the module's language."),
        "PARAM_SCALAR" => format!("A parameter is one of {}.", syntax::SCALARS.replace(' ', ", ")),
        "PARAM_LITERAL" => "A default or a bound is written out, as in $100, 15m or 3. It can't be worked out from something else.".into(),
        "PARAM_TYPE" if second == "expected" => format!("This parameter is {}, and the value is {last}.", words.get(2)?),
        "PARAM_TYPE" if last == "table" => "Write `[parameters]` in yodel.toml, with one line for each value.".into(),
        "PARAM_TYPE" => "Amounts and counts are strings in yodel.toml, durations are strings of milliseconds, and a Bool is true or false.".into(),
        "PARAM_RANGE" => "Change the value, or the bounds after `within`. Both ends are allowed.".into(),
        "PARAM_UNKNOWN" => format!("yodel.toml sets {second}, but this module declares no such parameter."),
        "PARAM_LANGUAGE" => "yodel.toml sets parameters. Start the module with `language 2.1` to declare them.".into(),
        "PARAM_POSITION" => format!("{second} can't be used here yet. Write the value out."),
        "REQUIREMENT_CYCLE" => "A requirement can't need itself. Follow the names above and remove one.".into(),
        "REQUIREMENT_LIMIT" => format!("All the requirements of one action may ask for {} facts, in blocks up to {} deep.", engine::LEAVES, engine::DEPTH),
        "REQUIREMENT_EMPTY" => "Say what is needed, as in `need Current(p.intent) fresh 15m`.".into(),
        "REQUIREMENT_DUPLICATE" => "This is asked for twice in the same place. Remove one.".into(),
        "REQUIREMENT_EFFECT" => "Only an action that writes can satisfy a requirement so far. Use `require fresh(...)`.".into(),
        "REQUIREMENT_BINDER" => "A requirement is about the whole proposal, so pass that and nothing else.".into(),
        "REQUIREMENT_KEY" => "Look the fact up by a field of the proposal that is always there and has the type the fact takes.".into(),
        "REQUIREMENT_AGE" => "Write a length of time, as in 15m, or name a Duration parameter.".into(),
        "SCENARIO_INDEX" => "Number the items of a list from 0, as in candidates[0].".into(),
        "SCENARIO_LITERAL" => "Set a field to a value that is written out, such as $100, 3, true, \"text\" or instant \"...\".".into(),
        "SCENARIO_ASSERTION" => "Expect a rule, an approval, a fact, a refresh or a requirement.".into(),
        "SCENARIO_OVERLAP" => "Another line already sets this, or something it is part of.".into(),
        "SCENARIO_DUPLICATE" => "Another test has this title.".into(),
        "SCENARIO_LIMIT" => "This is more than one suite may hold.".into(),
        "GOAL_MULTIPLE" => "A module has one goal. Put the others in modules of their own.".into(),
        "GOAL" => "Declare a goal.".into(),
        "ALLOW_DUPLICATE" => "Give an action one block of its own. Rules it shares can go in `allow This, Other as p { ... }`.".into(),
        "ALLOW_ALIAS" => format!("Another block calls this proposal {last}. Use the same name in both."),
        "ACTION_INCOMPLETE" => format!("Add `action {second} for ... observes ... {{ ... }}` to say what confirms it."),
        "ACTION_SHARED" => format!("A block for several actions can't confirm one. Put this in a declaration of {second} by itself."),
        "ACTION_INPUT" => format!("Every block about {second} has to give its proposal the same name and type."),
        "UNCHECKED" => {
            let value = words[1..].join(" ");
            format!("It may be missing. Check it first, as in `when {value} is known`, or give another with `{value} else ...`.")
        }
        "ELSE_ALWAYS" => "This is always there, so nothing after `else` would ever be used.".into(),
        "DURATION" => "Give a length of time, as in 30m, 4h or 2d.".into(),
        "FRESH_ITEM" => format!("Each item reads another row of {second}, so one rule can't check the age of them all. Leave `fresh` out of the fact and check it in this rule."),
        "FRESH_READ" => format!("Only an action declared here can check how old {second} is. Leave `fresh` out of the fact, or don't read it here."),
        "FRESH_POLICY" => "A policy's approval can't check how old a fact is. Ask for this approval in the action instead.".into(),
        "FRESH_PROOF" => format!("A receipt is judged after the write, too late to look {last} up again. Read it in a rule of the action or the goal, or leave `fresh` out of the fact."),
        "INCLUDE_MISSING" => format!("There is no file {second} to include."),
        "INCLUDE_NESTED" => "An included file holds declarations only. Put its imports and includes in the module.".into(),
        "INCLUDE_KIND" => format!("A {second} belongs to one module. Share constants, functions, facts, claims and evidence."),
        "MISSING_CONFIRM" => "Say what proves this succeeded with a confirm clause.".into(),
        "MISSING_AUTHORITY" => "Name the authority this action needs.".into(),
        "PROOF_PATH" => "An action that writes must confirm with evidence, as in `confirm Proof(p, e)`.".into(),
        "PROOF_ARGS" => "Pass the action's own proposal and observed record to the evidence.".into(),
        "PROOF_ISSUER" => "One record proves the action, so all its evidence needs the same issuer.".into(),
        "CENTS" => "Money is written in whole cents, as in $0.05. Use a Decimal for a finer rate.".into(),
        "CONSTANT" => format!("The value of {last} in exports.json doesn't fit its type."),
        "FRESH_FACT" => "Pass a declared fact to fresh, as in `fresh(Current(p.intent), 60m)`.".into(),
        "FACT_KEY" => "A fact returns a record with a field of its input's type, so the right row can be found.".into(),
        "APPROVAL_TERMS" => format!("A policy asks {last} to approve this action. Add an `approval {last}` block to the action to say what that covers."),
        "APPROVAL_NONE" => "This action asks for an approval and also says that it needs none. Remove one of them.".into(),
        "BUDGET_UNMETERED" => format!("Add \"amounts\": {{\"{second}\": \"<field>\"}} to the connector's manifest so {second} can be counted."),
        "BUDGET_AMOUNT" => "`amounts` maps spend or liability to a USD field of the proposal.".into(),
        "BINDING_REQUIRED" => "Declare a connector and a binding for this action.".into(),
        "APPROVAL_MATERIAL" => "The rules read these fields, so an approval has to cover them. Bind them too, or use `bind all`.".into(),
        "LOCK_MISMATCH" => "The exports don't match the lock. Review the change, then run `yodel lock`.".into(),
        "IMPORT" => format!("Start the file with `import {last}`."),
        "SHADOW" => format!("{second} already means something else here. Rename one of them."),
        "POLICY_MISSING" => format!("Declare policy {last}, or remove it from apply."),
        "NO_PARAMETERS" => "Take at least one parameter, or use `const Name = $300` for a fixed value.".into(),
        "EMPTY" => "Nothing is inside these braces. Add something or delete them.".into(),
        "ARITY" => "This call has the wrong number of arguments.".into(),
        "SUBJECT" => "A goal's subject must be an EntityRef field of its request.".into(),
        "ENTITY" => "List this type under entities in exports.json.".into(),
        "TYPE_UNKNOWN" => "Declare this type under records or enums in exports.json.".into(),
        "ISSUER" => "This issuer doesn't produce that record. See issuers in exports.json.".into(),
        "ORDER" => "These values have no order. Compare them with == or in.".into(),
        "LET_UNUSED" => "Use this name or delete it.".into(),
        "SYNTAX_COMPARE" => "Split a chained comparison with and.".into(),
        "OPTIONAL" => "Only a value that may be missing can be checked with `is known`.".into(),
        "ROLE_MISSING" => "Say what this step does with a role, such as compute, review, approval, effect or verification.".into(),
        "ROLE" => "A step's role has to match its tools and results. See Workflow graphs in LANGUAGE.md.".into(),
        "NODE_RESERVED" => format!("{second} is a way to end a run. Give this step another name."),
        "MEANS" => "This result means something its role can't do. See Workflow graphs in LANGUAGE.md.".into(),
        "REQUIRES" if words.len() == 5 => format!(
            "A path reaches {second} without setting {}. Set it on that result with `provides`, or route the result elsewhere.",
            words[2]
        ),
        "PROVIDES" => "A result can only provide fields its harness may write.".into(),
        "REVIEW_BYPASS" => "Some path gets here without a review, or without an approval the review asked for.".into(),
        "UNTRACKED" => "A graph that names its facts has to account for everything that is looked up. List each field a tool sets under `facts`, and nothing else. A refresh that leads to a write has to provide the facts it checked.".into(),
        "DERIVATION_CYCLE" => format!("{second} is worked out from itself, so nothing says when it is out of date."),
        "REFRESH_BYPASS" => "This graph has a refresh step, so every write has to follow one directly.".into(),
        "VERIFY_BYPASS" => "A request may have been sent. Send this result to a verification or reconciliation step, or end the run at `reconcile` to hand the request over.".into(),
        "SECOND_ADMISSION" => "A request may already have been sent, so only waiting, verification and reconciliation can follow.".into(),
        "UNBOUNDED_RETURN" => "Mark a return to the entry with `\"means\": \"restart\"` and bound it with replans or reviewToSearch.".into(),
        "WAIT_ORIGIN" => "Each step that waits needs a wake that returns to it, and to nothing else.".into(),
        "WORKFLOW_UNKNOWN" => format!("There is {}.", workflow::known()),
        "WORKFLOW_MULTIPLE" => "A module can use one standard workflow. Put the other goal in a module of its own.".into(),
        "WORKFLOW_CLAUSE" => format!("{} takes {} and limit.", words.get(2)?, words[3..].join(" ")),
        "WORKFLOW_MISSING" => format!("Add `{second}` and what it works on."),
        "WORKFLOW_FORM" => match last {
            "agent" => format!("Name one agent, as in `{second} with Chooser`."),
            _ => format!("An agent can't run this step. List the {last}, as in `{second} First, Second`."),
        },
        "WORKFLOW_TWICE" => format!("{second} is listed twice."),
        "WORKFLOW_AGENT" => format!("No agent called {second} is exported for a standard workflow. Add it with `Package.staff`."),
        "WORKFLOW_FIELD" => format!("This workflow keeps the fact in `{second}`, which it already uses. Give the fact another name."),
        "WORKFLOW_ACTION" => format!("The goal doesn't allow {second}. Add `allow {second}` to it."),
        "WORKFLOW_TOOL" => format!("This workflow reads with {second}. Export it under readActions and add `allow {second}` to the goal."),
        "WORKFLOW_LIMIT" => "This workflow has no such limit. Put a limit on what the goal may use in a policy's budget.".into(),
        "WORKFLOW_BUDGET" => format!("Say how long a run may take, with `{second}` in the budget of a policy or the goal."),
        "WORKFLOW_EXPORTS" => format!("In exports.json, {second} has to be an object."),
        "WORKFLOW_NAME" => format!("The workflow makes {second} itself. Remove it from exports.json, or rename it if it is something else."),
        "DECLARATION" => format!("{} can't start a declaration.", if second.is_empty() { "This" } else { second }),
        _ => return None,
    })
}
/// Bytes in the rule that the message is about.
fn locate(source: &str, text: &str, span: (usize, usize)) -> (usize, usize) {
    let body = source.get(span.0..span.1).unwrap_or("");
    let words: Vec<_> = text.split(' ').collect();
    let pattern = match words[0] {
        "FIELD" if words.len() > 1 => format!(r"\.({})\b", regex::escape(words[1])),
        "NAME_UNKNOWN" if words.len() > 1 => {
            format!(r"\b({})\b", regex::escape(words[words.len() - 1]))
        }
        "TYPE" if text.starts_with("TYPE expected USD got ") => {
            r"[^$\w.]([0-9]+(?:\.[0-9]+)?)\b".into()
        }
        _ => return span,
    };
    regex::Regex::new(&pattern)
        .ok()
        .and_then(|p| p.captures(body)?.get(1))
        .map_or(span, |m| (span.0 + m.start(), span.0 + m.end()))
}
pub fn report(r: &V, problems: &[Problem]) -> V {
    let own = s(&r["file"]);
    let module = s(&r["module"]);
    // Parsing again is cheap, and errors are rare.
    let ast = syntax::parse(module, s(&r["source"]), own, &r["includes"]).unwrap_or(V::Null);
    let spans = &ast["sourceMap"];
    let names: V = obj(&ast["decls"])
        .keys()
        .filter_map(|id| id.rsplit('.').next())
        .collect();
    let mut found = vec![];
    let mut texts = vec![];
    for p in problems.iter().take(20) {
        let mut rule = p.rule.as_str();
        while spans.get(rule).is_none()
            && let Some((parent, _)) = rule.rsplit_once('.')
        {
            rule = parent
        }
        let file: &str = if let Some(file) = &p.file {
            file
        } else if p.at.is_none() {
            spans[rule]["file"].as_str().unwrap_or(own)
        } else {
            own
        };
        let source = if file == own {
            s(&r["source"])
        } else {
            s(&r["includes"][file])
        };
        let n = |v: &V| s(v).parse::<usize>().ok();
        let span = p.at.or_else(|| {
            let span = &spans[rule];
            Some(locate(
                source,
                &p.text,
                (n(&span["start"])?, n(&span["end"])?),
            ))
        });
        let mut text = p.text.clone();
        if text == "TOKEN"
            && let Some(c) = span.and_then(|(a, _)| source.get(a..)?.chars().next())
        {
            text = format!("TOKEN {c}")
        }
        let hint = explain(&text, r, &names);
        let mut d = json!({"code":text.split(' ').next(),"message":text,"rule":p.rule,"file":file,"hint":hint});
        if p.counterexample.is_object() {
            d["counterexample"] = p.counterexample.clone();
        }
        let mut lines = String::new();
        if let Some((start, end)) = span.filter(|(a, _)| source.is_char_boundary(*a)) {
            let before = &source[..start];
            let line = before.matches('\n').count() + 1;
            let column = before.rsplit('\n').next().unwrap().chars().count() + 1;
            d["line"] = json!(line);
            d["column"] = json!(column);
            d["start"] = json!(start);
            d["end"] = json!(end);
            lines += &format!("{file}:{line}:{column}: ");
            let shown = source.lines().nth(line - 1).unwrap_or("").trim_end();
            lines += &describe(&text, &p.rule);
            lines += &format!("\n    {}", shown.trim_start());
            let pad =
                column.saturating_sub(1 + shown.chars().take_while(|c| c.is_whitespace()).count());
            lines += &format!("\n    {}^", " ".repeat(pad));
        } else {
            lines += &describe(&text, &p.rule);
        }
        if let Some(h) = d["hint"].as_str() {
            lines += &format!("\n  {h}");
        }
        let path: Vec<_> = arr(&p.counterexample["path"]).iter().map(s).collect();
        if !path.is_empty() {
            lines += &format!("\n  Path: {}", path.join(" → "));
        }
        for t in arr(&p.counterexample["try"]) {
            lines += &format!(
                "\n  Sending {} to {} passes every check.",
                s(&t["edge"]),
                s(&t["to"])
            );
        }
        found.push(d);
        texts.push(lines);
    }
    if problems.len() > texts.len() {
        texts.push(format!("and {} more", problems.len() - texts.len()));
    }
    json!({"error":texts.join("\n"),"diagnostics":found})
}
fn describe(text: &str, rule: &str) -> String {
    if rule.is_empty() {
        text.to_owned()
    } else {
        format!("{text} in {rule}")
    }
}
