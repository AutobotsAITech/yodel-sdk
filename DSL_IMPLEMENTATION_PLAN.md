# Yodel implementation plan for evidence requirements, typed parameters and native tests

**Status** — Implemented as language 2.1, then simplified in the same version before anybody used it. `requirement` became `fresh(...) or fresh(...)`, and `policy`, `authority` and several other words below are gone. The excerpts here show the original design. See the [language guide](LANGUAGE.md#versions). Nobody had deployed 2.0 yet, so the frozen 2.0 baselines in section 1 and the offline comparison under Rollout were left out.

## End state

A policy owner can declare which trusted observations permit an action, set typed limits at build time and test both decisions and recovery instructions locally. The host still supplies observations. Only the existing authorization path can permit a side effect.

The following excerpts adapt [purchase](examples/purchase/module.yodel). Keep the existing goal, budgets, claim, issuer and receipt checks. Replace the action's inline freshness check and approval threshold. For this example, extend the package with an issuer named BackupCatalog for Offer and refresh its export lock. Both catalogs must be approved sources for the same proposal.

```yodel
language 2.1
import purchase.core

param ApprovalThreshold: USD = $100 within [$0 .. $300]
param QuoteLifetime: Duration = 15m within [1m .. 30m]

fact Current for intent: Purchase returns Offer from Catalog
fact Backup for intent: Purchase returns Offer from BackupCatalog

requirement CurrentQuote for p: Offer {
    either {
        need Current(p.intent) fresh QuoteLifetime
    } or {
        need Backup(p.intent) fresh 5m
    }
}

action PlaceOrder for p: Offer observes e: Order {
    authority Buy
    satisfy CurrentQuote(p)
    approval buyerReview: Buyer when p.total > ApprovalThreshold {
        bind all expires 30m uses 1
    }
    acquire Once(p.intent)
    confirm Placed(p, e)
}
```

For a single source, write `requirement CurrentQuote for p: Offer { need Current(p.intent) fresh QuoteLifetime }`. Keep `require fresh(...)` available. Preserve `requires Capability` for manifest requirements and `evidence` for post-action receipt verification. The new forms serve distinct phases.

## 1. Establish compatibility before extending the parser

1. Capture baseline 2.0 sources, includes, locked packages, compiled bundles, semantic digests, rule IDs, decisions, proofs, approval fingerprints and test results. Cover purchase, a fact with declaration-level freshness, a plan and a workflow. Include legal 2.0 identifiers such as `need` and `param`.
2. In [src/syntax.rs](src/syntax.rs), carry the source version through header, declaration, include and error-recovery parsing. Keep missing headers at 2.0 for root modules. Headerless includes inherit the root version. Permit explicit 2.0 includes under 2.1 using the 2.0 grammar. Reject newer includes under older roots. Use contextual keywords. Preserve all old identifier and token behavior.
3. In [src/compiler.rs](src/compiler.rs), derive the emitted version from the root. Emit the existing 2.0 program unchanged for 2.0. For explicit 2.1 emit language, ir and minimum all equal to 2.1. Add a separate `schemas/ir-2.1.json` based on [the current schema](schemas/ir-2.0.json). Keep the 2.0 schema frozen.
4. Replace the single-version check in [engine::supported](src/engine.rs) with exact supported triples and per-version feature and clause allowlists. Reject mixed versions, unknown nodes, missing feature flags and malformed trees before any evaluation, including plan and replay entry points. Old engines will reject 2.1. Ship dual readers before enabling writers. Keep 2.1 behind development builds until its schema is final.
5. Explicit migration changes the program digest even for equivalent logic. Recompile, inspect the diff and renew digest-bound approvals. Keep existing contract binding rules described below. Test files alone never require a language upgrade.

**Gate** — Recompiling every baseline gives byte-identical canonical bundles. A 2.0 evaluator rejects a 2.1 bundle, and a new evaluator rejects a 2.0 bundle containing a 2.1 clause even if its feature list is empty.

## 2. Typed policy parameters

### Grammar and configuration

```ebnf
ParamDecl  = "param" Name ":" Scalar "=" Literal [ "within" "[" Literal ".." Literal "]" ] ;
Scalar     = "Bool" | "Text" | "Int64" | "Decimal" | "USD" | "Duration" ;
```

Use existing literal rules. Parse two consecutive dots locally inside bounds. Ranges are closed and limited to numeric types and Duration. Both bounds and the default must have the declared type. Require low ≤ default ≤ high. Reject nullable values, functions, fact reads, coercions and parameter references in defaults or bounds. Allow same-type signed values only where existing literal and use-site checks permit them.

Use one optional project-level table in `yodel.toml`. Values follow the SDK wire format, so amounts and counts are strings, durations are milliseconds and Booleans are native TOML Booleans.

```toml
[parameters]
ApprovalThreshold = "125"
QuoteLifetime = "600000"
```

The default applies only when the key is absent. No per-request, environment, model or snapshot overrides. Start with module-local declarations. Reject `param` in includes in this release to avoid conflicting ownership. An included helper can take a value as an ordinary argument.

### Implementation

1. Extend [gather](python/yodel/__init__.py) and [policy.sources](python/yodel/policy.py) to pass an optional `parameters` object to core compilation and verification. Omit it entirely for legacy inputs. Route CLI check, diff, test, SDK loading and sealed builds through equivalent inputs. Reject a nonempty map for 2.0. Reject unknown keys, duplicate names, collisions and invalid values. Include the canonical map in build cache keys and sealed input manifests. A sealed loader must reproduce the same effective configuration or refuse activation.
2. Parse declarations with spans for type, default and bounds. Resolve overrides once in Rust before constant expansion, type checking, budget validation, freshness inference and approval analysis. Validate both defaults and overrides through the primitive validators using exact arithmetic. Enforce existing money precision, count limits and duration overflow rules at use sites. Example diagnostics include `PARAM_TYPE`, `PARAM_RANGE` and `PARAM_UNKNOWN` with the key and location.
3. Lower to typed literals through the constant path. Support expression positions, spend limits, fact freshness and need ages. Audit literal-only parsers such as seconds, retry counts and approval expiry separately. Leave those positions unchanged in the first release and produce a clear error there. Never substitute source text.
4. Keep a sorted semantic map of declared names, types, bounds and effective values under the 2.1 `parameters` feature. Record default and override origin in review metadata. Changing any effective value or bound changes the digest, including an unused parameter. Warn on unused declarations. An explicit override equal to the default changes only provenance. A default change under a fixed override is reviewable without changing the effective digest.
5. Extend SDK and CLI diff to show old and new effective values, constraints, provenance and affected rules. Ordinary approvals follow the program digest. For `bind contract`, ensure resolved values influencing the action are embedded in its hashed action body. Edits confined to a goal budget still force a fresh policy evaluation. Never let an unchanged approval bypass current limits.

**Gate** — Verify $100, $100.01 and $125 under default and overridden configurations. Reject out-of-range values, an invalid default hidden by a valid override, sub-cent USD, wrong units, zero freshness and unknown keys. Exercise offline reload, stale cache, deterministic map ordering and changes affecting both approval modes.

## 3. Native decision scenarios

Implement these before evidence groups so they can specify the new runtime behavior. Use one optional project-root `scenarios.test`. Keep the identifier-based checkpoint grammar in [test_contract](src/syntax.rs), generated JSON test stubs and registered fault scripts untouched.

```ebnf
Suite      = Scenario { Scenario } ;
Scenario   = "test" String "for" Name "{" "given" "fixture" "(" String ")"
             [ "with" "{" Patch { "," Patch } "}" ] { "approve" Name }
             "expect" Verdict { "expect" Assertion } "}" ;
Patch      = Name { "." Name | "[" UnsignedInteger "]" } "=" TestLiteral ;
Assertion  = "rule" QualifiedName "failed" | "approval" Name
           | "fact" Name "is" Status | "refresh" Name
           | "requirement" Name "is" GroupStatus ;
```

`TestLiteral` accepts typed scalar literals and the existing date and instant constructors. Resolve verdicts and statuses against the engine's enumerations. Group statuses are `SATISFIED`, `UNSATISFIED` and `BLOCKED`. Enable the last assertion only when the requirement feature lands.

```yodel
test "At the threshold" for BuyItem {
    given fixture("base") with { candidates[0].total = $100 }
    expect ALLOW
}

test "Above the threshold" for BuyItem {
    given fixture("base") with { candidates[0].total = $100.01 }
    expect NEEDS_APPROVAL
    expect approval Buyer
}

test "Both quotes expire at the exact boundary" for BuyItem {
    given fixture("base") with {
        facts.Current.observed = instant "2027-01-04T17:45:00.000Z",
        facts.Backup.observed = instant "2027-01-04T17:55:00.000Z"
    }
    expect NEEDS_EVIDENCE
    expect requirement CurrentQuote is UNSATISFIED
    expect fact Current is STALE
    expect refresh Backup
}
```

These examples assume default parameters and the purchase base clock of 18:00 UTC. Run the override suite with its own expected thresholds.

### Parser, runner and CLI

1. Add a separate Rust suite parser and core operation. Return a bounded, versioned data structure with source spans, path segments and typed values. Never execute expressions, imports or scripts from a scenario. Reject duplicate titles, overlapping patches, invalid indexes, unknown assertions and trailing input.
2. In [cases.py](python/yodel/cases.py), share preparation and evaluation with JSON cases. Resolve `"base"` to `cases.json.base`. For independent suites resolve other simple identifiers to project-relative `fixtures/<id>.json` containing one base snapshot input. Use the existing safe reader, disallow path traversal, symlinks and callbacks, and honor existing asset locks. Keep test inputs isolated from deployed policy semantics.
3. Check the goal, roles, rule names, schema paths and literal types before evaluating. Copy the fixture per case. Apply candidate patches before deriving implicit facts, then patch derived facts and usage. Explicit fact rows stay independent of candidate edits. Disallow new fields, negative indexes and silent type conversions. Use ordinary snapshot validation. Freeze the fixture clock.
4. Evaluate once, simulate any requested approval through the existing approval helper against that decision, then reevaluate. Assert the final verdict, exact reason IDs, triggered outstanding roles, fact statuses, recovery instructions and group results. Expose structured pending roles from the core if needed. Never infer them from message text. Reject ambiguous fact assertions when multiple subjects match. Report file, line, test title, expected and actual values, rule IDs and safe diagnostics.
5. In [python/cli.py](python/cli.py), run both project suites when both exist, plus saved counterexamples. Support native-only projects with named fixtures. Preserve legacy output for JSON-only projects and existing registry flags including `--case`, `--list` and `--counterexample`. Add `--scenario` for exact title selection and fail on zero matches. Aggregate failures and return nonzero on any parse, setup or assertion error. Keep the original nonempty JSON case requirement.

**Gate** — Mirror every [purchase case](examples/purchase/cases.json) in the native format and compare verdicts and reasons on the same policy. Confirm an intentionally wrong assertion fails CI. Run existing checkpoint and fault tests unchanged. Editing a scenario must leave policy digests and fingerprints unchanged.

## 4. Evidence requirements

### Grammar and lowering

```ebnf
Requirement = "requirement" Name "for" Name ":" RecordType Block ;
Block       = "{" Item { Item } "}" ;
Item        = Need | Either | Satisfy ;
Need        = "need" FactName "(" KeyPath ")" "fresh" Age ;
Either      = "either" Block "or" Block { "or" Block } ;
Satisfy     = "satisfy" RequirementName "(" BinderName ")" ;
KeyPath     = BinderName "." Name { "." Name } ;
Age         = DurationLiteral | ParameterName ;
```

Permit `satisfy` inside an action or another group. Multiple items in a block are conjunctive. Start with required, single-key paths from the proposal and positive ages. Reject optional keys, mismatched binder or key types, unknown facts, cycles, empty alternatives, duplicate direct references and receipt-time use. Support shared action expansion with per-action IDs. Defer conditional branches, collection binders, waivers and cross-module groups.

1. Add an action clause distinct from manifest `requires`. Resolve names and build a dependency graph before expansion. Report cycles with the entire reference path. Bound expansion before allocation, initially to depth 16 and 256 expanded leaves per action. Charge every evaluated node to the normal evaluation budget.
2. Emit a versioned `requirements` action field under the 2.1 `requirements` feature. Inline a typed tree of named groups, `all`, `any` and fact leaves with qualified fact ID, bound key path, resolved age and issuer dependency. Keep source spans and reference sites for explanations. Generate deterministic IDs such as `purchase.PlaceOrder.CurrentQuote` and indexed descendant paths. Reject collisions with existing rules.
3. Audit compiler freshness generation, field freshness checks, dependency tracking and linting. Effective age is the smaller of the fact's declared limit and the leaf limit. Apply it locally. A fact used only in an alternative must never generate an unconditional action requirement. Preserve mandatory checks for independent reads elsewhere. Only credit a field freshness guarantee when every successful branch supplies it. Include changes to referenced facts and group bodies in contract-bound action identity.

### Evaluation and recovery

Run groups beside action `require` on the selected candidate before dispatch. Never rerank, switch candidates, fetch evidence or open a prompt inside the evaluator. Skip groups on receipt confirmation, as action freshness is checked before execution. Verify that search and read-only paths cannot skip a declared guard. Reject unsupported action paths at compile time until they can enforce it. Recheck on each authorization, including after an approval and during plan execution.

Reuse [engine.rs](src/engine.rs) observation selection, cutoff, version ties, issuer, expiry, exact proposal equality and row checks. Classify from both the finding and the recorded fact status. The existing `Unknown` finding alone cannot distinguish an issuer failure from absence.

| Leaf result | Group input | Recovery |
|---|---|---|
| Matching trusted row with age strictly below the effective limit | Satisfied | None |
| Missing, future, expired or stale | Unsatisfied | Refresh |
| Current observation with no matching row | Unsatisfied | Replan |
| Wrong issuer or untrusted observation | Blocked | Investigate |
| Conflicting observation or ambiguous row | Blocked | Investigate |
| Evaluation error, unresolved required key or exhausted budget | Blocked | Report the error |

**Proposed safety choice for review** — Evaluate every branch against the same snapshot. A blocked leaf vetoes the entire group, even if a sibling passes. This is deliberately stricter for issuer and trust failures than existing standalone `fresh`. It can reduce availability if one optional provider is faulty. A missing, stale or nonmatching alternative alone cannot veto a valid sibling. These checks compare each source against its own declared criteria. Cross-issuer reconciliation is outside this release.

- With no veto, `all` requires every child and `any` needs at least one. Retain all findings in a bounded diagnostic tree. Use the first successful branch in source order as the deterministic witness. Never leak failures from unused alternatives into global decision reasons.
- Collect branch-local observations and age limits separately. Reuse raw lookup data by fact and key, keeping different limits independent. Merge successful witnesses and mandatory failures into the existing facts view. For unsatisfied alternatives, expose the unresolved options in the tree. Keep optional refreshes out of the flat mandatory refresh list. A repeated fact with a stricter unused limit must not make a successful witness appear stale.
- Feed each root finding to the existing decision ordering. Errors and trust vetoes yield BLOCKED, unsatisfied groups yield NEEDS_EVIDENCE unless a stronger reason wins, and successful groups grant nothing independently. Preserve unrelated denials, budget checks and approval requirements. Include the group ID, result, witness path and observation references in proof material alongside existing evidence and clocks. Never persist raw rows in user-facing messages.
- Add optional top-level `requirements` to the evaluation result only for evaluated groups. Record group ID, status, operator, children, chosen branch and leaf fact, subject, status and recovery action. Keep source order. Extend [facts.py](python/yodel/facts.py), explain, replay and native assertions together. Define `expect refresh X` as membership in a still-needed recovery path, including an unresolved option. Suppress every suggestion under a satisfied alternative. An investigation takes priority over refresh advice.

| Mandatory checks | First alternative | Second alternative | Expected group effect |
|---|---|---|---|
| Pass | Current | Missing | Satisfied, no refresh |
| Pass | Stale | Current | Satisfied via second branch |
| Pass | Missing | Stale | Needs evidence, show either option |
| Pass | No matching row | Missing | Offer replan or refresh |
| Pass | Current | Conflicted or untrusted | Block and investigate |
| Stale | Current | Current | Refresh only the mandatory fact |
| Pass | Current | Current | First witness, stable proof on replay |

**Gate** — Run the matrix in both branch orders and with shuffled observations. Test exact age and expiry boundaries, late recording beyond cutoff, same-key different ages, changed candidate price, approval followed by expiry, delayed receipt, nested groups and adversarial expansion limits. Confirm no refusal can dispatch, consume approval uses or commit claims. Compare single-leaf behavior with inline freshness and explicitly assert the stricter trust cases.

## 5. Delivery sequence and release criteria

| Change | Depends on | Deliverable and merge condition |
|---|---|---|
| 1. Compatibility harness | None | Freeze 2.0 fixtures, exercise version rejection and establish dual-reader support |
| 2. Native scenarios | Baseline | Parse and run decision cases on 2.0, preserving registry and checkpoint behavior |
| 3. Parameter compilation | Dual readers | Type checking, canonical configuration, schema, SDK, review diff and binding tests pass |
| 4. Requirement compiler | Parameter resolution | Typed expansion, stable IDs, diagnostics and negative schema tests. Keep execution disabled until the evaluator supports every node |
| 5. Evaluation and diagnostics | 2–4 | Recovery matrix, native group assertions, plan and gateway checks, approval and replay tests pass |
| 6. Opt-in release | All above | Ship complete schema, documentation, examples, formatter and packaged SDK together |

Add focused suites under `tests/` for parameters, scenarios and requirements. Extend [language](tests/test_language.py), [facts](tests/test_facts.py), [project](tests/test_project.py) and [compatibility](tests/compatibility.py) coverage. Exercise the repository's normal build, lint, test, replay and distribution targets in CI. Verify schema selection in built wheels and source distributions. Measure maximum-size group evaluation against existing step and latency budgets before finalizing limits.

Update [LANGUAGE.md](LANGUAGE.md), [SDK.md](SDK.md) and CLI help. Include one standalone 2.1 purchase example with explicit trusted facts, one failing example per diagnostic category and a migration diff. Keep the current purchase starter as a 2.0 compatibility fixture. Make format and parse round trips part of CI. Check that Python builders either support each new form or explicitly reject unsupported edits without dropping clauses.

**Rollout** — Upgrade every evaluator and replay reader first. Run the new policy offline against recorded snapshots and compare decisions, approval prompts, fact advice and binding changes. Review every newly allowed case, particularly fallback-source success. Deploy one opted-in package before widening use. Archive the source, parameters, exports, locks, compiler version and bundle together.

**Rollback** — Restore the last reviewed package and its exact build inputs. Keep a compatible evaluator for outstanding 2.1 runs and replay. Reauthorize pending operations under the selected policy and reconcile dispatched operations before retrying. Never strip an unknown clause, downgrade a bundle by rewriting its header or silently substitute parameter defaults.
