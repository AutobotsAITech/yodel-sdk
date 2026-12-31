# Hosted assistant pilot

Use `yodel.hosted.Hosted` in a trusted Python service. It supports one
LookAskAct graph, one current fact, one claimed SingleAttempt action and one
source of evidence. The API must implement the [wire contract](#wire-contract)
directly or through a reviewed integration service. No vendor has been certified.
The playground, release installer and `yodel.activate` remain simulation-only.

## Start with reads

From a checkout, use Python 3.12, the pinned Rust toolchain and uv. The host
requires psycopg 3 and PostgreSQL 14 or newer. For a wheel installation, install
`psycopg[binary]==3.2.9` separately. The policy-only SDK needs no database.

```sh
make bootstrap
./yodel init orders --template runner
./yodel check orders --strict
./yodel test orders
```

The example can buy one item for up to $300. Over $100 it requires a Buyer's
consent, valid for 30 minutes. It suppresses another order for the same
purchase for 24 hours. Only use a trusted, stable purchase ID. Minting a new
ID on each assistant turn defeats this business rule. Review the field list
in exports.json and minimize what each provider receives.

Calculate the pin in the deployment review process. Use exactly the same
restrictions for review and execution. The pin covers the compiled bundle,
exports, tenant, account, host, action, connector revision and write mode.
Keep the approved value outside the policy directory and away from the model.

```python
import yodel
from yodel.hosted import Endpoint, Hosted

endpoint = Endpoint("acme", "store_1", "api.example.invalid", "orders.PlaceOrder", "v1")
with yodel.load("orders", strict_arithmetic=True) as policy:
    print(policy.exports["module"], endpoint.pin(policy))
```

In a dedicated database, have a separate migration owner apply the SQL files
in `migrations/` in numeric order. For example, as that owner in psql,
set the variable `pin` to the reviewed digest and provision a tenant login.
Use your database identity service or a secret manager for its credentials.

```sql
CREATE ROLE acme LOGIN NOSUPERUSER NOBYPASSRLS IN ROLE yodel_runtime;
INSERT INTO yodel.runner_deployments
    (tenant,module,pin,expires,write_limit,spend_limit_cents)
VALUES ('acme','orders.core', :'pin', now() + interval '1 day', 0, 0);
```

Use one unprivileged database login per tenant with TLS verification. Never
give these credentials, the provider bearer token or a Python object handle
to the assistant. Restrict egress to the configured service. The callbacks
below belong to the host. The directory verifies sessions, authorizes a
canonical identity for a specific subject and checks current role membership.
The review registry must affirm each external or runtime control for this
exact pin against current, independently collected evidence. Reject missing,
expired or incompatible evidence. Do not use a blanket approval callback.

```python
class Orders(yodel.Application):
    def propose(self, request, facts):
        return facts["Current"]

    def describe(self, proposal):
        return yodel.canonical(proposal).decode()

    def ask(self, question):
        review_inbox.put_once(question.id, question.role, question.text)

host = Hosted(
    "orders", endpoint, url=tenant_dsn, pin=approved_pin,
    token=secret_manager.current_token,
    authenticate=directory.authenticate, allowed=directory.allowed,
    accept_control=review_registry.accept_control, application=Orders(),
)
request = dict(subject=dict(tenant="acme", catalog="example",
                            type="Purchase", id="P1"), item="kettle")
offers = host.preview(session, request)
```

`preview` requires `read` and an active pin. Start with a read-scoped token.
Return only permitted fields to users and treat provider data as untrusted.
Keep the full Run, questions, logs and metrics on the server. Encrypt stored
data and backups, restrict access and set a retention schedule that preserves
unresolved holds and duplicate protection.

## Enable a limited write pilot

1. Qualify the integration with a test account and an independent effects log.
   Test expired facts, concurrent buyers, lost replies and delayed proof.
   Verify the service enforces conditional writes, deadlines, key retention
   and final exclusion. Keep writes off where those guarantees are absent.
2. Create an endpoint with `writes=True`. Repeat review with its new pin.
   The owner updates the existing deployment row with this pin, an expiry,
   a small write limit and a spend limit in cents. Give only the worker a
   scoped write credential. Start a new host with those reviewed settings.
   Both limits are cumulative per tenant and module across revisions.
   Admission consumes the allowance even if a write is later refused.
3. Call `host.start(session, request, stable_command_key)` to get a run ID.
   Allow only the specific action, here `orders.PlaceOrder`. Run
   `host.work()` periodically in a trusted worker. Record the returned progress.
   The service checks the initiator's permission again before admission.
4. Deliver the exact question text and ID to the eligible reviewer.
   `host.answer(session, question_id, yes=True)` requires `answer` and
   `approve:Buyer`. Use `yes=False` for a decline. `host.revoke(session, question_id)`
   requires `revoke` and works until admission. A new price needs new consent.
5. Use `host.inspect(session, run_id)` with `inspect`. Only DONE proves success.
   On HANDED_OVER, an operator with `reconcile` can call
   `host.reconcile(session, run_id)` to fetch fresh provider evidence.
   Never substitute a user-supplied receipt or an operator's guess.
   Call `host.close()` when the process shuts down.

Stop new admissions by expiring the deployment. Already admitted sends may
still finish. Keep the original reviewed worker, configuration, policy and
lookup access available for reconciliation. Do not replay requests after a
database restore until the ledger has been reconciled with provider records.

```sql
UPDATE yodel.runner_deployments SET expires=now()
WHERE tenant='acme' AND module='orders.core';
```

## Wire contract

Use TLS on port 443 with server certificate verification. Every request has
Bearer authorization and X-Tenant, X-Account and X-Revision headers. Return
JSON objects echoing those three values as tenant, account and revision.
The provider must authenticate the token and enforce this scope itself.
Use YODEL canonical JSON, UTC timestamps with milliseconds and string USD
amounts. The client limits each body to 1 MiB and uses a five-second socket
timeout. It follows no redirects. Per client it allows four concurrent calls,
paces starts at 20 per second and cools down after repeated failures or a
429/503. Enforce aggregate quotas at the service boundary across replicas.

| Call | Required behavior |
| --- | --- |
| POST /v1/facts | Read-only. Accept fact and subject. HTTP 200 echoes both, with rows, issuer (orders.core.Catalog), observed, validUntil, integer version and complete=true. Return one complete page with no next cursor. |
| POST /v1/operations | Receive only the policy-projected payload. Bind Idempotency-Key, X-Action, quoted If-Match version and X-Deadline atomically to the effect. Reject changed terms, late requests and key reuse with a different payload. A 200, 201 or 202 with operation and status=accepted acknowledges submission only. |
| GET /v1/operations/{operation} | Return HTTP 200 with operation, action, issuer (orders.core.Shop), payloadDigest from yodel.digest(payload), complete=true, final=true and no next cursor. The provider must attest to the actual effect and retain the lookup and key through the full recovery window. |

For completed operations, include status=completed, effects containing exactly
one nonempty effect ID and a receipt containing operation, intent, item,
charged and accepted. The policy verifies the receipt. For permanent refusal,
return status=refused, excluded=true, effects=[] and no receipt. This must
prevent any later execution for that key. Timeouts, missing lookups, invalid
proof and conflicting replies keep the claim held. Recovery only looks up an
admitted operation. It never retries a write.

## Verification and review follow-up

Run `make test-offline` without servers and `make test-postgres` with initdb
and pg_ctl available. For the optional frameworks use
`uv pip install --target target/frameworks -r tests/frameworks.lock` then
`make test-frameworks`. Full discovery uses `make test`. CI records test IDs,
durations, failures, skips and branch coverage under `artifacts/tests`.

The review added checks for nonfinal HTTP responses, incomplete bodies,
changed terms, a different charged amount, duplicate provider calls and
concurrent spend. The loopback tests use HTTP in place of the TLS connection.
Before promotion, run the actual integration over TLS with rotated secrets,
measure recovery after a restore and verify the independent effects log.
Configure alerts on `host.store.metrics()` for unresolved count, oldest hold
in seconds, handed-over runs, errors and held or admitted cents. Add external
latency and cost telemetry. Qualify load and failover separately. Multi-action
plans, webhook processing and reversals need separate provider-specific review.

## Independent intent and end-state checks

Pass an independently reviewed [IntentContract](INTENT.md) as intent= to Hosted and include it in endpoint.pin(policy, intent=contract). The intentContract control requires external review. A final receipt that fails the contract is handed over, not marked done.
