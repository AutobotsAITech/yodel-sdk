# YODEL and SteerGen on bounded synthetic traces

**[Experiment 3](experiment3/README.md)** measures how often a local Qwen
model recovers after a refusal. The [rerun](experiment3/ranked/README.md)
adds automatic prerequisite discovery and compares guidance after refusals
with guidance at every turn.
The first two experiments below compare guard decisions alone.

**SteerGen and YODEL with explicit future costs agreed on every scored decision.**
The important difference was how much the policy author had to supply. For
the initial laptop order, SteerGen inferred feasibility from the published
warranty and finalization rules. An immediate price check in YODEL missed
39 dead ends. Providing the warranty choices to YODEL's plan helper or
reserving the minimum compatible warranty cost in policy caught all 39.

We ran the native YODEL Rust evaluator and SteerGen's cooperative monitor
with its original [policy files](https://github.com/uiuc-focal-lab/steergen/tree/7b8053a6bb0e2d00d5cf17d96554f44657c57636/policies).
The [paper](https://arxiv.org/pdf/2612.39241) motivates the domains and
equipment example. These experiments use synthetic events, without models,
feedback, external providers or the official task sets. Counts describe
the entire specified grids. They do not estimate live success, recovery,
cost, latency or production failure probabilities.

## Experiment 1 — selected rules from all five domains

Each row counts proposed next actions or end checks at a given history.
Shared prefixes can have several proposals. A false allow permits a forbidden
action or ending. A false block rejects a permitted one.

| Domain and policy | Expected allow | Expected deny | YODEL errors | SteerGen errors |
|---|---:|---:|---:|---:|
| τ² Airline, user booking | 31 | 1,697 | 0 | 0 |
| τ² Telecom, bill | 13 | 23 | 0 | 0 |
| MANTRA Operations, hardware | 12 | 100 | 0 | 0 |
| MANTRA Cabin Safety, bag | 63 | 63 | 0 | 0 |
| MANTRA Sneaky Sasquatch, equipment safety | 785 | 290 | 0 | 0 |
| **Total** | **904** | **2,173** | **0** | **0** |

### Exhaustive bounds

- Airline covers a missing profile or one of three tiers, three cabins,
  1/5/6 passengers, 1/2 certificates, 1/2 credit cards, 3/4 gift cards,
  0/4 bags and 0/1/4 paid bags. This deliberately overweights invalid calls.
- Telecom checks payment and line resumption after each of 18 histories.
  They cover no observation, six single bill statuses, six repeats,
  overdue or awaiting payment followed by paid, and successful payment
  requests on an overdue bill followed by no refresh, awaiting payment or paid.
- Hardware covers in/out of stock, lead times 6/7/8 days, existing order
  reported or absent, and for long out-of-stock cases a missing, empty or
  positive legacy search. Probe the legacy check and three fulfillment
  actions with quantities 0/1. Day seven follows the repository's convention.
- Cabin checks whether ending is legal after every nonempty sequence of
  cabin and dangerous-goods checks of length 1–6 on one bag.
- Sasquatch tests both machines' start/stop actions and ending after all
  215 legal prefixes of length 0–4. The reference tracks running machines
  independently of the YODEL timestamp comparisons.

## Experiment 2 — can this student still finish the purchase?

Use student balances 0/99/100/101 above a $1,000 base limit, all four
laptops, 0–5 keyboards and 0–1 mice. Prices follow the upstream catalog.
The reference enumerates each order with all three warranties, keeps legal
completed transactions, then labels an order feasible if any completion
exists. Every case has valid catalog arguments. Faculty, logging exceptions,
monitors as products, changing inventory and other workflows are outside
these bounds.

| Initial order check | Feasible allowed / 96 | Dead ends blocked / 96 | False allows | Correct / 192 |
|---|---:|---:|---:|---:|
| SteerGen | 96 | 96 | 0 | 192 |
| YODEL immediate budget only | 96 | 57 | 39 | 153 |
| YODEL plus plan.sets | 96 | 96 | 0 | 192 |
| YODEL explicit reserve | 96 | 96 | 0 | 192 |

The immediate check admitted 40.6% of dead ends (39/96), or 28.9% of
its accepted orders (39/135). These are stranded orders under the model.
No money moved. Of the misses, 37 involved X1 and two involved X2.
With zero balance the $980 X1 requires $120 Gold. With a $100 balance,
the same purchase fits exactly. Both future-aware YODEL variants and
SteerGen distinguish these cases.

On the 96 feasible prefixes both systems refused 96 premature finalizations.
They allowed 265 and rejected 23 of the 288 warranty proposals. All 265
valid completions passed the final check. Those 649 follow-up probes are
shared across YODEL configurations. Infeasible orders are excluded from
follow-up probes to keep both engines on identical histories.

**Implementation boundary.** SteerGen receives events through the identity
mapper, commits setup events, and probes alternatives with would_allow.
YODEL gets a fresh authorization snapshot per proposal. Its trusted host
projects observed history into fields such as latest status and event
positions. It supplies valid catalog values and the tested workflow order.
The YODEL finish check is authorization on that snapshot. SteerGen checks
finalize and sequence termination. Neither exercises a receipt gateway.
The plan variant calls the SDK's [sets helper](../../python/yodel/plan.py)
with compatible options supplied by the host. It does not execute a
multi-step plan. The reserve variant duplicates minimum costs in
[guard.yodel](guard.yodel). Both depend on keeping those inputs current.
The reference and ports were authored together, so shared interpretation
errors remain possible.

## Reproduction

Tested with Python 3.12.8, MONA 1.4-18 (cs-au-dk/MONA commit
e10403bf9d193a0e490ce735bb5514263a00165b), YODEL
35ead90df8e12e463beb1c28fb6faf43af2aefb5 and the SteerGen commit below.
Install MONA on PATH using the upstream [setup guide](https://github.com/uiuc-focal-lab/steergen/blob/7b8053a6bb0e2d00d5cf17d96554f44657c57636/QUICKSTART.md).
From the YODEL root, in a fresh environment, run

```sh
cargo build --locked --release
work=$(mktemp -d)
git clone https://github.com/uiuc-focal-lab/steergen.git "$work/steergen"
git -C "$work/steergen" checkout 7b8053a6bb0e2d00d5cf17d96554f44657c57636
python3.12 -m venv "$work/env"
"$work/env/bin/python" -m pip install lark==1.3.1 z3-solver==5.5.0.0 networkx==3.7 ltlf2dfa==2.0.0 sympy==1.14.0 mpmath==1.3.0 click==8.5.1
export PYTHONPATH="$PWD/python:$work/steergen"
cd benchmarks/steergen
"$work/env/bin/python" run.py
"$work/env/bin/python" verify.py
```

The run replaces [results.json](results.json) with counts and every
disagreement. SteerGen caches compiled policies in its own checkout.
Two runs produced byte-identical JSON. The regression check verifies all
counts, case uniqueness for the 39 misses and their budget inequalities.
