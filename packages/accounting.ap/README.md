# Accounts payable reference

This synthetic deployment can create one draft or one discrepancy case for
a canonical vendor invoice. A case refers a discrepancy for review. Neither
route can post entries, initiate payments or change bank details.

## Try a decision

```sh
yodel check accounting.ap
yodel simulate --fixture AP01
yodel explain --fixture AP05
yodel simulate --fixture AP06
```

These are offline review snapshots. AP01 permits the low draft, AP05 denies
a stale candidate, and AP06 considers the nine-unit discrepancy. AP02, AP03
and AP12 are also available. Use the printed replay command to check the
frozen decision against the package. The multi-step workflow runs separately
in the disposable PostgreSQL sandbox.

```sh
make verify M=0.8.1 CASE=AP12
make verify M=0.8.1
```

Open `artifacts/diagnostic/sdk/AP/AP12/lost.json` for the filtered test.
Follow the review hash, original operation, unresolved hold at the first miss
and the single settlement. The journal has a separate authenticated index.
Per-run IDs isolate the synthetic documents. The complete trial runs 500
matches with 10 concurrent callers. All model usage and pricing are scripted.

## Rebuild

The attached source and graph in `fixtures/accounting` are immutable inputs.
The trusted builder generates the closed registry, permission sets, predicates,
agent descriptors and lock. After reviewing an intentional change, regenerate
the vectors separately and inspect the semantic diff before accepting it.

```sh
PYTHONPATH=python .venv/bin/python packages/accounting.ap/builder.py
PYTHONPATH=python .venv/bin/python packages/accounting.ap/vectors.py
git diff -- packages/accounting.ap playground/vectors.json
```

The original teaching simulator is never imported. Deployment code in
`application.py` and `sandbox.py` remains outside the offline wheel.
`baseline.json` identifies the SDK candidate and the digest of shared code.
The S06 automation compares the installed capabilities and exercises a second
scripted runner and catalog. Independent adoption and external model quality
are separate, outstanding release checks.
