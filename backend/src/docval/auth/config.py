# SPDX-License-Identifier: Apache-2.0
"""Service IdP configuration: ONE active provider, chosen in the admin portal.

- Public data (issuer, audience/client ids, scope) → SSM parameter `/docval/{env}/auth/service`
  (JSON). The authorizer reads it at runtime, so changing the IdP needs no redeploy.
- The optional client secret (only for "Probar conexión") → Secrets Manager
  `docval/{env}/auth/service-client`. It is write-only: the API never returns it.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, field_validator

from docval.models import ApiModel

SCOPE_RE = r"^[A-Za-z0-9._:/-]{1,128}$"
_HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def _public_host(host: str) -> str:
    """A DNS host name (no IP literals, no localhost): the authorizer and the admin call it."""
    host = host.strip().lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("use a DNS host name, not an IP address")
    if not _HOST_RE.match(host) or host.endswith(".localhost") or host == "localhost":
        raise ValueError("invalid host name")
    return host


class CognitoProvider(ApiModel):
    """An EXISTING Cognito user pool (client credentials tokens: access token, no `aud`)."""

    provider: Literal["cognito"] = "cognito"
    user_pool_id: str = Field(pattern=r"^[a-z]{2}(-[a-z]+)+-\d_[A-Za-z0-9]{1,55}$")
    allowed_client_ids: list[str] = Field(min_length=1, max_length=20)
    required_scope: str = Field(pattern=SCOPE_RE)
    # Domain of the pool's token endpoint, only to test the connection (e.g. x.auth.<region>...)
    token_domain: str | None = None

    _token_domain = field_validator("token_domain")(
        lambda v: None if v is None else _public_host(v)
    )

    @field_validator("allowed_client_ids")
    @classmethod
    def _ids(cls, ids: list[str]) -> list[str]:
        if any(not re.match(r"^[A-Za-z0-9]{1,128}$", i) for i in ids):
            raise ValueError("invalid app client id")
        return ids

    @property
    def region(self) -> str:
        return self.user_pool_id.split("_", 1)[0]

    @property
    def issuer(self) -> str:
        return f"https://cognito-idp.{self.region}.amazonaws.com/{self.user_pool_id}"

    @property
    def jwks_url(self) -> str:
        return f"{self.issuer}/.well-known/jwks.json"

    @property
    def token_url(self) -> str | None:
        return f"https://{self.token_domain}/oauth2/token" if self.token_domain else None


class Auth0Provider(ApiModel):
    """An Auth0 tenant (client credentials tokens: `aud` = the API identifier)."""

    provider: Literal["auth0"] = "auth0"
    domain: str  # tenant domain, e.g. my-tenant.us.auth0.com (or a custom domain)
    audience: str = Field(min_length=1, max_length=256)
    required_scope: str = Field(pattern=SCOPE_RE)

    # Optional allowlist of the token's `azp`/`client_id`; None = any app of the tenant
    allowed_client_ids: list[str] | None = Field(default=None, min_length=1, max_length=20)
    _domain = field_validator("domain")(lambda v: _public_host(v))

    @field_validator("allowed_client_ids")
    @classmethod
    def _ids(cls, ids: list[str] | None) -> list[str] | None:
        if ids is not None and any(not re.match(r"^[A-Za-z0-9]{1,128}$", i) for i in ids):
            raise ValueError("invalid app client id")
        return ids

    @property
    def issuer(self) -> str:
        return f"https://{self.domain}/"

    @property
    def jwks_url(self) -> str:
        return f"https://{self.domain}/.well-known/jwks.json"

    @property
    def token_url(self) -> str:
        return f"https://{self.domain}/oauth/token"


ServiceAuthConfig = Annotated[CognitoProvider | Auth0Provider, Field(discriminator="provider")]
_ADAPTER: TypeAdapter[Any] = TypeAdapter(ServiceAuthConfig)


def parse_config(raw: str | dict) -> CognitoProvider | Auth0Provider:
    data = json.loads(raw) if isinstance(raw, str) else raw
    return _ADAPTER.validate_python(data)


def dump_config(config: CognitoProvider | Auth0Provider) -> str:
    return config.model_dump_json(by_alias=True, exclude_none=True)


def _env_list(name: str) -> list[str]:
    try:
        value = json.loads(os.environ.get(name) or "[]")
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def allowed_issuers() -> list[str]:
    """Deployer allowlist (env AUTH_ALLOWED_ISSUERS, JSON list). Empty = any valid issuer."""
    return _env_list("AUTH_ALLOWED_ISSUERS")


def allowed_token_hosts() -> list[str]:
    """Deployer allowlist of extra Cognito token hosts (env AUTH_ALLOWED_TOKEN_HOSTS)."""
    return _env_list("AUTH_ALLOWED_TOKEN_HOSTS")


def issuer_allowed(issuer: str) -> bool:
    allowed = allowed_issuers()
    return not allowed or issuer.rstrip("/") in {a.rstrip("/") for a in allowed}


def check_allowed(config: CognitoProvider | Auth0Provider) -> None:
    """Raises ValueError("issuerNotAllowed" | "tokenHostNotAllowed"): the message is a field key."""
    if not issuer_allowed(config.issuer):
        raise ValueError("issuerNotAllowed")
    if isinstance(config, CognitoProvider) and config.token_domain:
        own = rf"^[a-z0-9-]+\.auth(-fips)?\.{re.escape(config.region)}\.amazoncognito\.com$"
        hosts = {h.lower() for h in allowed_token_hosts()}
        if not re.match(own, config.token_domain) and config.token_domain not in hosts:
            raise ValueError("tokenHostNotAllowed")


class ClientSecret(ApiModel):
    """Write-only credentials of a test client (client credentials flow)."""

    client_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    client_secret: str = Field(min_length=1, max_length=512)
