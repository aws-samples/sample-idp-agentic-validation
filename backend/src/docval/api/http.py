# SPDX-License-Identifier: Apache-2.0
"""HTTP plumbing shared by the service and admin Lambdas (API Gateway REST, proxy payload 1.0).

Authentication happens BEFORE these Lambdas, in API Gateway:
- service routes: the OIDC Lambda authorizer puts `clientId` / `sub` in the authorizer context;
- admin routes: the Cognito authorizer puts the token claims in `authorizer.claims`.
Here only authorization is applied (ownership, admin group). No identity → 401 (defense in depth).
"""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Any

from pydantic import ValidationError

from docval.messages import t

ID_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"
ID_RE = re.compile(ID_PATTERN)
MAX_ERROR_DETAILS = 50
FIELD_ERRORS = {
    "missing",
    "extra_forbidden",
    "string_too_long",
    "string_pattern_mismatch",
    "too_short",
    "too_long",
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, details: list[dict] | None = None) -> None:
        super().__init__(code)
        self.status, self.code, self.details = status, code, details or []


def response(status: int, body: Any) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"},
        "body": json.dumps(body, ensure_ascii=False),
    }


def error(err: ApiError) -> dict:
    body: dict[str, Any] = {"code": err.code, "message": t(f"error.{err.code}")}
    if err.details:  # bounded: a body with thousands of extra fields does not amplify the reply
        body["details"] = err.details[:MAX_ERROR_DETAILS]
    return response(err.status, {"error": body})


def detail(field: str, key: str) -> dict:
    return {"field": field, "message": t(f"field.{key}")}


def route_key(event: dict) -> str:
    return event.get("routeKey") or f"{event.get('httpMethod', '')} {event.get('resource', '')}"


def authorizer(event: dict) -> dict:
    return (event.get("requestContext") or {}).get("authorizer") or {}


def service_caller(event: dict) -> str:
    """Owner of the service requests: the client application validated by the OIDC authorizer."""
    ctx = authorizer(event)
    owner = ctx.get("clientId") or ctx.get("sub")
    if not owner:
        raise ApiError(401, "UNAUTHORIZED")
    return f"app:{owner}"


def admin_claims(event: dict) -> dict:
    claims = authorizer(event).get("claims") or {}
    if not claims.get("sub"):
        raise ApiError(401, "UNAUTHORIZED")
    return claims


def require_admin(event: dict) -> str:
    """The Cognito authorizer proved who the caller is; the `admins` group grants the action."""
    claims = admin_claims(event)
    raw = claims.get("cognito:groups") or ""
    groups = raw if isinstance(raw, list) else re.split(r"[,\s\[\]]+", str(raw))
    if os.environ.get("ADMIN_GROUP", "admins") not in groups:
        raise ApiError(403, "FORBIDDEN")
    return f"admin:{claims['sub']}"


def path_id(event: dict, name: str) -> str:
    value = (event.get("pathParameters") or {}).get(name, "")
    if not ID_RE.match(value):
        raise ApiError(400, "VALIDATION_ERROR", [detail(name, "string_pattern_mismatch")])
    return value


def query(event: dict, name: str) -> str | None:
    return (event.get("queryStringParameters") or {}).get(name)


def body(event: dict, model):
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        return model.model_validate(json.loads(raw or "null"))
    except json.JSONDecodeError as exc:
        raise ApiError(400, "VALIDATION_ERROR", [detail("body", "invalidJson")]) from exc
    except ValidationError as exc:
        details = [
            detail(
                ".".join(str(p) for p in e["loc"]) or "body",
                e["type"] if e["type"] in FIELD_ERRORS else "invalid",
            )
            for e in exc.errors()
        ]
        raise ApiError(400, "VALIDATION_ERROR", details) from exc


def _allowed_origins() -> list[str]:
    try:
        origins = json.loads(os.environ.get("CORS_ALLOWED_ORIGINS") or "[]")
    except json.JSONDecodeError:
        return []
    return [o for o in origins if isinstance(o, str)]


def add_cors(resp: dict[str, Any], event: dict) -> dict[str, Any]:
    """Adds `Access-Control-Allow-Origin` only if the request `Origin` is allowed."""
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    origin = headers.get("origin")
    if origin and origin in _allowed_origins():
        resp["headers"] = {
            **resp.get("headers", {}),
            "Access-Control-Allow-Origin": origin,
            "Vary": "Origin",
        }
    return resp
