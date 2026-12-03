# SPDX-License-Identifier: Apache-2.0
"""Read-only checks before a deploy: account guard, region, Node version and CDK bootstrap.

uv run --all-packages python scripts/preflight.py dev
"""

from __future__ import annotations

import subprocess
import sys

import boto3

from docval_infra.config import (
    ConfigError,
    assert_account,
    issuer_allowlist_finding,
    load_config,
)


def main(argv: list[str]) -> int:
    env = argv[0] if argv else "dev"
    try:
        cfg = load_config(env)
        session = boto3.Session(region_name=cfg.region)
        account = session.client("sts").get_caller_identity()["Account"]
        assert_account(cfg, account)
    except ConfigError as exc:
        print(f"FAIL {exc}")
        return 1
    print(f"OK   account {account} ({cfg.prefix}, {cfg.region})")
    finding = issuer_allowlist_finding(cfg)
    if finding:
        print(f"{finding[0]:<4} {finding[1]}")
        if finding[0] == "FAIL":
            return 1
    node = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip()
    major = int(node.lstrip("v").split(".")[0] or 0) if node else 0
    if major not in (22, 24):
        print(f"FAIL Node {node or 'not found'}: CDK needs Node 22 or 24 LTS")
        return 1
    print(f"OK   Node {node}")
    try:
        version = session.client("ssm").get_parameter(Name="/cdk-bootstrap/hnb659fds/version")
        print(f"OK   CDK bootstrap v{version['Parameter']['Value']}")
    except Exception:
        print(
            "FAIL the account/region is not bootstrapped: run `make bootstrap` (creates resources)"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
