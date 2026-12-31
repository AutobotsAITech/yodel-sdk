# Run a reviewed assistant

`yodel.assistant.Assistant` runs a compiled plan on PostgreSQL. The
[fulfillment policy](examples/fulfillment/module.yodel) reserves stock, orders
the item and can release the reservation if the order fails. Every forward
step requires proof before the next can start. A release requires separate
consent. For one action see [Hosted](HOSTED.md).

| Responsibility | Owner |
| --- | --- |
| Actions, order, compensation, predicates, spend, consent, claims, record visibility and proof | The reviewed YODEL source and locked exports |
| Preflight, collision detection, authorization and evidence decisions | The YODEL evaluator |
| Session authentication, current permissions, grants, secrets, provider routing and review delivery | Trusted Python services |
| Reservations, leases, progress, alerts and recovery | Python worker and PostgreSQL |
| Candidate selection | A model sees the permitted fields and returns an integer. It has no credentials or dispatch method. |
| Conditional writes, durable idempotency and authoritative proof | Each qualified provider or its reviewed integration service |

## Build and exercise

Use a clean checkout, the pinned Rust toolchain, Python 3.12.8, uv and
PostgreSQL 14+ with `initdb` and `pg_ctl` on PATH. Run as a non-root user.

```sh
make bootstrap
make test-production
make test
make lint
make wheel
```

The [integration tests](tests/test_assistant.py) supply the test directory,
providers and model. They start a real disposable database. No live
credential is needed. The wheel includes the evaluator, SDK, policies and
migrations. Install the matching platform wheel, the pinned dependencies in
`requirements.lock` and your application package in a dedicated virtual
environment. The simulation archive has no authority to run this service.

## Configure a deployment

This example uses the existing Claude adapter. Supply a pinned model ID,
current model prices in dollars per million tokens and immutable application
build digest from reviewed configuration. Use the same deployment description
during review and startup. Paths, hosts and account names come from trusted
configuration. The worker factory is ordinary installed Python code.

```python
from pathlib import Path
import yodel
from host.claude import Claude
from yodel.assistant import Assistant, Deployment
from yodel.connectors import Connector
from yodel.hosted import Endpoint
from yodel.identity import Introspection, SecretFile
from yodel.models import Model, Price
from yodel.qualification import Registry
from yodel.selection import Selector

policy = yodel.ROOT / "examples/fulfillment"
secrets = Path("/run/secrets")

class Fulfillment(yodel.Application):
    def propose(self, request, facts):
        return [offer for rows in facts.values() for offer in rows]

    def describe(self, proposal):
        return yodel.canonical(proposal).decode()

    def ask(self, question):
        inbox.put_once(question.id, question.role, question.text)

def deployment(config):
    actions = ("Reserve", "Release", "PlaceOrder")
    routes = tuple(
        Connector(
            Endpoint(config.tenant, config.accounts[action], config.hosts[action],
                     "fulfillment." + action, config.revisions[action], writes=True),
            SecretFile(secrets / action),
        )
        for action in actions
    )
    model = Model(config.model_id, Price(config.input_price, config.output_price),
                  Claude(SecretFile(secrets / "model")()))
    return Deployment(
        "Fulfill", routes,
        {"Stock": "fulfillment.Reserve", "Reversal": "fulfillment.Release",
         "Current": "fulfillment.PlaceOrder"},
        Selector(model, "Choose the best available offer.", tokens=8192,
                 micros=500000, seconds=30),
        config.build_digest,
    )

def worker():
    return Assistant(
        policy, deployment(config), url=config.tenant_dsn, pin=config.approved_pin,
        application=Fulfillment(),
        authenticate=Introspection(config.introspection_url, config.issuer,
                                   config.audience, config.tenant,
                                   SecretFile(secrets / "introspection")),
        allowed=directory.allowed, grants=directory.grants,
        accept_control=Registry(Path("/run/review")),
    )
```

Provide your own config, authenticated directory and idempotent inbox.
`allowed(person, right, subject)` checks a canonical identity and the exact
tenant and subject. Rights include read, fully qualified actions, inspect,
answer, approve:Buyer, revoke and reconcile. With `principal=`, pass a
trusted `grants(principal, actor, subject, action)` callback returning the
current chain for YODEL delegation checks. Never take grants from the model.
The introspection service must return active, iss, aud, tenant, sub and
integer exp. Rotate mounted provider and introspection secrets atomically.
Restart the model client on model key rotation. Restrict network egress and
use separate scoped credentials for the API and worker.

## Qualify and activate

1. Call `deployment(config).review(policy)` in the release process to get
   the pin and controls. Supply the same optional restrictions to review and
   startup. Rebuild and review whenever code, model, prompt, pricing, routes,
   restrictions or policy change. Verify the deployed image against the build
   digest independently.
2. Implement the [wire contract](HOSTED.md#wire-contract). A custom
   `Connector.factory(endpoint, token_supplier)` returns a trusted
   [Transport](python/yodel/connectors.py). Normalize replies to the same
   contract, including the tenant, account and revision echo. Never retry
   writes. For several facts the worker sends `X-Yodel-Versions` containing
   canonical JSON from graph field to version in place of the single
   `If-Match`. For this example the keys are current, stock and reversal.
   Enforce all versions and the earliest deadline atomically with the write.
   Use a coordinator if providers cannot enforce those conditions directly.
   Keep writes off when the guarantee is unavailable.
3. In an **isolated test account**, run `qualify_test_account` with a fresh
   operation ID, two different valid payloads, valid and stale conditional
   headers with the same future X-Deadline, issuer and independent
   `effects(key)` reader. This issues real concurrent writes and checks
   final proof, duplicate suppression and permanent exclusion. Reserve HTTP 409
   on writes for a key reused with different terms. Custom transports raise
   `yodel.hosted.IdempotencyConflict` on that explicit rejection. A timeout
   cannot establish that the provider refused the conflicting input. Separately
   test TLS, expiry, rate limiting, delayed settlement, failover, key retention
   through the recovery window and secret rotation against each provider.
4. An independent reviewer publishes evidence for every control, including
   integration, security, load, recovery, modelQuality and each connector.
   Test real labelled model cases for completion, cost, unauthorized effects,
   duplicates and false success. Use the [evaluation guide](SDK.md#measure-it)
   and exercise the actual selector on representative inputs. Establish
   release thresholds for the deployment. A passing scripted suite alone
   cannot qualify a live model.
5. Mount the review registry read-only. For each control use
   `/run/review/<pin>/<yodel.digest(control)>.json` with fields `pin`,
   `control` (its digest), `report` (64 lowercase hex digits identifying the
   independently retained report), `passed` (true), `issued` and `expires`
   (UTC timestamps). Registry integrity depends on the publisher and filesystem
   permissions. Missing or expired evidence blocks new work.
6. In a dedicated database, run the SQL migrations in order as the migration
   owner. Existing deployments through 007 need only 008. Provision tenant
   logins and the deployment allowance as described in [Hosted](HOSTED.md),
   using module `fulfillment.core` and the independently approved assistant
   pin. Start with zero write and spend allowances. Include reversals when
   sizing limits. Require verified TLS, encrypted backups and a retention
   policy covering every unresolved claim and reservation.

## Operate and recover

```sh
python -I -m yodel.worker application:worker ready
python -I -m yodel.worker application:worker once
python -I -m yodel.worker application:worker metrics
python -I -m yodel.worker application:worker serve --interval 5 --alert-seconds 300
```

Use the [systemd unit](ops/yodel-assistant.service) with a versioned virtual
environment under /opt/yodel/current. Provision the mounted files and the
unprivileged service account before starting. Readiness verifies deployment,
review and database access. Run provider probes separately. Scale workers
against the same database. Set aggregate quotas at the service boundary.

Call `start(session, request, key)` with a stable command key and purchase
subject. Retry interrupted intake with the same key and identical request.
Use `inspect_plan(session, id)` to present terms, totals and fingerprint to
the eligible reviewer. Inspectors without current role membership see only
plan status, steps and run IDs. Full child inspection requires both inspection
rights and that role. An unverified SETTLED child stalls the plan for
investigation, including any reversal. Call `decide(session, id, fingerprint, yes=True)` only
on authenticated consent. Use false for a decline. The preflight decision
describes the initial review. Only status DONE proves plan completion.
`stop(session, id)` revokes outstanding forward authority. Admitted work
may finish. Deliver child questions once and use `answer`, `revoke`,
`inspect` and `reconcile` as in the hosted guide. Keep full runs on the server.

The selector reserves a per-call token ceiling and a cumulative per-plan
microdollar allowance. Streaming callbacks are provisional and server-only.
Unknown model charges remain reserved. Investigate them against provider
billing before any new attempt. An unknown write blocks successors and
compensation. Reconcile the original operation using provider lookup.

Forward JSON progress and investigate events to your alerting service. Inspect
`yodel.assistant_events` by tenant and plan or run ID. Supply an optional
`host.telemetry.Telemetry` for tenant-scoped OTLP spans. Close the telemetry
exporter when its owner exits. Track aged holds, uncertain calls, partial
plans and admitted spend. Archive audit evidence outside the runtime database.

For rollout or rollback expire the old deployment row to halt admissions.
Retain the old worker and lookup credentials for existing operations. With
expired evidence construct that pinned worker with `recovery_only=True` and
lookup-only credentials. It polls unresolved operations and cannot start a
plan or admit a write. Reconcile restored ledgers against independent provider
records before resuming. Switch the application and deployment pin together.
Never move open plans to another build or automatically replay them.

This profile uses compiled LookAskAct steps, one subject across facts, one
proof per action and a common spend field. It requires a separate approval
for compensation and rejects automatic undo allowances and liability meters.
It does not certify any particular vendor.

## Independent intent and end-state checks

Set Deployment(..., intent=contract) using an independently reviewed [IntentContract](INTENT.md). The deployment pin and reviewer-controlled intentContract obligation include the contract's pin, and child runs cannot advance the plan without independent receipt validation.
