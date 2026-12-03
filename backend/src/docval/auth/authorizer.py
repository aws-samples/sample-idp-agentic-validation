# SPDX-License-Identifier: Apache-2.0
"""OIDC Lambda authorizer (API Gateway REST, TOKEN type) for the service routes.

Fail-closed: no configuration, an unreadable configuration, a missing token or an invalid one →
"Unauthorized" (401). Only a verified token gets an Allow policy, with `clientId` and `sub` in the
context (the service Lambda uses them as the request owner).
The configuration is read from SSM at runtime with a 5-minute cache: changing the IdP in the
admin portal takes effect without a redeploy.
"""

from __future__ import annotations

import os
import time
from typing import Any

import boto3

from docval.auth.config import Auth0Provider, CognitoProvider, issuer_allowed, parse_config
from docval.auth.verify import InvalidToken, verify_token
from docval.handlers.common import BOTO, log, logger

LOG = logger("authorizer")
CONFIG_TTL_SECONDS = 300
_cache: dict[str, Any] = {"at": 0.0, "config": None}


def load_config(ssm: Any = None) -> CognitoProvider | Auth0Provider | None:
    now = time.monotonic()
    if _cache["config"] is not None and now - _cache["at"] < CONFIG_TTL_SECONDS:
        return _cache["config"]
    client = ssm or boto3.client("ssm", config=BOTO)
    try:
        raw = client.get_parameter(Name=os.environ["AUTH_CONFIG_PARAMETER"])["Parameter"]["Value"]
        config = parse_config(raw)
    except Exception as exc:  # not configured yet or invalid: nobody gets in
        log(LOG, "auth config unavailable", error=type(exc).__name__)
        return None
    if not issuer_allowed(config.issuer):  # deployer allowlist: SSM alone cannot widen trust
        log(LOG, "issuer not allowed", issuer=config.issuer)
        return None
    _cache.update(at=now, config=config)
    return config


def _api_arn(method_arn: str) -> str:
    """arn:...:api-id/stage/*/*: one policy valid for every service route (cacheable)."""
    parts = method_arn.split("/")
    return "/".join(parts[:2]) + "/*/*"


def policy(effect: str, resource: str, principal_id: str, context: dict | None = None) -> dict:
    out: dict[str, Any] = {
        "principalId": principal_id,
        "policyDocument": {
            "Version": "2012-10-17",
            "Statement": [{"Action": "execute-api:Invoke", "Effect": effect, "Resource": resource}],
        },
    }
    if context:
        out["context"] = context
    return out


def handler(event: dict, _context=None, *, signing_key_for=None) -> dict:
    token = str(event.get("authorizationToken") or "")
    scheme, _, value = token.partition(" ")
    if scheme.lower() != "bearer" or not value:
        raise Exception("Unauthorized")
    config = load_config()
    if config is None:
        raise Exception("Unauthorized")
    try:
        principal = verify_token(value, config, signing_key_for)
    except InvalidToken as exc:
        log(LOG, "denied", provider=config.provider, reason=str(exc))
        raise Exception("Unauthorized") from None
    log(LOG, "allowed", provider=config.provider, client_id=principal.client_id)
    return policy(
        "Allow",
        _api_arn(event["methodArn"]),
        principal.client_id,
        {"clientId": principal.client_id, "sub": principal.sub, "provider": config.provider},
    )
