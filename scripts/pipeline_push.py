# SPDX-License-Identifier: Apache-2.0
"""Publishes the current commit to the pipeline (S3 source) and starts an execution.

    make pipeline-push ENV=dev

- The zip comes from `git archive` of this folder: only what is committed (never .env, real
  configs or the generated dataset). Works whether doc-validator is its own repo or a subfolder.
- The real environment config (gitignored) is uploaded apart to s3://<ci>/config/<env>.yaml.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from stack_outputs import session_for

from docval_infra.config import config_path, load_config

ROOT = Path(__file__).resolve().parents[1]


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def main(argv: list[str]) -> int:
    env = argv[0] if argv else "dev"
    cfg = load_config(env)
    if not cfg.pipeline.enabled or cfg.pipeline.source.value != "s3":
        raise SystemExit("pipeline-push needs pipeline.enabled=true and pipeline.source=s3")
    session = session_for(cfg)
    prefix = git("rev-parse", "--show-prefix")  # "doc-validator/" when it is a subfolder
    commit = git("rev-parse", "--short", "HEAD")
    if git("status", "--porcelain", "--untracked-files=no", "."):
        print("WARNING: uncommitted changes: the pipeline only uses what is committed")
    bucket = cfg.resource_name(f"ci-{cfg.account}")
    s3 = session.client("s3")
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "source.zip"
        git("archive", "--format=zip", "-o", str(archive), f"HEAD:{prefix}")
        s3.upload_file(
            str(archive),
            bucket,
            cfg.pipeline.s3_object_key,
            ExtraArgs={"Metadata": {"commit": commit}},
        )
    s3.upload_file(str(config_path(env)), bucket, f"config/{env}.yaml")
    print(f"OK commit {commit} → s3://{bucket}/{cfg.pipeline.s3_object_key}")
    execution = session.client("codepipeline").start_pipeline_execution(
        name=cfg.resource_name("pipeline")
    )["pipelineExecutionId"]
    print(f"OK execution {execution} started")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
