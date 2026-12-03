# SPDX-License-Identifier: Apache-2.0
"""Known CVEs in the locked dependencies (pip-audit over the uv.lock export). Needs network.

uv run --all-packages python scripts/audit_deps.py     (or `make audit-deps`)
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    reqs = subprocess.run(
        ["uv", "export", "--all-packages", "--no-hashes", "--no-emit-workspace", "--frozen"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    # Static command (no variable parts): the requirements go through stdin, not a temp file.
    result = subprocess.run(
        [
            "uv",
            "run",
            "--all-packages",
            "python",
            "-m",
            "pip_audit",
            "--strict",
            "--progress-spinner",
            "off",
            "--disable-pip",
            "--no-deps",
            "-r",
            "/dev/stdin",
        ],
        cwd=ROOT,
        input=reqs,
        text=True,
    )
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
