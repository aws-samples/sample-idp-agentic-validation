# SPDX-License-Identifier: Apache-2.0
"""Smoke test of the deployed API (read-only except the 200 check, which only lists types).

    uv run --all-packages python scripts/smoke_api.py dev [--anon-only]

1. Anonymous denial: EVERY route (service and admin) must answer 401 without a token, and 401
   with a garbage token. A 200 here means stop and fix before anything else.
2. If the test client secret is configured (portal → API authentication), it gets a token from the
   provider and checks GET /document-types → 200 (the authorizer accepts the configured IdP).
"""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request

from stack_outputs import outputs, session_for

from docval.api.admin import ROUTES as ADMIN_ROUTES
from docval.api.admin import _request_token
from docval.api.service import ROUTES as SERVICE_ROUTES
from docval.auth import ClientSecret, parse_config
from docval.httpsonly import open_https
from docval_infra.config import load_config


def call(method: str, url: str, token: str | None = None) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = b"{}" if method in ("PUT", "POST") else None
    if body:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)  # noqa: S310
    try:
        with open_https(req, timeout=15) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "SMOKE-1", path)


def main(argv: list[str]) -> int:
    cfg = load_config(argv[0] if argv else "dev")
    anon_only = "--anon-only" in argv
    session = session_for(cfg)
    base = outputs(session, cfg.resource_name("api"))["ApiUrl"].rstrip("/")
    failures = []
    for route in [*SERVICE_ROUTES, *ADMIN_ROUTES]:
        method, path = route.split(" ", 1)
        url = f"{base}{concrete(path)}"
        for token in (None, "not-a-jwt"):
            status = call(method, url, token)
            if status != 401:
                failures.append(f"{route} token={token!r}: {status} (expected 401)")
    print(
        f"anonymous denial: {len(SERVICE_ROUTES) + len(ADMIN_ROUTES)} routes, "
        f"{len(failures)} failures"
    )
    for f in failures:
        print(f"  FAIL {f}")
    if failures:
        return 1
    if anon_only:
        return 0
    ssm, secrets = session.client("ssm"), session.client("secretsmanager")
    try:
        config = parse_config(ssm.get_parameter(Name=cfg.auth_parameter)["Parameter"]["Value"])
        raw = json.loads(secrets.get_secret_value(SecretId=cfg.auth_secret_name)["SecretString"])
        secret = ClientSecret.model_validate(raw)
    except Exception:
        print("skip: no service IdP or test client configured in the portal")
        return 0
    token = _request_token(config, secret)
    status = call("GET", f"{base}/document-types", token)
    print(f"GET /document-types with a {config.provider} token: {status}")
    return 0 if status == 200 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
