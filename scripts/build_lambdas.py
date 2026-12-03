# SPDX-License-Identifier: Apache-2.0
"""Packages the Lambdas (Python 3.12, ARM64) without Docker: aarch64 manylinux wheels with the
versions pinned in uv.lock, plus the docval package.

    uv run --all-packages python scripts/build_lambdas.py      (or `make build-lambdas`)

Output: infra/build/lambda/<package>/ (not versioned). CDK uploads it as an asset.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "infra" / "build" / "lambda"
SRC = ROOT / "backend" / "src" / "docval"
MAX_MB = 240  # Lambda limit: 250 MB unzipped

# Direct dependencies per package (the transitive ones come from uv.lock)
FUNCTIONS = {
    "api": ["pydantic", "pyyaml"],  # service API + workflow
    "auth": ["pydantic", "pyyaml", "pyjwt", "cryptography"],  # OIDC authorizer
    # FastGate and the admin API (fingerprints + "Probar conexión"): no AI, no Strands
    "fastgate": ["numpy", "pillow", "pypdfium2", "pydantic", "pyyaml", "pyjwt", "cryptography"],
    "agent": None,  # Strands + pinned boto3: the whole backend lock
}
LEAN = {"api", "auth", "fastgate"}  # boto3 comes with the Lambda runtime
DROP = ("__pycache__", "tests", "*.pyc")


def locked_requirements() -> dict[str, str]:
    out = subprocess.run(
        [
            "uv",
            "export",
            "--package",
            "docval",
            "--no-dev",
            "--no-hashes",
            "--no-emit-workspace",
            "--frozen",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    reqs = {}
    for line in out.splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "-")):
            name = line.split("==")[0].split(";")[0].split("[")[0].strip().lower().replace("_", "-")
            reqs[name] = line
    return reqs


def build(name: str, reqs: dict[str, str]) -> Path:
    target = OUT / name
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    req_file = target.parent / f"{name}.requirements.txt"
    extra: list[str] = []
    direct = FUNCTIONS[name]
    if direct is not None:
        # only the pinned direct deps; their transitive deps use uv.lock as constraints
        lines = [reqs[d] for d in direct]
        constraints = target.parent / "constraints.txt"
        constraints.write_text("\n".join(reqs.values()) + "\n")
        extra = ["-c", str(constraints)]
    else:
        lines = list(reqs.values())
    req_file.write_text("\n".join(lines) + "\n")
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--quiet",
            "--target",
            str(target),
            "--python-platform",
            "aarch64-manylinux_2_28",
            "--python-version",
            "3.12",
            "--only-binary",
            ":all:",
            "-r",
            str(req_file),
            *extra,
        ],
        check=True,
    )
    if name in LEAN:  # the runtime already has boto3
        for pkg in ("boto3", "botocore", "s3transfer", "jmespath"):
            for p in target.glob(f"{pkg}*"):
                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
    shutil.copytree(SRC, target / "docval", ignore=shutil.ignore_patterns(*DROP))
    for pattern in DROP:
        for p in target.rglob(pattern):
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
    size = sum(f.stat().st_size for f in target.rglob("*") if f.is_file()) / 1e6
    print(f"OK {name:<9} {size:6.1f} MB  {target.relative_to(ROOT)}")
    if size > MAX_MB:
        raise SystemExit(f"{name}: {size:.0f} MB exceeds the {MAX_MB} MB limit")
    return target


def main(argv: list[str]) -> int:
    reqs = locked_requirements()
    for name in argv or FUNCTIONS:
        build(name, reqs)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
