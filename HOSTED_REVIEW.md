# Hosted assistant code review

**Recommendation** — enable a read-only pilot first. Enable writes for a
single tenant and action only after the provider passes the contract checks
in [the deployment guide](HOSTED.md). The implementation targets the
provider-neutral HTTPS contract. It does not certify a particular API.

## Findings addressed in this change

| Priority | Finding | Fix and regression coverage |
| --- | --- | --- |
| P0 | A restart could lose a decision or leave two workers able to send. | [PostgresStore](python/yodel/postgres.py) locks the claims, subject, operation and module budget, then commits the order with a lease and version check before I/O. [Process tests](tests/test_postgres.py) kill workers on both sides of send and race four processes. |
| P0 | A count limit alone allowed concurrent purchases to exceed a shared monetary limit. | [The admission ledger](migrations/007_runner.sql) accounts in integer cents. Two concurrent $90 requests under a $179.99 ceiling admit only one. Refusal does not replenish the allowance. |
| P0 | Reusing an approval after a role or price change could authorize a different purchase. | [Runner](python/yodel/runner.py) rechecks eligibility, uses the original observation time and binds each question to its terms. [Hosted tests](tests/test_hosted.py) revoke access, change terms across a restart and verify the new question. |
| P0 | A timeout, partial page, HTTP 202 or mismatched charge could be mistaken for final evidence. | [The adapter](python/yodel/hosted.py) requires a complete, correctly scoped HTTP 200 lookup and checks the operation, payload digest and effect count. The policy must verify the receipt. A lost reply followed by a 404 and a later proof results in one send. |
| P1 | Errors exposed raw exception messages. Token retrieval could outlast the deadline. | Worker logs record a run ID and error type. A test injects a fake secret. [Transport tests](tests/test_https.py) use a local TLS server to exercise certificate verification, credential rotation, HTTP-date throttling and deadline checks. |
| P1 | Stale helpers, a mock on the wrong compile path, import leakage and weak rehearsal checks reduced confidence in CI. | Fixed the checkout and activation tests, limited import path changes, closed policy processes and made rehearsal reject duplicate calls. Separate discovery jobs record timings, unexpected skips and branch coverage. |

## Deployment decisions still required

- **Provider owner** — verify that the token scopes, TLS endpoint, operation key,
  conditional write, retention, final absence and authoritative receipt semantics
  match the contract. Compare actual effects to the admitted payload independently.
  Treat inconsistent records as incidents and suspend new admissions.
- **Service owner** — integrate the real identity directory, approvals inbox,
  token rotation, reviewed control registry and alert destinations. Expire the
  database authorization when evidence expires. Isolate workers from model code,
  limit fleet-wide traffic and enforce an end-to-end request deadline in the
  service. The client has per-instance pacing and a socket timeout.
- **Repository owner** — require the discovery matrix, packaged verification
  and policy checks in branch protection. Configure required reviewers for the
  GitHub environments `policy-review` and `provider-sandbox`. The [policy job](.github/workflows/policies.yml)
  flags new, removed, looser and unclear policies for review. An environment
  name alone does not enforce approval.
- **Release owner** — configure the [manual sandbox workflow](.github/workflows/provider-sandbox.yml)
  on main with environment variables `YODEL_SANDBOX_HOST`,
  `YODEL_SANDBOX_IDENTITY`, `YODEL_SANDBOX_ADAPTER` and the environment
  secret `YODEL_SANDBOX_TOKEN`. The identity and adapter are the approved
  64-character hex digests. Use the lab's test account and retain the redacted
  attestation. This workflow exercises the existing lab schedules. Confirm the
  lab runs the deployed adapter revision before relying on its evidence.
- **Operations** — rehearse database restore and pin rotation with unresolved
  writes. Qualify sustained load on isolated infrastructure. The scheduled
  smoke test exercises the existing sandbox workload. It cannot establish
  the capacity of a specific hosted API.

## Reproduce locally

Use the prerequisites in [HOSTED.md](HOSTED.md) and the OpenSSL CLI for the
ephemeral loopback certificate. The following checks need no live API keys.

```sh
make lint
make test
uv pip install --target target/frameworks -r tests/frameworks.lock
make test-frameworks
.venv/bin/python tools/check_policies.py
./yodel eval compare --baseline main
```

For a pull request, pass its base commit to `tools/check_policies.py` to see
the rule changes. For functional release checks from a checkout containing
all new files in Git, run `make release-cache` and `make verify M=1.0 LOAD=0`.
