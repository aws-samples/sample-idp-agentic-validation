# SPDX-License-Identifier: Apache-2.0
"""Prepares infra/config/<env>.yaml in CI: drops `aws_profile` (CodeBuild uses its role) and
checks the config loads.   uv run --all-packages python scripts/ci_prepare_config.py <env>"""

from __future__ import annotations

import sys

import yaml

from docval_infra.config import ConfigError, config_path, issuer_allowlist_finding, load_config


def main(argv: list[str]) -> int:
    env = argv[0]
    path = config_path(env)
    raw = yaml.safe_load(path.read_text("utf-8")) or {}
    if raw.pop("aws_profile", None) is not None:
        path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), "utf-8")
    try:
        cfg = load_config(env)
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finding = issuer_allowlist_finding(cfg)
    if finding and finding[0] == "FAIL":
        print(f"ERROR: {finding[1]}", file=sys.stderr)
        return 2
    if finding:
        print(f"WARN {finding[1]}")
    print(f"OK config {env}: account {cfg.account}, region {cfg.region}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
