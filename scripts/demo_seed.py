# SPDX-License-Identifier: Apache-2.0
"""Prepares an environment for the curl demo: catalog + samples + Knowledge Base ingestion.

    uv run --all-packages python scripts/demo_seed.py dev      (or `make demo-seed ENV=dev`)

It runs the SAME admin code the portal uses, invoking the admin Lambda directly with your AWS
credentials (lambda:InvokeFunction on <prefix>-admin is the authorization here; the event carries
the identity `demo-seed` in the `admins` group). Repeatable: types and samples are overwritten.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

from stack_outputs import session_for

from docval.catalog import load_catalog_file
from docval.httpsonly import open_https
from docval_infra.config import load_config

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "examples" / "curl-demo" / "files" / "samples"
CATALOG = ROOT / "examples" / "catalog" / "sample_catalog.yaml"
KB_TIMEOUT_SECONDS = 600


class Admin:
    def __init__(self, session, function: str, group: str) -> None:
        self.client = session.client("lambda")
        self.function = function
        self.claims = {"sub": "demo-seed", "cognito:groups": group}

    def call(self, method: str, resource: str, path: dict | None = None, body=None) -> dict:
        event = {
            "httpMethod": method,
            "resource": resource,
            "pathParameters": path or {},
            "queryStringParameters": None,
            "body": json.dumps(body) if body is not None else None,
            "requestContext": {"authorizer": {"claims": self.claims}},
            "headers": {},
        }
        resp = self.client.invoke(FunctionName=self.function, Payload=json.dumps(event).encode())
        out = json.loads(resp["Payload"].read())
        if "FunctionError" in resp or out.get("statusCode", 500) >= 400:
            raise SystemExit(f"ERROR {method} {resource}: {out}")
        return json.loads(out["body"])


def put_file(upload: dict, path: Path) -> None:
    req = urllib.request.Request(  # noqa: S310 - presigned https URL from the API
        upload["url"],
        data=path.read_bytes(),
        method="PUT",
        headers=upload["headers"],
    )
    with open_https(req, timeout=60) as resp:
        if resp.status >= 300:
            raise SystemExit(f"ERROR uploading {path.name}: {resp.status}")


def main(argv: list[str]) -> int:
    cfg = load_config(argv[0] if argv else "dev")
    if not FILES.is_dir():
        raise SystemExit("ERROR: run `make demo-files` first")
    admin = Admin(session_for(cfg), cfg.resource_name("admin"), cfg.admin.group)
    types = sorted(load_catalog_file(CATALOG).types, key=lambda t: bool(t.accepted_alternatives))
    for t in types:  # alternatives last: they must exist first
        admin.call(
            "PUT",
            "/admin/document-types/{typeId}",
            {"typeId": t.id},
            t.model_dump(mode="json", by_alias=True),
        )
    print(f"OK catalog: {', '.join(t.id for t in types)}")

    for type_dir in sorted(p for p in FILES.iterdir() if p.is_dir()):
        files = sorted(type_dir.glob("*/*.pdf"))
        body = {
            "files": [
                {"name": f.name, "kind": f.parent.name, "size": f.stat().st_size} for f in files
            ]
        }
        uploads = admin.call(
            "POST", "/admin/document-types/{typeId}/samples", {"typeId": type_dir.name}, body
        )["files"]
        for f, up in zip(files, uploads, strict=True):
            put_file(up["upload"], f)
        result = admin.call(
            "POST", "/admin/document-types/{typeId}/samples/commit", {"typeId": type_dir.name}
        )
        print(
            f"OK samples {type_dir.name}: {result['samples']} file(s), "
            f"fingerprints={result['fingerprints']} failures={result['failures']} "
            f"ingestion={result['ingestion']}"
        )

    print("... waiting for the Knowledge Base ingestion")
    deadline = time.monotonic() + KB_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        status = admin.call("GET", "/admin/knowledge-base/status")
        if not status["enabled"]:
            print("OK Knowledge Base disabled in this environment")
            break
        running = [j for j in status["jobs"] if j["status"] in ("STARTING", "IN_PROGRESS")]
        if not running and not status["pendingSync"]:
            last = status["jobs"][0] if status["jobs"] else {}
            print(f"OK Knowledge Base: last job {last.get('status')} {last.get('statistics', {})}")
            break
        time.sleep(10)
    else:
        print("WARNING: the ingestion is still running; the demo works anyway (catalog fallback)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
