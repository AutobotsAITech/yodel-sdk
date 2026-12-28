"""Exercise the actual TLS socket, hostname checks and bearer token rotation."""

from datetime import timedelta
from email.utils import format_datetime
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import ssl
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from yodel import canonical
from yodel.hosted import Endpoint, _Client, _retry_delay
from yodel.policy import stamp
from yodel.runner import utcnow


class Transport(unittest.TestCase):
    def test_tls_and_token_rotation(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cert, key = folder / "cert.pem", folder / "key.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                key,
                "-out",
                cert,
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=DNS:localhost",
            ],
            check=True,
            capture_output=True,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        trust = ssl.create_default_context(cafile=str(cert))
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, self.headers["Authorization"]))
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(canonical(dict(tenant="a", account="b", revision="c")))

            def log_message(self, *args):
                pass

        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Handler))
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def local(host, timeout):
            return HTTPSConnection(
                host, server.server_port, timeout=timeout, context=trust
            )

        tokens = iter(["first", "second", "untrusted"])
        with patch("yodel.hosted.HTTPSConnection", local):
            client = _Client(
                Endpoint("a", "b", "localhost", "Order", "c"), tokens.__next__
            )
            client.request("facts", body={})
            client.request("facts", body={})
            wrong = _Client(
                Endpoint("a", "b", "127.0.0.1", "Order", "c"), tokens.__next__
            )
            with self.assertRaises(ssl.SSLCertVerificationError):
                wrong.request("facts", body={})
        self.assertEqual(
            seen, [("/v1/facts", "Bearer first"), ("/v1/facts", "Bearer second")]
        )

    def test_deadline_is_checked_after_token_lookup(self):
        ep = Endpoint("a", "b", "example.invalid", "Order", "c", writes=True)
        now = utcnow()
        with (
            patch("yodel.hosted.utcnow", return_value=now + timedelta(minutes=2)),
            patch("yodel.hosted.HTTPSConnection") as connection,
        ):
            client = _Client(ep, lambda: "rotated")
            with self.assertRaisesRegex(ValueError, "EXPIRED"):
                client.request(
                    "operations",
                    body={},
                    headers={"X-Deadline": stamp(now + timedelta(minutes=1))},
                )
            connection.assert_not_called()

    def test_retry_after_http_date_and_fallback(self):
        when = utcnow().replace(microsecond=0)
        with patch("yodel.hosted.time.time", return_value=when.timestamp()):
            self.assertEqual(
                _retry_delay(
                    format_datetime(when + timedelta(seconds=75), usegmt=True)
                ),
                75,
            )
        self.assertEqual(_retry_delay("unknown"), 60)
