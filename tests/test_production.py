"""Exercise trusted boundaries without real provider or directory credentials."""

from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from unittest import TestCase
from unittest.mock import patch
import time
import yodel as y
from yodel.connectors import Connector, qualify_test_account
from yodel.hosted import Endpoint, IdempotencyConflict
from yodel.identity import Introspection, SecretFile
from yodel.policy import stamp
from yodel.qualification import Registry
from yodel.runner import utcnow


class Boundaries(TestCase):
    def test_rotation_and_introspection(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "token"
            read = SecretFile(path)
            auth = Introspection(
                "https://login.example/introspect", "issuer", "worker", "acme", read
            )
            claims = dict(
                iss="issuer",
                aud=["worker"],
                sub="ana",
                tenant="acme",
                exp=int(time.time()) + 50,
                active=True,
            )
            with patch("yodel.identity.HTTPSConnection") as make:
                conn = make.return_value
                reply = conn.getresponse.return_value
                reply.status = 200
                reply.read.return_value = y.canonical(claims)
                for value in ["first", "new"]:
                    path.write_text(value + "\n")
                    self.assertEqual(auth("session"), "ana")
                    self.assertEqual(
                        conn.request.call_args.args[3]["Authorization"],
                        "Bearer " + value,
                    )
                for bad in (
                    dict(active=1),
                    dict(iss="wrong"),
                    dict(tenant="b"),
                    dict(aud=["other"]),
                    dict(exp=0),
                    dict(nbf=claims["exp"]),
                    dict(sub=" "),
                ):
                    reply.read.return_value = y.canonical(claims | bad)
                    with self.assertRaises(PermissionError):
                        auth("session")
                self.assertTrue(conn.close.called)
                path.write_text("bad\nheader")
                with self.assertRaises(ValueError):
                    auth("session")

    def test_evidence_requires_pin_control_and_freshness(self):
        with TemporaryDirectory() as directory:
            check = Registry(Path(directory))
            pin = y.digest("deployment")
            gate = dict(property="recovery", verdict="EXTERNAL")
            self.assertFalse(check(pin, gate))
            root = Path(directory) / pin
            root.mkdir()
            path = root / (y.digest(gate) + ".json")
            now = utcnow()
            row = dict(
                pin=pin,
                control=y.digest(gate),
                report=y.digest("results"),
                issued=stamp(now),
                expires=stamp(now + timedelta(minutes=5)),
                passed=True,
            )
            path.write_bytes(y.canonical(row))
            self.assertTrue(check(pin, gate))
            for bad in (
                dict(passed=False),
                dict(report=""),
                dict(control=""),
                dict(pin=""),
                dict(expires=stamp(now)),
            ):
                path.write_bytes(y.canonical(row | bad))
                self.assertFalse(check(pin, gate))


class Merchant:
    def __init__(self, endpoint, token):
        self.endpoint = endpoint
        self.issued = {}
        self.effects = {}
        self.lock = Lock()
        self.duplicate = False
        self.skip_guard = False
        self.conflict = "reject"

    def request(self, path, *, body=None, headers=None):
        with self.lock:
            if path.startswith("operations/"):
                return self.issued[path.split("/")[1]]
            key = headers["Idempotency-Key"]
            if key in self.issued:
                if self.duplicate:
                    self.effects[key].append("second")
                prior = self.issued[key]
                if prior["payloadDigest"] != y.digest(body):
                    if self.conflict == "accept":
                        return prior | dict(status="accepted")
                    if self.conflict == "timeout":
                        raise TimeoutError
                    raise IdempotencyConflict
                raise ConnectionError
            excluded = not self.skip_guard and headers["If-Match"] == '"0"'
            self.effects[key] = [] if excluded else ["first"]
            self.issued[key] = dict(
                tenant=self.endpoint.tenant,
                account=self.endpoint.account,
                revision=self.endpoint.revision,
                operation=key,
                action=self.endpoint.action,
                issuer="shop",
                payloadDigest=y.digest(body),
                final=True,
                complete=True,
                effects=list(self.effects[key]),
                status="refused" if excluded else "completed",
                excluded=excluded,
                receipt=None if excluded else dict(operation=key),
            )
            raise TimeoutError  # Lost acknowledgment for the first effect.


class Qualification(TestCase):
    def qualify(self, **fault):
        ep = Endpoint("test", "lab", "shop.invalid", "test.Buy", "r1", True)
        merchant = Merchant(ep, None)
        for field, value in fault.items():
            setattr(merchant, field, value)
        return qualify_test_account(
            Connector(ep, lambda: "token", lambda *_: merchant),
            operation="new",
            payload=dict(total="1"),
            changed=dict(total="2"),
            headers={"X-Deadline": "2099-01-01T00:00:00.000Z", "If-Match": '"1"'},
            stale_headers={"X-Deadline": "2099-01-01T00:00:00.000Z", "If-Match": '"0"'},
            effects=lambda key: merchant.effects.get(key, [])[:],
            issuer="shop",
        )

    def test_concurrency_and_lost_response(self):
        self.assertIn("proof", self.qualify())

    def test_lying_provider_fails(self):
        for fault in (dict(duplicate=True), dict(skip_guard=True)):
            with self.assertRaisesRegex(ValueError, "QUALIFICATION"):
                self.qualify(**fault)

    def test_key_reuse_requires_explicit_conflict(self):
        for outcome in ("accept", "timeout"):
            with (
                self.subTest(outcome=outcome),
                self.assertRaisesRegex(ValueError, "QUALIFICATION_KEY_REUSE"),
            ):
                self.qualify(conflict=outcome)
