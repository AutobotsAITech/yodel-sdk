"""Disposable PostgreSQL and authenticated synthetic registrations for tests and examples."""

from contextlib import contextmanager
import copy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
from typing import Iterator, Any
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from yodel import compile, decode, Data, ROOT, closure, directory, digest, evaluate
from yodel.snapshot import declaration
from yodel.snapshot import limits as policy_limits
from yodel.world import snapshot
from .controller import Deployment
from .provider import provider, Endpoints
from .policy import defaults, envelope, require, METERS, compose
from . import store


def pg_bin(executable: str) -> str:
    pg_config = shutil.which("pg_config")
    if pg_config:
        bindir = subprocess.check_output([pg_config, "--bindir"], text=True).strip()
        if (Path(bindir) / executable).is_file():
            return str(Path(bindir) / executable)
    return shutil.which(executable) or executable


@contextmanager
def database(root: Path) -> Iterator[str]:
    data = str(root / "pg")
    password = secrets.token_hex(24)
    pw = root / "initial"
    pw.write_text(password + "\n")
    pg = pg_bin("pg_ctl")
    subprocess.run(
        [
            pg_bin("initdb"),
            "-U",
            "postgres",
            "--pwfile",
            str(pw),
            "-D",
            data,
            "-E",
            "UTF8",
            "--locale=C",
            "--auth-local=scram-sha-256",
            "--auth-host=reject",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    pw.unlink()
    subprocess.run(
        [
            pg,
            "-D",
            data,
            "-l",
            str(root / "server.log"),
            "-o",
            # Pin the port so an exported PGPORT cannot move the socket away
            # from the conninfo below.
            f"-k {root} -p 5432 -c listen_addresses='' -c max_connections=80",
            "-w",
            "start",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    try:
        yield make_conninfo(
            host=str(root),
            port=5432,
            dbname="postgres",
            user="postgres",
            password=password,
        )
    finally:
        subprocess.run(
            [pg, "-D", data, "-m", "fast", "-w", "stop"],
            check=True,
            stdout=subprocess.DEVNULL,
        )


def migrate(admin: str) -> None:
    with psycopg.connect(admin, autocommit=True) as conn:
        for migration in sorted((ROOT / "migrations").glob("*.sql")):
            conn.execute(migration.read_text())


def contracts() -> dict[str, Data]:
    result = {
        name: closure(directory(name))[0]["connectors"]["Contract"]
        for name in ("dinner", "shopping", "returns")
    }
    for name in ("market", "journal"):
        result[name] = dict(
            profile="SingleAttempt",
            implementation=name,
            effect=["disclose", "external", "irreversible", "write"],
            requires=[
                "Version",
                "OperationLookup",
                "IntentCoverage",
                "ConditionalAppend" if name == "journal" else "Recipient",
            ],
            permittedFields=["reference"],
            mode="SIMULATION_ONLY",
        )
    for kind, profile, effects in [
        ("local", "Transactional", ["write"]),
        ("search", "ReadOnly", ["disclose"]),
        ("simulation", "Simulation", ["write"]),
        ("keyed", "Idempotent", ["write", "disclose", "external"]),
        ("indexed", "Reconcilable", ["write", "disclose", "external"]),
    ]:
        result[kind] = dict(
            profile=profile,
            implementation=kind,
            effect=effects,
            requires=[profile],
            permittedFields=["reference"],
            mode="SIMULATION_ONLY",
        )
    return result


@lru_cache
def suppression() -> dict[str, int]:
    """How long each policy says a settled claim keeps suppressing, in seconds."""
    result = {}
    for kind, package in [
        ("dinner", "dinner"),
        ("shopping", "shopping"),
        ("returns", "returns"),
        ("journal", "accounting.ap"),
    ]:
        window = declaration(compile(package), "claim")["suppress"][2]
        result[kind] = -(-int(window) // 1000)
    return result


def attest(expected: Data, tenant: str) -> Data:
    adapter = digest(expected)
    return dict(
        copy.deepcopy(expected),
        proof={
            k: dict(
                adapter=adapter,
                scope=tenant,
                environment="sandbox",
                owner="synthetic-provider",
                instant="acceptance",
                expires=86400,
                fixture=k,
                evidence=digest([tenant, k, adapter]),
            )
            for k in expected["requires"]
        },
    )


def credential(dep: Deployment, **changes: Any) -> Data:
    rights = [
        "submit",
        "approve",
        "reserve",
        "dispatch",
        "recover",
        "inspect",
        "pause",
        "resume",
        "terminate",
        "reconcile",
        "replay",
        "invoke",
    ]
    body = dict(
        issuer="sandbox",
        audience="yodel",
        tenant=dep.tenant,
        principal="guest",
        agent="agent1",
        actor="app",
        role="Principal",
        expires=864000,
        principalRights=rights,
        agentRights=rights,
    )
    body.update(changes)
    return envelope(dep.issuer, body)


@lru_cache
def template(
    tenant: str,
    kind: str,
    amount: int = 0,
    alternate: bool = False,
    prepared: bytes | None = None,
) -> Data:
    if kind in {"local", "search", "simulation"}:
        costs = (
            {"steps": "1", "writes": "1"}
            if kind != "search"
            else {"steps": "1", "reads": "1", "disclosures": "1"}
        )
        return dict(
            kind=kind,
            target=kind,
            candidate={"id": kind},
            payload={"reference": "synthetic"},
            engine=None,
            roles=[],
            deadline=3600,
            principal="guest",
            agent="agent1",
            costs=costs,
            limits=costs.copy(),
            channel="internal",
            template="1",
            skill="1",
        )
    if kind in {"market", "journal", "keyed", "indexed"}:
        item: Data = (
            dict(version="1", recipient="vendor", available=True, eligible=True)
            if kind != "journal"
            else dict(
                version="1",
                open=True,
                vacant=True,
                document="D1",
                organization="org",
                vendor="V1",
                po="PO1",
                receipt="R1",
                account="A1",
                rule="rule1",
                period="jan",
            )
        )
        payload: Data = dict(reference="synthetic")
        roles = ["Principal"]
        deadline = 86400
        engine = None
    else:
        ex, _ = closure(directory(kind))
        script: Data = {}
        if amount:
            script["edit"] = (
                {"fee": amount} if kind != "shopping" else {"price": amount - 2000}
            )
            script["only"] = True
        snap = decode(prepared) if prepared else snapshot(kind, script, ex, tenant)
        if alternate:
            variant = snapshot(kind, {}, ex, tenant)["candidates"][1]
            if amount:
                for k in ["fee"] if kind == "dinner" else ["price", "total"]:
                    variant[k] = snap["candidates"][0][k]
            snap["facts"]["Current"]["rows"] = [variant]
            snap.update(candidates=[variant], evidence=[digest(variant)])
        result = evaluate(kind, snap)
        require(
            result["decision"]["verdict"] in {"ALLOW", "NEEDS_APPROVAL"}, "INELIGIBLE"
        )
        item = result["selected"]
        roles = ["Principal"] if result["approvalRequired"] else []
        deadline = {"returns": 172800, "shopping": 3600, "dinner": 14400}[kind]
        payload = (
            dict(
                line=item["line"]["id"],
                quantity=1,
                reason="return",
                destinationRef=item["payment"]["id"],
            )
            if kind == "returns"
            else dict(
                guestAlias="guest", slot=item["slot"]["id"], partySize=4, relay="relay"
            )
            if kind == "dinner"
            else dict(
                deliveryToken="delivery-ref",
                paymentToken="payment-ref",
                quote=item["quote"]["id"],
                quantity=1,
            )
        )
        engine = dict(
            snapshot=snap,
            operation=result["operation"],
            decision=result["decision"],
            fingerprint=result["fingerprint"],
        )
    costs = dict(
        writes="1",
        contacts="1",
        disclosures="1",
        reads="3" if engine else "2",
        steps="4" if engine else "3",
    )
    limits: Data = dict(
        writes="1",
        contacts="1",
        disclosures="1",
        reads="10",
        steps="30",
    )
    if kind == "shopping":
        costs["spend"] = item["total"]
    if engine:
        # The policy sets these. The host only enforces them across workers.
        declared = policy_limits(compile(kind), closure(directory(kind))[0])
        limits = {m: declared[m] for m in costs}
    if kind in {"returns", "dinner"}:
        costs["liability"] = item["fee"]
        limits["liability"] = item["fee"]
    return dict(
        kind=kind,
        target=item.get("id", kind),
        candidate=item,
        payload=payload,
        engine=engine,
        roles=roles,
        deadline=deadline,
        principal="guest",
        agent="agent1",
        costs=costs,
        limits=limits,
        channel="primary",
        template="1",
        skill="1",
    )


@dataclass
class Lab:
    dep: Deployment
    endpoints: Endpoints
    admin: str

    def control(self, policy: Data) -> None:
        compose(policy)
        with store.connect(self.dep.url) as db, store.transaction(db):
            store.lock(db, "policy")
            db.execute(
                "INSERT INTO controls(version,body) SELECT coalesce(max(version),0)+1,%s FROM controls WHERE tenant=current_user",
                (Jsonb(policy),),
            )

    def publish(
        self,
        subject: str,
        kind: str = "dinner",
        amount: int = 0,
        *,
        business: str | None = None,
        seed: bool = True,
        alternate: bool = False,
        prepared: bytes | None = None,
        **changes: Any,
    ) -> Data:
        material = copy.deepcopy(
            template(self.dep.tenant, kind, amount, alternate, prepared)
        )
        claim = digest([self.dep.tenant, kind, business or subject])
        material.update(claims=[claim], **changes)
        with store.connect(self.dep.url) as db, store.transaction(db):
            store.lock(db, "subject:" + subject)
            db.execute(
                "INSERT INTO catalog(subject,version,item) SELECT %s,coalesce(max(version),0)+1,%s FROM catalog WHERE tenant=current_user AND subject=%s",
                (subject, Jsonb(material), subject),
            )
        if seed:
            self.endpoints.fixture.request(
                "seed",
                claim=claim,
                target=material["target"],
                item=material["candidate"],
            )
        return material

    def history(self) -> Data:
        return self.endpoints.fixture.request("history")


@contextmanager
def sandbox(count: int = 2) -> Iterator[list[Lab]]:
    tenants = [f"lab_{i}" for i in range(count)]
    with tempfile.TemporaryDirectory(prefix="yd-", dir="/tmp") as temp:
        root = Path(temp).resolve()
        with database(root) as admin, provider(root, tenants) as endpoints:
            migrate(admin)
            migrate(admin)
            labs = []
            for tenant in tenants:
                password = secrets.token_hex(24)
                with psycopg.connect(admin) as conn:
                    conn.execute(
                        sql.SQL(
                            "CREATE ROLE {} LOGIN PASSWORD {} IN ROLE yodel_runtime"
                        ).format(sql.Identifier(tenant), sql.Literal(password))
                    )
                url = make_conninfo(admin, user=tenant, password=password)
                expected = contracts()
                dep = Deployment(
                    url,
                    tenant,
                    secrets.token_bytes(32),
                    secrets.token_bytes(32),
                    secrets.token_bytes(32),
                    expected,
                    {k: attest(v, tenant) for k, v in expected.items()},
                    suppression(),
                )
                lab = Lab(dep, endpoints[tenant], admin)
                lab.control(defaults())
                with store.connect(url) as db, store.transaction(db):
                    for meter in METERS:
                        store.configure_budget(db, "tenant", meter, "1000000000")
                labs.append(lab)
            yield labs
