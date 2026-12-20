use crate::*;
use std::collections::VecDeque;

#[derive(Clone, Default, PartialEq, Eq, PartialOrd, Ord)]
struct State {
    node: String,
    reviewed: bool,
    approved: bool,
    admitted: bool,
    prompts: u32,
    reads: u32,
    steps: u32,
    replans: u32,
}
fn cap(decls: &V, key: &str) -> u32 {
    obj(decls)
        .values()
        .filter_map(|d| s(&d["budget"][key][2]).parse().ok())
        .min()
        .unwrap_or(64)
}
pub fn validate(g: &mut V, ex: &V, decls: &V) -> Result<(), String> {
    ensure(obj(g).len() == 3, "GRAPH_FIELDS")?;
    for node in g["nodes"].as_object_mut().ok_or("NODES")?.values_mut() {
        ensure(obj(node).len() == 6, "NODE_FIELDS")?;
        let tools = node["tools"].as_array_mut().ok_or("TOOLS")?;
        tools.sort_by_cached_key(|x| x.to_string());
        ensure(!tools.windows(2).any(|w| w[0] == w[1]), "DUPLICATE")?;
    }
    let nodes = obj(&g["nodes"]);
    ensure(
        !nodes.is_empty() && nodes.len() <= 128 && nodes.contains_key(s(&g["entry"])),
        "GRAPH_ENTRY",
    )?;
    let allowed: BTreeSet<_> = obj(decls)
        .values()
        .flat_map(|v| arr(&v["allow"]))
        .map(|a| s(&a["action"]).rsplit('.').next().unwrap())
        .collect();
    for (name, n) in nodes {
        let h = &ex["harnesses"][s(&n["harness"])];
        let output = &ex["records"][s(&n["output"])];
        let state = &ex["records"][s(&n["input"])];
        ensure(
            h.is_object()
                && h["agent"] == n["agent"]
                && n["tools"] == h["tools"]
                && n["output"] == h["result"]
                && n["input"] == h["input"]
                && state.is_object()
                && arr(&n["tools"]).iter().all(|x| allowed.contains(s(x))),
            &format!("HANDOFF {name}"),
        )?;
        let tags = arr(&ex["enums"][s(&output["tag"])]);
        let edges = obj(&n["edges"]);
        ensure(
            !tags.is_empty()
                && tags.len() == edges.len()
                && tags.iter().all(|t| edges.contains_key(s(t))),
            &format!("RESULT_TAG {name}"),
        )?;
        let state = if let Some(schema) = h.get("state") {
            ensure(
                h["clear"] == "controller" && !arr(&h["checks"]).is_empty(),
                "PATCH_RIGHTS",
            )?;
            &ex["records"][s(schema)]
        } else {
            state
        };
        let patch = obj(&ex["records"][s(&output["patch"])]);
        ensure(
            patch.len() == arr(&h["writes"]).len()
                && patch.iter().all(|(k, t)| {
                    arr(&h["writes"]).iter().any(|w| w == k)
                        && state.get(k).is_some_and(|v| {
                            t == &format!("Optional<{}>", s(v))
                                || t == v && s(t).starts_with("Optional<")
                        })
                }),
            "PATCH_RIGHTS",
        )?;
        for dest in edges.values() {
            ensure(
                nodes.contains_key(s(dest))
                    || matches!(s(dest), "wait" | "stop" | "report" | "reconcile"),
                "EDGE",
            )?
        }
    }
    if nodes.contains_key("wait") {
        return bounded(g, decls);
    }
    let mut queue = VecDeque::from([State {
        node: s(&g["entry"]).into(),
        ..Default::default()
    }]);
    let mut seen = BTreeSet::new();
    let mut min = u32::MAX;
    let mut feasible = false;
    let loops = s(&g["bounds"]["reviewToSearch"])
        .parse::<u32>()
        .unwrap_or(0);
    ensure(
        loops <= 32 && g["bounds"]["deadlineSource"] == "objective",
        "GRAPH_BOUND",
    )?;
    while let Some(st) = queue.pop_front() {
        if !seen.insert(st.clone()) {
            continue;
        }
        ensure(seen.len() < 8192 && st.steps <= 128, "GRAPH_EXPANSION")?;
        let n = &nodes[&st.node];
        let h = &ex["harnesses"][s(&n["harness"])];
        let writes = arr(&n["tools"]).iter().any(|a| {
            obj(decls).iter().any(|(id, v)| {
                id.ends_with(&format!(".{}", s(a)))
                    && arr(&v["effect"]).iter().any(|x| x == "write")
            })
        });
        if writes {
            ensure(
                st.reviewed && st.approved && !st.admitted,
                &format!("REVIEW_BYPASS {}", st.node),
            )?
        }
        for (tag, to) in obj(&n["edges"]) {
            let dest = s(to);
            let mut next = st.clone();
            next.steps += 1;
            next.prompts = next
                .prompts
                .checked_add(
                    s(&h["prompts"])
                        .parse::<u32>()
                        .unwrap_or(u32::from(matches!(
                            st.node.as_str(),
                            "approval" | "clarify"
                        ))),
                )
                .ok_or("PROMPT_LIMIT")?;
            next.reads += u32::from(
                arr(&n["tools"])
                    .iter()
                    .any(|x| ex["readActions"][s(x)].is_object()),
            );
            if st.node == "review" && tag == "verified" {
                next.reviewed = true
            }
            if st.node == "approval" && tag == "approved" {
                ensure(st.reviewed, "REVIEW_BYPASS")?;
                next.approved = true
            }
            if writes && matches!(tag.as_str(), "sent" | "uncertain" | "ack") {
                ensure(dest == "verify" || dest == "reconcile", "VERIFY_BYPASS")?;
                next.admitted = true;
            }
            if dest == "report" {
                ensure(
                    (st.node == "verify"
                        && st.admitted
                        && matches!(
                            tag.as_str(),
                            "confirmed" | "no_effect" | "not_delivered" | "violation"
                        ))
                        || (writes && tag == "no_effect"),
                    "VERIFY_BYPASS",
                )?;
            }
            if dest == "report" && tag == "confirmed" {
                ensure(st.node == "verify" && st.admitted, "VERIFY_BYPASS")?;
                min = min.min(next.prompts);
                feasible |= next.prompts <= cap(decls, "interruptions")
                    && next.steps <= cap(decls, "steps")
                    && next.reads <= cap(decls, "reads")
                    && cap(decls, "writes") >= 1;
            }
            if !nodes.contains_key(dest) {
                continue;
            }
            if dest == s(&g["entry"]) {
                ensure(
                    !st.admitted && st.node == "review" && tag == "revise" && loops > 0,
                    "UNBOUNDED_RETURN",
                )?;
                if st.replans >= loops {
                    continue;
                }
                next.replans += 1;
                next.reviewed = false;
                next.approved = false
            }
            next.node = dest.into();
            queue.push_back(next);
        }
    }
    ensure(
        nodes.keys().all(|k| seen.iter().any(|st| st.node == *k)),
        "UNREACHABLE",
    )?;
    ensure(
        feasible,
        &format!(
            "INFEASIBLE minimum prompts {min} cap {}",
            cap(decls, "interruptions")
        ),
    )?;
    Ok(())
}

/// Check a proposed edge sequence against a graph with an explicit wait node.
/// A wake only resumes the origin, with a strictly newer cursor for a probe.
/// `changed` restarts at the entry before admission; any other edge out of the
/// wait must leave the graph (for example `blocked`/`expired`/`invalid` to stop).
pub fn path(request: &V) -> Res {
    let g = &request["graph"];
    let mut node = s(&g["entry"]);
    let mut origin = "";
    let mut generation = 0u64;
    let mut cursor = 0u64;
    let mut reviewed = false;
    let mut due = false;
    let mut admitted = false;
    let mut prompts = 0;
    let bound = |key: &str| {
        let b = &g["bounds"][key];
        b.as_u64().or_else(|| s(b).parse().ok()).unwrap_or(0)
    };
    let mut replans = 0;
    let mut clarifications = 0;
    let steps = arr(&request["path"]);
    ensure(
        !steps.is_empty() && steps.len() <= bound("steps") as usize,
        "STEPS",
    )?;
    for step in steps {
        let tag = s(&step["tag"]);
        let target = s(&g["nodes"][node]["edges"][tag]);
        ensure(!target.is_empty(), "EDGE")?;
        if node == "wait" {
            ensure(
                step["generation"].as_u64() == Some(generation),
                "STALE_WAKE",
            )?;
            let allowed = match tag {
                "decision" | "answer" | "index" | "probe" => {
                    target == origin
                        && matches!(
                            (origin, tag),
                            ("approve", "decision")
                                | ("clarify", "answer")
                                | ("verify", "index")
                                | ("reconcile", "probe")
                        )
                }
                "changed" => !admitted && target == s(&g["entry"]),
                _ => g["nodes"].get(target).is_none(),
            };
            ensure(allowed, "WAIT_ORIGIN")?;
            if matches!(tag, "index" | "probe") {
                let next = step["cursor"].as_u64().unwrap_or_default();
                ensure(next > cursor, "STALE_CURSOR")?;
                cursor = next;
            }
        }
        if target == "wait" {
            if node == "clarify" {
                clarifications += 1;
                ensure(clarifications <= bound("clarifications"), "PROMPT_LIMIT")?;
            }
            origin = node;
            generation += 1
        }
        if target == s(&g["entry"]) {
            ensure(!admitted, "SECOND_ADMISSION")?;
            replans += 1;
            ensure(replans <= bound("replans"), "REPLAN_LIMIT")?;
            reviewed = false;
            due = false
        }
        if node == "review" && matches!(tag, "high" | "ready") {
            reviewed = true;
            due = tag == "high"
        }
        if node == "approve" && tag == "approved" {
            ensure(reviewed && due, "REVIEW_BYPASS")?;
            due = false;
            prompts += 1;
        }
        if matches!(target, "draft" | "file") {
            ensure(
                reviewed && !due && !admitted && node == "refresh",
                "REVIEW_BYPASS",
            )?;
            admitted = true
        }
        node = target;
    }
    ensure(prompts <= bound("approvals"), "PROMPT_LIMIT")?;
    Ok(json!({"node":node,"admitted":admitted,"reviewed":reviewed,"generation":generation}))
}

/// Explicit wait graphs. Finite abstract states include the wait origin,
/// review obligation and exposure, so a wake cannot bypass a guard.
fn bounded(g: &V, decls: &V) -> Result<(), String> {
    let nodes = obj(&g["nodes"]);
    let entry = s(&g["entry"]);
    for k in [
        "steps",
        "elapsedSeconds",
        "verificationReads",
        "approvals",
        "replans",
        "clarifications",
    ] {
        let n = s(&g["bounds"][k])
            .parse::<u32>()
            .map_err(|_| "GRAPH_BOUND")?;
        ensure(
            n > 0
                && n <= match k {
                    "steps" => 128,
                    "elapsedSeconds" => cap(decls, "elapsedSeconds"),
                    _ => 64,
                },
            "GRAPH_BOUND",
        )?;
    }
    let mut queue = VecDeque::from([(entry, "", false, false, false, false, 0u32)]);
    let mut seen = BTreeSet::new();
    let mut feasible = false;
    while let Some((node, origin, reviewed, due, admitted, existing, steps)) = queue.pop_front() {
        if !seen.insert((node, origin, reviewed, due, admitted, existing)) {
            continue;
        }
        let n = &nodes[node];
        let writes = arr(&n["tools"]).iter().any(|t| {
            obj(decls).iter().any(|(id, d)| {
                id.ends_with(&format!(".{}", s(t)))
                    && arr(&d["effect"]).iter().any(|x| x == "write")
            })
        });
        ensure(
            !writes || (reviewed && !due && !admitted && !existing),
            "REVIEW_BYPASS",
        )?;
        for (tag, target) in obj(&n["edges"]) {
            let to = s(target);
            if to == "stop" {
                continue;
            }
            if node == "wait" && tag != "changed" {
                let expected = match tag.as_str() {
                    "answer" => "clarify",
                    "decision" => "approve",
                    "probe" => "reconcile",
                    "index" => "verify",
                    _ => return Err("WAIT_ORIGIN".into()),
                };
                ensure(to == expected, "WAIT_ORIGIN")?;
                if to != origin {
                    continue;
                }
            }
            if to == entry {
                ensure(
                    matches!(tag.as_str(), "changed" | "resolved"),
                    "UNBOUNDED_RETURN",
                )?;
                if admitted && node == "wait" {
                    continue;
                }
                ensure(!admitted, "SECOND_ADMISSION")?;
                continue;
            }
            let mut review = reviewed;
            let mut need = due;
            if node == "review" {
                ensure(
                    matches!(
                        (tag.as_str(), to),
                        ("high", "approve") | ("ready", "refresh")
                    ),
                    "REVIEW_BYPASS",
                )?;
                review = true;
                need = tag == "high";
            }
            if node == "approve" && tag == "approved" {
                ensure(review && need, "REVIEW_BYPASS")?;
                need = false;
            }
            if writes {
                ensure(matches!(to, "verify" | "reconcile"), "VERIFY_BYPASS")?;
            }
            if to == "report" {
                ensure(
                    node == "verify" && tag == "proven" && (admitted || existing),
                    "VERIFY_BYPASS",
                )?;
                feasible |=
                    admitted && steps < s(&g["bounds"]["steps"]).parse().unwrap_or_default();
                continue;
            }
            ensure(nodes.contains_key(to), "EDGE")?;
            ensure(
                !admitted || matches!(to, "wait" | "verify" | "reconcile"),
                "SECOND_ADMISSION",
            )?;
            queue.push_back((
                to,
                if to == "wait" { node } else { "" },
                review,
                need,
                admitted || writes,
                existing || tag == "existing",
                steps + 1,
            ))
        }
    }
    ensure(
        nodes.keys().all(|k| seen.iter().any(|st| st.0 == k)),
        "UNREACHABLE",
    )?;
    ensure(feasible, "INFEASIBLE")
}
