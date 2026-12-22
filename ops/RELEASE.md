# YODEL 0.1.0 self-hosted simulation

Start with **restaurant reservations**, **online shopping** and **purchase returns**.
All three use synthetic data. The archive carries no live connector, production
accounting permission, cloud credentials or model access. A tag grants no authority.

## Build and install

Use a clean, full Git checkout on Linux x86-64 or macOS on Apple silicon. Each
platform builds, installs and qualifies its own archive. Pin the compiler, interpreter and
dependencies below. Build on a machine you control. Fetch dependencies once on the
build machine, then build offline.

```sh
make bootstrap
make release-cache
make distribution
(cd artifacts/dist && sha256sum -c SHA256SUMS)
```

The cache step downloads the locked binary inputs for
[Linux](linux-x86_64.lock) or [macOS](macos-arm64.lock) from PyPI and the
Temporal CLI release. A missing artifact or digest mismatch stops packaging.
The tarball contains the locked Rust binary, wheel, dependency
wheels, server binaries, migrations, examples, adapter tests, inspector, source
and runbooks. It includes both reference bundles and X05. The package inventory
in `artifacts/release.json` records the revision, file checksums and Program
and lock digests. The final qualification report is a detached artifact so
signing it cannot change the bytes being qualified.

Transfer the tarball and SHA256SUMS from `artifacts/dist/` over a trusted
channel. Authenticate the archive digest independently against the reviewed
report before extracting. Checksums alone cannot authenticate a publisher.
On a fresh machine with Python 3.12.8 including venv and ensurepip, run as a
non-root user in an empty directory. No package index or credentials are needed.
On macOS, replace `linux-x86_64` with `macos-arm64` below. If `sha256sum` is
missing, use `shasum -a 256`. The installer refuses an archive built for another
platform.

```sh
grep '  yodel-0.1.0-linux-x86_64.tar.gz$' SHA256SUMS | sha256sum -c -
mkdir yodel-0.1.0
tar -xzf yodel-0.1.0-linux-x86_64.tar.gz -C yodel-0.1.0
cd yodel-0.1.0
python3.12 -I tools/install.py --host
export PATH="$PWD/.venv/bin:$PWD/.venv/pgserver/pginstall/bin:$PATH"
yodel demo dinner --case DIN06 --variant lost
yodel demo shopping --case BUY03 --variant decline
yodel demo returns --case RET01
```

Omit `--host` for a wheel-only install. Inspect and replay with the commands
printed by each demo from the same directory. A lost reply leaves one booking,
the extra cent at checkout requires consent and delivery alone leaves the
return pending until USD 80 posts to the original payment method. See
[the walkthroughs](../README.md) and [SDK](../SDK.md).

```sh
yodel check inquiry
yodel simulate --case inquiry --variant resolved
yodel check accounting.ap
yodel simulate --case AP12
yodel check refund
yodel simulate --case X05
```

The last three simulations are decision fixtures. To see full fault histories,
run the cumulative gate below. The test sources in the distribution include
the controlled journal and its independent index. Never register application
code found in a portable bundle as trusted code.

## Isolated deployment

Use the [Compose profile](compose.yml) with the Linux archive from the release root. Stage the verified
archive and SHA256SUMS in `artifacts/dist/` and preload the base image by digest
from [Dockerfile](Dockerfile). No other files belong in the Docker build context.
Build and run with network disabled. The container has no ports, mounts no
secrets, drops all capabilities, uses a read-only filesystem and runs as UID
10001. A private temporary volume holds synthetic state. The host starts
PostgreSQL on a local socket, Temporal on loopback, a worker and independent
synthetic providers. It exits after the requested workflow. Output includes
the provider ledger and worker history count. Preserve the output outside the
container. The disposable profile cannot operate a persistent production service.

```sh
docker compose -f ops/compose.yml build
docker compose -f ops/compose.yml run --rm simulation
docker compose -f ops/compose.yml run --rm simulation shopping --case BUY03 --variant decline
docker compose -f ops/compose.yml run --rm simulation returns --case RET01 --variant base
```

The equivalent installed host command is
`python -I -m host dinner --case DIN06 --variant lost`. Use an isolated network
namespace with no external routes. Keep migration, safety, tenant runtime and
provider credentials separate. Tenant logins inherit only `yodel_runtime`.
Keys and passwords in the disposable lab are generated per invocation.

| Component | Supported build |
| --- | --- |
| Distribution, Rust core and Python SDK | 0.1.0, Linux x86-64 glibc or macOS arm64, Python 3.12.8 |
| Language and IR | 2.0 |
| Canonical codec | 1.0 |
| Build | Rust 1.93.0, Cargo.lock, uv for bootstrap and clean tests |
| PostgreSQL | 16.2 via pgserver 0.1.4, psycopg 3.2.9, migrations 001–005 |
| Temporal | CLI 1.6.2, development server 1.30.2, Python SDK 1.20.0 |
| Workers | v1 and v2 state mappings, compatibility target language 2.0 with graph roles at 6c80689 |
| Telemetry | OpenTelemetry SDK 1.45.2, disabled by default |

The pinned database and development workflow server are for the isolated lab.
Review dependency advisories and refresh pins before any wider deployment.

## Regular CI and manual performance tasks

Pull requests and pushes to main run `make verify M=1.0 LOAD=0` after setup.
This includes the virtual-time drill and skips benchmarks, load trials and the
soak. Run `make time-travel` to repeat just the drill after bootstrapping.
The test advances the gateway's trusted clock across review boundaries with
real PostgreSQL and a synthetic provider. It checks recovery after five minutes,
escalation at 15 minutes and a two-hour unresolved hold with no duplicate send.
The test does not change the system clock or sleep through the outage.

Use **Actions → Performance tasks → Run workflow** or run one task locally.
Run on an isolated machine for meaningful measurements.

| Task | Local command | Scope |
| --- | --- | --- |
| load-smoke | `make load-smoke` | Short outage, one crash per boundary and four seconds of mixed traffic |
| load-test | `make load-test` | Five-minute outage, 100 crashes per boundary and three 30-minute trials |
| soak-test | `make soak-test` | Two hours of sustained mixed traffic only |
| host | `make verify M=0.7 LOAD=1` | Host suites and load cohorts |
| sdk | `make verify M=0.8.2 LOAD=1` | SDK suites, cold starts and 500 AP operations |

The first three tasks write checkout diagnostics to
`artifacts/diagnostic/<task>/`. The host and SDK gates write their own milestone
reports. The complete packaged release gate below repeats the real-time trials.
Latency, throughput, memory growth and queue depth require wall-clock measurements.
Standalone diagnostics and virtual-time results cannot satisfy that gate.

## Qualification and evidence

Run from the original build checkout on either supported platform. Evidence binds
one platform's archive and cannot qualify the other. Use one run at a time. Keep the build
cache available, including Git history for the v0.9 replay. Archive the entire
artifacts directory between candidates. Never combine evidence across digests.

```sh
make verify M=1.0 LOAD=0
make qualify M=1.0 PROFILE=playground-offline
make qualify M=1.0 PROFILE=playground-durable
# Only with the approved external lab configured
make qualify M=1.0 PROFILE=provider-sandbox
make verify M=1.0
```

The gate extracts a fresh installation, independently rebuilds the core and
archive, runs the installed CLI, replays both directions with v0.9 and repeats
the 160-ID matrix. The offline report covers 32 IDs and 111 variants. The
durable report covers 31 IDs and 110 variants. SIM01 is offline only. The
[lab instructions](README.md) describe the provider challenge, independent
adoption and model cohorts, telemetry, review records and full load targets.
Use the 1.0 candidate digest and paths. Only the explicit provider profile may
contact the approved lab. A missing destination leaves the gate blocked.

Read `artifacts/1.0/manifest.json`, the predeclared `plan.json`, each profile
report and the linked files. Check the archive and wheel hashes against
SHA256SUMS. `LOAD=0` marks load as skipped and writes its functional summary
under `artifacts/diagnostic/1.0/`. A case filter is also diagnostic. A missing,
stale, failed or incomplete result is a no-go. A successful simulation never
authorizes business effects.

* Open `inspector.json` with exporters disabled. Compare 11A and 11B with 11C.
  Clarification and approval consumed both interruptions. The third prompt was
  refused with BUDGET_EXHAUSTED and zero calls. For AP12 read the held timeline,
  the original operation, ledger and next wake, then the independent journal
  and index under AP/AP12. A nonfinal miss preserves the hold. No retry is safe.
* Check `shadow-decisions.json`, `dashboard.json` and the drills. Confirm the
  alert reaches the expected owner, the inspector can locate the original
  receipt and the rollback worker suspends incompatible state. Review every
  unresolved operation against the ledger and provider evidence. The synthetic
  holds inventory is a drill record. Production exposure needs separate review.

For comparison, put the independently reviewed v0.9 measurements in
`YODEL_EVIDENCE/performance.json`. Pin its canonical SHA-256 using
`YODEL_PERFORMANCE_DIGEST`. Include the new `candidate` digest, the `prior`
commit, three ordered `trials` with integer `p95Us`, `p99Us`, `peakKiB` and
`queueDepth`, and `cost` entries for `inquiry` and `accounting` with integer
`totalCents` and `verified` counts. Use matching machines, workloads, cohorts
and cost definitions. See [the comparison](../tests/performance.py) for
the units. The report preserves the numerator and denominator of the cost
difference. A zero completion count fails comparison. Investigate p95 or
memory increases over 15% and verified cost increases over 10% before review.

### Independent decisions and signature

Distribution readiness requires a clean reproducible build, successful isolated
installation, both profiles, inspection, stop and rollback evidence. API freeze
also requires the reference workflows, external providers, model quality,
adoption, load, security and all owner reviews. Any unresolved blocker keeps
the release on hold. Live activation remains disabled independently.

The workflow owner reviews the exact candidate and supplies `owner.json` under
`YODEL_EVIDENCE`. Pin its canonical SHA-256 in `YODEL_OWNER_DIGEST` through
trusted deployment configuration. Use [the validator](../tests/delivery.py)
for the exact fields. The owner and five evidence references are distinct
opaque SHA-256 identifiers. Record reviewed and expiry times as Unix seconds.
The owner must confirm that live effects and production accounting are false.
After reviewing the final report, the owner signs its exact bytes outside the
build system using a private key held outside the repository.

```sh
ssh-keygen -Y sign -f "$OWNER_KEY" -n yodel-release-1.0 artifacts/1.0/manifest.json
PYTHONPATH=python .venv/bin/python tests/check_report.py \
  --allowed-signers "$TRUSTED_OWNER_KEYS" --owner "$OWNER_REFERENCE"
```

The allowed-signers file must come from independent trust configuration. Its
principal must be the owner's registered reference. Archive the original bytes,
detached signature, package, checksums and evidence together. A no-go can be
signed for the incident record. Verification still refuses promotion.

No live workflow is proposed. A future proposal needs a separate §5.3 assessment
of current guarantees and a §11 signed decision identifying workflow version,
qualified connector, allowlisted tenant, incident owner and expansion criteria.
The proposed canary is one tenant and ten individually approved objectives.
Review every attempt, denial, hold and evidence discrepancy before expanding.
AP remains sandbox-only. There is no activation switch in this distribution.

## Stop, restore and rollback

1. Disable admission first. Use a dedicated authenticated login with only
   `yodel_safety` membership and the operator connection to the accepted-state
   database. Choose the narrowest safe scope. If uncertain stop globally.
   Set the psql variables to the desired scope, expected generation and the
   SHA-256 reference of the authorized incident record. Use zero for the first
   decision on that exact tuple. The function records the login and time.
   A concurrent decision invalidates a stale expected generation.

   ```sql
   SELECT * FROM yodel.admission_controls ORDER BY generation DESC LIMIT 20;
   SELECT yodel.admission_control(:'tenant', :'scope', :'target',
                                  true, :expected, :'receipt');
   ```

   For global use empty tenant and target. For tenant use the database tenant
   name and empty target. Within a tenant, skill selects the reviewed skill ID,
   provider selects the registered binding key, and objective selects its ID.
   A committed stop serializes against admission and handoff. Confirm every
   gateway sees the fence or isolate it within five seconds. Disconnect older
   gateways without this control before rolling out migration 005.
2. Preserve operations, attempts, grants, approvals, holds, original receipts,
   audit chains, Temporal histories and the independent provider journal. Keep
   the compatible reader and worker for each pinned run. A possible send must
   stay held. Use only authorized lookups against its original operation. Page
   the recovery owner for an overdue review and escalate unassigned holds at
   once. A timeout or a stale backup cannot prove absence.
3. Before changes, capture an encrypted consistent PostgreSQL backup with
   `pg_dump -Fc`, role and key references, the matching Temporal database
   backup or history exports and the independent provider records. Keep them
   outside the release. Restore with `pg_restore --exit-on-error` to a fresh
   isolated database with no mutation clients. Rebuild projections, verify
   seals and reconcile every possible missing send against provider truth.
   The restore drill deliberately restores a pre-send snapshot.
4. Apply additive migrations in order as the schema owner. Keep the previous
   lock, source revision and compatible readers. Route only new simulation
   traffic to a compatible build. Never run a pre-005 dispatcher against the
   stopped ledger. An approval keeps its original deadline. Uncertain handoffs
   cannot send again. A migrated history stays pinned or suspends until an
   independently validated reverse mapping is available. Do not drop columns
   or restore over the current ledger as a downgrade.
5. Reproduce the incident, repeat the affected suite and compare shadows.
   Record timestamps, operator, affected operations, last compatible build,
   evidence, supervisor, next review and restart decision. Only after fresh
   approval may the safety login clear the stop using the returned generation,
   a new receipt and `false`. Old grants remain invalid. Require fresh review
   and authorization. An approve or reserve on a review from before the stop
   returns `FENCED` and releases it with no effect. The owner then resubmits
   the objective with its current sequence to open a new reviewed plan.
   On any restore uncertainty leave admission disabled.

## Ownership and support

YODEL is licensed under the [Apache License 2.0](../LICENSE). Redistributions
must keep the [NOTICE](../NOTICE) file and the third-party notices of bundled
dependencies. Report vulnerabilities privately as described in the
[security policy](../SECURITY.md), never in a public issue. Keep credentials
and customer records out of issues, logs and fixtures.

Announce deprecations in the release notes with the affected versions, a
migration path and a tested rollback. Preserve old readers and workers until
all pinned histories close or migrate. Reject unsupported versions explicitly.
