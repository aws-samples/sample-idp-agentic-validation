# SPDX-License-Identifier: Apache-2.0
"""Builds the admin portal and publishes it with the runtime config of the deployed stacks.

    uv run --all-packages python scripts/deploy_portal.py dev     (or `make portal ENV=dev`)

Writes dist/config.json (API URL and Cognito ids, `useMocks: false`), uploads dist/ to the private
bucket (only CloudFront reads it) and invalidates the distribution.
"""

from __future__ import annotations

import json
import mimetypes
import os
import subprocess
import sys
import time
from pathlib import Path

from stack_outputs import outputs, session_for

from docval_infra.config import load_config

ROOT = Path(__file__).resolve().parents[1]
PORTAL = ROOT / "portal"
NPM_ENV = {**os.environ, "npm_config_registry": "https://registry.npmjs.org"}


def main(argv: list[str]) -> int:
    cfg = load_config(argv[0] if argv else "dev")
    session = session_for(cfg)
    api = outputs(session, cfg.resource_name("api"))
    portal = outputs(session, cfg.resource_name("portal"))
    subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=PORTAL, check=True, env=NPM_ENV)
    subprocess.run(["npm", "run", "build"], cwd=PORTAL, check=True, env=NPM_ENV)
    dist = PORTAL / "dist"
    (dist / "mockServiceWorker.js").unlink(missing_ok=True)  # mocks never run in a deployment
    (dist / "config.json").write_text(
        json.dumps(
            {
                "apiUrl": api["ApiUrl"],
                "useMocks": False,
                "cognito": {
                    "userPoolId": api["UserPoolId"],
                    "clientId": api["UserPoolClientId"],
                    "domain": api["CognitoDomain"],
                },
            },
            indent=2,
        )
    )
    s3 = session.client("s3")
    bucket = portal["PortalBucket"]
    for path in sorted(p for p in dist.rglob("*") if p.is_file()):
        key = path.relative_to(dist).as_posix()
        cache = (
            "no-cache"
            if key in ("index.html", "config.json")
            else "public, max-age=31536000, immutable"
        )
        s3.upload_file(
            str(path),
            bucket,
            key,
            ExtraArgs={
                "ContentType": mimetypes.guess_type(key)[0] or "application/octet-stream",
                "CacheControl": cache,
            },
        )
    session.client("cloudfront").create_invalidation(
        DistributionId=portal["DistributionId"],
        InvalidationBatch={
            "Paths": {"Quantity": 1, "Items": ["/*"]},
            "CallerReference": str(time.time()),
        },
    )
    print(f"Portal: {portal['PortalUrl']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
