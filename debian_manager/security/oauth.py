"""OAuth resource-server checks for an individually authorized Auth0 account."""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic
from typing import Literal

import httpx2
import jwt
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.routes import create_protected_resource_routes
from mcp.server.auth.settings import AuthSettings

from debian_manager.admin.policy import SCOPES, owner_binding

READ_SCOPE = "read:server"
ISSUER = re.compile(r"https://[a-z0-9][a-z0-9.-]*\.auth0\.com/")
RESOURCE = re.compile(r"https://api\.openai\.com/v1/mcp/tunnel_[a-zA-Z0-9_-]{8,150}")
CIMD = re.compile(r"https://chatgpt\.com/oauth/(?:[a-zA-Z0-9_-]+/)?client\.json")
AUTH0_CLIENT = re.compile(r"(?:tpc_)?[a-zA-Z0-9_-]{10,160}")
OWNER = re.compile(r"auth0\|[a-zA-Z0-9_-]{6,160}")
JWKS_LIMIT = 128 * 1024


@dataclass(frozen=True)
class OAuthConfig:
    issuer: str
    resource: str
    owner_subject: str
    auth0_client_id: str
    registration: Literal["manual", "cimd"] = "manual"
    cimd_url: str | None = None

    def __post_init__(self) -> None:
        for value, pattern in (
            (self.issuer, ISSUER), (self.resource, RESOURCE), (self.owner_subject, OWNER),
            (self.auth0_client_id, AUTH0_CLIENT),
        ):
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise ValueError("Configuración OAuth inválida")
        if self.registration == "manual" and self.cimd_url is None:
            return
        if self.registration == "cimd" and isinstance(self.cimd_url, str) and CIMD.fullmatch(self.cimd_url):
            return
        raise ValueError("El registro OAuth y la URL CIMD no coinciden.")

    @property
    def owner_key(self) -> str:
        return owner_binding(asdict(self))

    def matches_client(self, value: str) -> bool:
        return value == self.auth0_client_id or (self.registration == "cimd" and value == self.cimd_url)

    @classmethod
    def load(cls, path: Path, *, trusted_owner: int) -> OAuthConfig:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != trusted_owner or info.st_mode & 0o027:
                raise ValueError("Permisos de configuración OAuth inválidos")
            raw = stream.read(8193)
        if len(raw) > 8192:
            raise ValueError("Configuración OAuth demasiado grande")
        try:
            return cls(**json.loads(raw))
        except (TypeError, UnicodeError) as exc:
            raise ValueError("Configuración OAuth inválida") from exc

    async def check_discovery(self) -> None:
        """Validate the issuer's public capabilities before enabling it."""
        async with asyncio.timeout(8), httpx2.AsyncClient(
            trust_env=False, timeout=5, follow_redirects=False,
        ) as client:
            response = await client.get(self.issuer + ".well-known/openid-configuration")
            response.raise_for_status()
            document = response.json()
        expected = {
            "issuer": self.issuer,
            "authorization_endpoint": self.issuer + "authorize",
            "token_endpoint": self.issuer + "oauth/token",
            "jwks_uri": self.issuer + ".well-known/jwks.json",
        }
        if (
            not isinstance(document, dict) or any(document.get(k) != v for k, v in expected.items())
            or "S256" not in document.get("code_challenge_methods_supported", [])
            or (self.registration == "cimd" and document.get("client_id_metadata_document_supported") is not True)
        ):
            raise ValueError("Auth0 no anuncia el emisor o las capacidades OAuth esperadas")

    def settings(self) -> AuthSettings:
        return AuthSettings(
            issuer_url=self.issuer, resource_server_url=self.resource,
            required_scopes=[READ_SCOPE], validate_token_resource=True,
        )


class OwnerTokenVerifier:
    def __init__(self, config: OAuthConfig, *, transport: httpx2.AsyncBaseTransport | None = None):
        self.config = config
        self._transport = transport
        self._keys: dict[str, jwt.PyJWK] = {}
        self._expires = 0.0
        self._retry_at = 0.0
        self._lock = asyncio.Lock()

    async def _refresh(self) -> None:
        async with asyncio.timeout(5):
            async with httpx2.AsyncClient(
                transport=self._transport, trust_env=False, timeout=4, follow_redirects=False,
            ) as client:
                async with client.stream("GET", self.config.issuer + ".well-known/jwks.json") as response:
                    response.raise_for_status()
                    raw = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        raw.extend(chunk)
                        if len(raw) > JWKS_LIMIT:
                            raise ValueError("JWKS demasiado grande")
            records = json.loads(raw)["keys"]
            if not isinstance(records, list) or not 1 <= len(records) <= 30:
                raise ValueError("JWKS inválido")
            keys = {}
            for record in records:
                if (
                    isinstance(record, dict) and record.get("kty") == "RSA"
                    and record.get("use", "sig") == "sig" and record.get("alg", "RS256") == "RS256"
                ):
                    key = jwt.PyJWK.from_dict(record, algorithm="RS256")
                    if key.key_id and key.key_id in keys:
                        raise ValueError("JWKS tiene identificadores duplicados")
                    if key.key_id and key.key.key_size >= 2048:
                        keys[key.key_id] = key
            if not keys:
                raise ValueError("JWKS sin claves de firma válidas")
            self._keys = keys
            self._expires = monotonic() + 300

    async def _key(self, kid: str) -> jwt.PyJWK | None:
        if kid in self._keys and monotonic() < self._expires:
            return self._keys[kid]
        async with self._lock:
            now = monotonic()
            if kid in self._keys and now < self._expires:
                return self._keys[kid]
            if now >= self._retry_at:
                self._retry_at = now + 20
                try:
                    await self._refresh()
                except (TimeoutError, OSError, httpx2.HTTPError, jwt.PyJWTError, KeyError, TypeError, ValueError):
                    pass
            return self._keys.get(kid) if monotonic() < self._expires else None

    async def verify_token(self, token: str) -> AccessToken | None:
        if len(token) > 8192:
            return None
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or str(header.get("typ", "")).lower() not in (
                "at+jwt", "application/at+jwt",
            ):
                return None
            kid = header.get("kid")
            if not isinstance(kid, str) or not 1 <= len(kid) <= 160:
                return None
            key = await self._key(kid)
            if key is None:
                return None
            claims = jwt.decode(
                token, key.key, algorithms=["RS256"], issuer=self.config.issuer,
                audience=self.config.resource,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "client_id"]},
            )
            if claims["sub"] != self.config.owner_subject or not self.config.matches_client(claims["client_id"]):
                return None
            scope = claims.get("scope", "")
            if not isinstance(scope, str):
                return None
            return AccessToken(
                token=token, client_id=claims["client_id"], subject=claims["sub"],
                expires_at=claims["exp"], resource=self.config.resource, scopes=scope.split(),
            )
        except (jwt.PyJWTError, TypeError, ValueError, OverflowError):
            return None


def add_tunnel_metadata(app, config: OAuthConfig, *, admin_enabled: bool = False) -> None:
    settings = config.settings()
    # The tunnel probes the logical local MCP path. Both routes describe the same public resource.
    route, = create_protected_resource_routes(
        settings.resource_server_url, [settings.issuer_url],
        scopes_supported=[READ_SCOPE, *SCOPES.values()] if admin_enabled else [READ_SCOPE],
        resource_name="Debian Server Manager",
    )
    for index, current in enumerate(app.routes):
        if getattr(current, "path", None) == route.path:
            app.routes[index] = route
            break
    app.add_route("/.well-known/oauth-protected-resource/mcp", route.endpoint, methods=["GET", "OPTIONS"])
