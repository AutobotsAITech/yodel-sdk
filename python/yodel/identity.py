"""Server-side authentication. Authorization and grants use a current directory."""

from collections.abc import Callable
from dataclasses import dataclass, field
from http.client import HTTPSConnection
from pathlib import Path
import re
import time
from urllib.parse import urlencode, urlsplit

from . import decode


@dataclass(frozen=True)
class SecretFile:
    """Read a mounted secret on each use, including after an atomic rotation."""

    path: Path = field(repr=False)

    def __call__(self) -> str:
        value = self.path.read_text(encoding="ascii").rstrip("\r\n")
        if not re.fullmatch(r"[!-~]{1,8192}", value):
            raise ValueError("SECRET_FORMAT")
        return value


@dataclass(frozen=True)
class Introspection:
    """RFC 7662 over HTTPS. Require issuer, audience, expiry and tenant claims."""

    url: str
    issuer: str
    audience: str
    tenant: str
    credential: Callable[[], str] = field(repr=False)

    def __call__(self, session: object) -> str:
        url = urlsplit(self.url)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.port not in (443, None)
            or url.query
            or url.fragment
            or not all((self.issuer, self.audience, self.tenant))
        ):
            raise ValueError("INTROSPECTION_CONFIG")
        if type(session) is not str or not re.fullmatch(r"[!-~]{1,8192}", session):
            raise PermissionError("AUTHENTICATION")
        connection = HTTPSConnection(url.hostname, timeout=5)
        try:
            connection.request(
                "POST",
                url.path or "/",
                urlencode({"token": session}),
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Authorization": "Bearer " + self.credential(),
                },
            )
            response = connection.getresponse()
            body = response.read(65537)
            if response.status != 200 or len(body) > 65536:
                raise PermissionError("AUTHENTICATION")
            claims = decode(body)
        finally:
            connection.close()
        if not isinstance(claims, dict):
            raise PermissionError("AUTHENTICATION")
        aud = claims.get("aud")
        sub = claims.get("sub")
        if (
            claims.get("active") is True
            and claims.get("iss") == self.issuer
            and claims.get("tenant") == self.tenant
            and type(claims.get("exp")) is int
            and type(claims.get("nbf", 0)) is int
            and claims.get("nbf", 0) <= time.time() < claims["exp"]
            and (
                aud == self.audience or (isinstance(aud, list) and self.audience in aud)
            )
            and isinstance(sub, str)
            and sub
            and sub == sub.strip()
        ):
            return sub
        raise PermissionError("AUTHENTICATION")
