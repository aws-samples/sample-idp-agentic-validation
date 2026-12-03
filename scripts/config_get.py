# SPDX-License-Identifier: Apache-2.0
"""Prints one value of infra/config/<env>.yaml (for the Makefile).  config_get.py dev region"""

from __future__ import annotations

import sys

from docval_infra.config import ConfigError, load_config


def main(argv: list[str]) -> int:
    env, *path = argv
    try:
        value: object = load_config(env)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    for part in path:
        value = getattr(value, part)
    print("" if value is None else value)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
