"""Pure checks shared by reservation, admission and handoff in the synthetic host."""

from dataclasses import dataclass
import hmac
import re
from decimal import Decimal
from typing import Any
from yodel import Data, canonical, digest

# PKCS#8, PKCS#1 (RSA, EC, DSA), OpenSSH and encrypted PEM private key headers.
PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")

SCOPES = (
    "platform",
    "organization",
    "tenant",
    "principal",
    "delegation",
    "objective",
    "action",
)
PROFILES = {
    "ReadOnly",
    "Transactional",
    "SingleAttempt",
    "Idempotent",
    "Reconcilable",
    "Simulation",
}
STOPS = {
    "global",
    "tenant",
    "skill",
    "provider",
    "paused",
    "consent",
    "entitlement",
    "lease",
    "subscription",
    "merge",
}
METERS = {
    "reads",
    "steps",
    "writes",
    "contacts",
    "disclosures",
    "spend",
    "liability",
    "inference",
    "tokens",
}


class Refused(ValueError):
    """Stable local refusal. No transport may follow."""


def require(condition: Any, code: str) -> None:
    if not condition:
        raise Refused(code)


def identifier(value: Any) -> str:
    require(
        type(value) is str and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value),
        "IDENTIFIER",
    )
    return value


def amount(value: str) -> Decimal:
    require(
        type(value) is str
        and re.fullmatch(r"(0|[1-9][0-9]{0,17})(\.[0-9]{1,18})?", value),
        "AMOUNT",
    )
    return Decimal(value)


def sign(key: bytes, body: Data) -> str:
    return hmac.digest(key, canonical(body), "sha256").hex()


def envelope(key: bytes, body: Data) -> Data:
    return dict(body=body, signature=sign(key, body))


def authentic(key: bytes, packet: Data) -> Data:
    require(
        type(packet) is dict
        and set(packet) == {"body", "signature"}
        and type(packet["body"]) is dict
        and type(packet["signature"]) is str
        and packet["signature"].isascii()
        and hmac.compare_digest(sign(key, packet["body"]), packet["signature"]),
        "AUTHENTICATION",
    )
    return packet["body"]


def authenticate(
    key: bytes, token: Data, tenant: str, permission: str, now: int
) -> Data:
    a = authentic(key, token)
    require(
        set(a)
        == set(
            "tenant principal agent actor issuer audience expires principalRights agentRights role".split()
        ),
        "IDENTITY",
    )
    for field in ("principal", "agent", "actor", "role"):
        identifier(a[field])
    require(
        a["issuer"] == "sandbox"
        and a["audience"] == "yodel"
        and a["tenant"] == tenant
        and a["principal"] != a["agent"]
        and type(a["expires"]) is int
        and now < a["expires"],
        "IDENTITY",
    )
    for k in ("principalRights", "agentRights"):
        require(type(a[k]) is list and permission in a[k], "ENTITLEMENT")
    return a


def defaults() -> Data:
    return dict(
        scopes={
            s: dict(
                grants=[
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
                ],
                deny=[],
                roles=[],
                caps={},
            )
            for s in SCOPES
        },
        stops=[],
        generation=1,
        attestedUntil=86400,
        leaseUntil=86400,
        guard=True,
    )


@dataclass(frozen=True)
class Effective:
    grants: frozenset[str]
    deny: frozenset[str]
    roles: frozenset[str]
    caps: dict[str, tuple[Decimal, str]]
    errors: tuple[str, ...]

    def check(self, right: str) -> None:
        require(not self.errors, "BLOCKED " + ",".join(self.errors))
        require(right in self.grants and right not in self.deny, "DENY " + right)


def compose(policy: Data) -> Effective:
    grants: set[str] | None = None
    deny: set[str] = set()
    roles: set[str] = set()
    errors = []
    caps: dict[str, tuple[Decimal, str]] = {}
    require(
        type(policy) is dict
        and set(policy) == set(defaults())
        and type(policy["scopes"]) is dict
        and not set(policy["scopes"]) - set(SCOPES),
        "POLICY",
    )
    require(
        type(policy["stops"]) is list
        and all(type(k) is str and k in STOPS for k in policy["stops"])
        and all(
            type(policy[k]) is int
            for k in ("generation", "leaseUntil", "attestedUntil")
        )
        and type(policy["guard"]) is bool,
        "POLICY",
    )
    for scope in SCOPES:
        layer = policy["scopes"].get(scope)
        if (
            type(layer) is not dict
            or set(layer) != {"grants", "deny", "roles", "caps"}
            or type(layer["caps"]) is not dict
            or any(
                type(layer[k]) is not list or any(type(v) is not str for v in layer[k])
                for k in ("grants", "deny", "roles")
            )
        ):
            errors.append(scope + ".MISSING")
            continue
        rights = set(layer["grants"])
        grants = rights if grants is None else grants & rights
        deny.update(layer["deny"])
        roles.update(identifier(v) for v in layer["roles"])
        for meter, value in layer["caps"].items():
            require(meter in METERS, "METER")
            limit = amount(value)
            if meter in caps and limit > caps[meter][0]:
                errors.append(scope + ".RELAXES." + caps[meter][1] + "." + meter)
            else:
                caps[meter] = (limit, scope)
    if set(policy["stops"]) & {"consent", "entitlement", "subscription"}:
        deny.update({"submit", "inspect", "approve", "reserve", "dispatch"})
    return Effective(
        frozenset(grants or ()), frozenset(deny), frozenset(roles), caps, tuple(errors)
    )


def guarantee(
    contract: Data, installed: Data, scope: str, now: int, until: int
) -> Data:
    required = ("profile", "implementation", "effect", "requires", "permittedFields")
    require(
        all(k in contract and installed.get(k) == contract[k] for k in required)
        and contract["profile"] in PROFILES,
        "MANIFEST",
    )
    require(
        installed.get("mode") == contract.get("mode") == "SIMULATION_ONLY",
        "ENVIRONMENT",
    )
    require(
        set(installed) <= set(contract) | {"proof"}
        and all(installed.get(k) == v for k, v in contract.items()),
        "MANIFEST",
    )
    proof = installed.get("proof", {})
    require(type(proof) is dict and set(proof) <= set(contract["requires"]), "MANIFEST")
    adapter = digest(contract)
    capabilities = []
    for capability in contract["requires"]:
        item = proof.get(capability, {})
        require(
            type(item) is dict and type(item.get("expires", 0)) is int, "ATTESTATION"
        )
        current = (
            item.get("adapter") == adapter
            and item.get("scope") == scope
            and item.get("environment") == "sandbox"
            and item.get("owner") == "synthetic-provider"
            and item.get("instant") == "acceptance"
            and item.get("fixture") == capability
            and item.get("evidence") == digest([scope, capability, adapter])
            and now < min(until, item.get("expires", 0))
        )
        capabilities.append(
            dict(
                capability=capability,
                scope=scope,
                adapter=adapter,
                environment="sandbox",
                owner=item.get("owner"),
                instant="acceptance",
                expiry=min(until, item.get("expires", 0)),
                fixture=item.get("fixture"),
                evidence=item.get("evidence"),
                valid=bool(current),
                failure="disable mutation and retain lookup",
            )
        )
    return dict(
        profile=contract["profile"],
        simulationOnly=True,
        eligibleForLiveChecks=bool(capabilities)
        and all(c["valid"] for c in capabilities),
        capabilities=capabilities,
        eligible=all(c["valid"] for c in capabilities),
    )


def next_attempt(
    profile: str,
    *,
    authorized: bool = False,
    same_key: bool = False,
    valid_through_arrival: bool = False,
    sender_excluded: bool = False,
    final_absence: bool = False,
) -> str:
    require(profile in PROFILES, "PROFILE")
    if profile == "Transactional":
        return "READ_RECEIPT"
    if profile == "ReadOnly":
        return "RECHECK_READ" if authorized else "RETAIN_COSTS"
    if profile == "Simulation":
        return "SANDBOX_ONLY"
    negative = sender_excluded and final_absence
    if authorized and (
        profile == "Reconcilable"
        and negative
        or profile == "Idempotent"
        and same_key
        and (valid_through_arrival or negative)
    ):
        return "NEW_ADMISSION_REQUIRED"
    return "RECONCILE_ONLY"


def retry_at(start_ms: int, now_ms: int, attempts: int) -> int | None:
    require(attempts in (1, 2, 3) and now_ms >= start_ms, "ATTEMPT")
    due = now_ms + (500 if attempts == 1 else 1000)
    return due if attempts < 3 and due < start_ms + 15000 else None
