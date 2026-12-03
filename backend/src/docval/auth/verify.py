# SPDX-License-Identifier: Apache-2.0
"""JWT verification of the service tokens (shared by the authorizer and "Probar conexión").

Both providers: RS256 signature against the issuer's JWKS, `iss`, `exp` (and `iat`), and the
required scope. Then:
- cognito: `token_use=access` and `client_id` in the allowlist (Cognito access tokens have no aud);
- auth0: `aud` contains the configured audience, and `azp`/`client_id` is in `allowed_client_ids`
  when that optional allowlist is set.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

import jwt

from docval.auth.config import Auth0Provider, CognitoProvider
from docval.httpsonly import open_https

LOG = logging.getLogger(__name__)
LEEWAY_SECONDS = 30


class InvalidToken(Exception):
    """Generic on purpose: the reason goes to the logs, never to the caller."""


@dataclass(frozen=True)
class Principal:
    client_id: str
    sub: str


JWKS_TTL_SECONDS = 3600  # a cached key set is fresh for 1 hour
JWKS_STALE_SECONDS = 86400  # if the IdP is down, the last good copy is served up to 24 hours
JWKS_REFETCH_SECONDS = 300  # at most one fetch per 5 minutes per URL (unknown kids, failures)
JWKS_MAX_BYTES = 1024 * 1024


def fetch_jwks(url: str) -> dict:
    if not url.startswith("https://"):
        raise ValueError("JWKS URL must be https")
    request = urllib.request.Request(url, headers={"Accept": "application/json"})  # noqa: S310
    with open_https(request, timeout=5) as resp:
        return json.loads(resp.read(JWKS_MAX_BYTES))


@dataclass
class _Entry:
    keys: jwt.PyJWKSet | None = None
    fetched_at: float = 0.0  # last successful fetch
    attempted_at: float | None = None  # last attempt (successful or not)


class JwksCache:
    """JWKS per URL: 1 h fresh, 24 h stale on outage, one refetch per 5 min (unknown kid or error).
    A cold cache with a failing IdP raises InvalidToken (fail closed)."""

    def __init__(
        self,
        fetch: Callable[[str], dict] = fetch_jwks,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.fetch, self.clock = fetch, clock
        self._entries: dict[str, _Entry] = {}

    def clear(self) -> None:
        self._entries.clear()

    def _refresh(self, url: str, entry: _Entry) -> None:
        now = self.clock()
        entry.attempted_at = now
        try:
            entry.keys = jwt.PyJWKSet.from_dict(self.fetch(url))
            entry.fetched_at = now
        except Exception as exc:  # any failure keeps the last good copy, if any
            LOG.warning("jwks refresh failed: %s", type(exc).__name__)

    def _may_fetch(self, entry: _Entry) -> bool:
        return (
            entry.attempted_at is None or self.clock() - entry.attempted_at >= JWKS_REFETCH_SECONDS
        )

    def key_for(self, url: str, kid: str) -> jwt.PyJWK:
        entry = self._entries.setdefault(url, _Entry())
        age = self.clock() - entry.fetched_at
        if (entry.keys is None or age >= JWKS_TTL_SECONDS) and self._may_fetch(entry):
            self._refresh(url, entry)
        if entry.keys is None or self.clock() - entry.fetched_at >= JWKS_STALE_SECONDS:
            raise InvalidToken("JWKS unavailable")
        for key in entry.keys.keys:
            if key.key_id == kid:
                return key
        if self._may_fetch(entry):  # rotated key: one refetch per window, however many tokens
            self._refresh(url, entry)
            for key in entry.keys.keys:
                if key.key_id == kid:
                    return key
        raise InvalidToken("unknown kid")


JWKS = JwksCache()


def _signing_key(token: str, url: str) -> jwt.PyJWK:
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
        raise InvalidToken("bad header")
    return JWKS.key_for(url, kid)


def _scopes(claims: dict) -> set[str]:
    scopes = set(str(claims.get("scope", "")).split())
    permissions = claims.get("permissions")  # Auth0 RBAC
    if isinstance(permissions, list):
        scopes |= {str(p) for p in permissions}
    return scopes


def verify_token(
    token: str,
    config: CognitoProvider | Auth0Provider,
    signing_key_for=None,
) -> Principal:
    """Returns the caller or raises InvalidToken. `signing_key_for(token)` is injectable (tests)."""
    try:
        key = signing_key_for(token) if signing_key_for else _signing_key(token, config.jwks_url)
        claims = jwt.decode(
            token,
            key.key if hasattr(key, "key") else key,
            algorithms=["RS256"],
            issuer=config.issuer,
            audience=config.audience if isinstance(config, Auth0Provider) else None,
            leeway=LEEWAY_SECONDS,
            options={
                "require": ["exp", "iat", "iss", "sub"],
                "verify_aud": isinstance(config, Auth0Provider),
            },
        )
    except (jwt.PyJWTError, ValueError) as exc:
        raise InvalidToken(type(exc).__name__) from exc
    if config.required_scope not in _scopes(claims):
        raise InvalidToken("missing scope")
    if isinstance(config, CognitoProvider):
        if claims.get("token_use") != "access":
            raise InvalidToken("not an access token")
        client_id = str(claims.get("client_id", ""))
        if client_id not in config.allowed_client_ids:
            raise InvalidToken("client not allowed")
    else:
        if config.allowed_client_ids is not None:
            caller = str(claims.get("azp") or claims.get("client_id") or "")
            if caller not in config.allowed_client_ids:
                raise InvalidToken("client not allowed")
        client_id = str(claims.get("azp") or claims.get("client_id") or claims["sub"])
    return Principal(client_id=client_id, sub=str(claims["sub"]))
