# SPDX-License-Identifier: Apache-2.0
"""Eval gate before deploying (pipeline EvalGate step; `make gate` runs it locally).

    uv run --all-packages python scripts/ci_eval_gate.py <env>

1. Generic negatives (test split, offline OCR): no-content detection ≥ eval.primary_threshold,
   0 false rejections of documents with content, every unreadable file caught.
2. Samples of the environment (if any, downloaded from the samples bucket; Textract OCR):
   every TEMPLATE is EMPTY_FORM and every EXAMPLE passes FastGate.
Exit code: 0 GO, 1 NO-GO, 2 error. The report goes to s3://$CI_BUCKET/reports/<env>/ in CI.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import boto3
from botocore.exceptions import NoCredentialsError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # `eval` lives at the project root

from docval_infra.config import load_config
from eval.generator.__main__ import generate_split
from eval.runner.__main__ import ROOT, check_samples, run_split
from eval.runner.metrics import evaluate


def download_samples(session: boto3.Session, bucket: str, target: Path) -> int:
    s3 = session.client("s3")
    count = 0
    try:
        pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="samples/")
        for page in pages:
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if not key.endswith(".pdf"):
                    continue
                path = target / key.removeprefix("samples/")  # {typeId}/{KIND}/{file}.pdf
                path.parent.mkdir(parents=True, exist_ok=True)
                s3.download_file(bucket, key, str(path))
                count += 1
    except s3.exceptions.NoSuchBucket:
        return 0  # first deploy: the samples bucket does not exist yet
    except NoCredentialsError:
        print("note: no AWS credentials: the samples of the environment are not checked")
        return 0
    return count


def main(argv: list[str]) -> int:
    cfg = load_config(argv[0] if argv else "dev")
    settings = cfg.fastgate
    dataset = ROOT / "eval" / "dataset"
    if not (dataset / "test" / "manifest.jsonl").exists():
        generate_split("test", dataset)
    entries, preds = run_split(dataset / "test", "oracle", settings)
    report = evaluate(entries, preds)
    out: dict = {"env": cfg.env_name, "fastgate": report.to_dict(cfg.eval.primary_threshold)}
    go = report.passes(cfg.eval.primary_threshold)

    session = boto3.Session(region_name=cfg.region)
    with tempfile.TemporaryDirectory() as tmp:
        n = download_samples(session, cfg.samples_bucket, Path(tmp))
        if n:
            out["samples"] = check_samples(Path(tmp), "textract", settings)
            go = go and not out["samples"]["failures"]
        else:
            out["samples"] = {
                "templates": 0,
                "examples": 0,
                "failures": [],
                "note": "no samples yet",
            }
    out["go"] = go
    text = json.dumps(out, ensure_ascii=False, indent=2)
    print(text)
    if os.environ.get("CI_BUCKET"):
        session.client("s3").put_object(
            Bucket=os.environ["CI_BUCKET"],
            Key=f"reports/{cfg.env_name}/eval-gate.json",
            Body=text.encode("utf-8"),
            ContentType="application/json",
        )
    print("GO" if go else "NO-GO")
    return 0 if go else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as exc:  # the pipeline distinguishes NO-GO (1) from an error (2)
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
