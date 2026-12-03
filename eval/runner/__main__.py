# SPDX-License-Identifier: Apache-2.0
"""Runs FastGate on a dataset split and checks the gate.

    uv run --all-packages python -m eval.runner --split test [--ocr oracle|textract]
        [--samples DIR] [--threshold 0.95]

- `oracle` OCR (default, offline): returns the text the generator drew on each scanned page.
  Everything else (L0 structure, L2 ink, L1 templates, the photo detector) is the real code.
- `textract`: real OCR (AWS credentials, cached in eval/.cache/ocr).
- `--samples DIR`: the samples uploaded in the portal (`DIR/{typeId}/TEMPLATE/*.pdf` and
  `DIR/{typeId}/EXAMPLE/*.pdf`). TEMPLATE must be EMPTY_FORM and EXAMPLE must PASS.
Exit code: 0 GO, 1 NO-GO.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from docval.fastgate import (
    FastGateSettings,
    OcrResult,
    TemplateFingerprint,
    TextractOcr,
    fast_gate,
    fingerprint_from_pdf,
)
from docval.fastgate.text import word_count
from eval.generator.spec import Category, ManifestEntry
from eval.runner.metrics import Prediction, evaluate

ROOT = Path(__file__).resolve().parents[2]


class OracleOcr:
    """Returns the known text of each page that FastGate OCRs, in order (synthetic data only)."""

    def __init__(self, texts: list[str]) -> None:
        self.texts = list(texts)

    def detect_text(self, image) -> OcrResult:
        text = self.texts.pop(0) if self.texts else ""
        return OcrResult(text, word_count(text), 99.0)


def _ocr_for(kind: str, entry: ManifestEntry | None):
    if kind == "textract":
        import boto3

        return TextractOcr(boto3.client("textract"), cache_dir=ROOT / "eval" / ".cache" / "ocr")
    return OracleOcr(entry.ocr_texts if entry else [])


def _fingerprints(paths: list[Path], ocr_kind: str) -> tuple[TemplateFingerprint, ...]:
    ocr = _ocr_for(ocr_kind, None) if ocr_kind == "textract" else None
    return tuple(fingerprint_from_pdf(p.read_bytes(), p.stem, p.name, ocr) for p in paths)


def run_split(split_dir: Path, ocr_kind: str, settings: FastGateSettings) -> tuple[list, dict]:
    entries = [
        ManifestEntry.model_validate_json(line)
        for line in (split_dir / "manifest.jsonl").read_text("utf-8").splitlines()
        if line.strip()
    ]
    fps = _fingerprints(sorted((split_dir / "templates").glob("*.pdf")), ocr_kind)
    preds: dict[str, Prediction] = {}
    for e in entries:
        r = fast_gate(
            (split_dir / e.file).read_bytes(), settings, _ocr_for(ocr_kind, e), fingerprints=fps
        )
        preds[e.id] = Prediction(
            e.id, r.verdict.value, r.reason.value if r.reason else None, tuple(r.blank_pages)
        )
    return entries, preds


def check_samples(samples: Path, ocr_kind: str, settings: FastGateSettings) -> dict:
    """TEMPLATE samples must be EMPTY_FORM and EXAMPLE samples must PASS (no false rejection)."""
    templates = sorted(samples.glob("*/TEMPLATE/*.pdf"))
    examples = sorted(samples.glob("*/EXAMPLE/*.pdf"))
    fps = _fingerprints(templates, ocr_kind)
    ocr = _ocr_for(ocr_kind, None) if ocr_kind == "textract" else None
    failures: list[str] = []
    for path, expected in [
        *((p, "EMPTY_FORM") for p in templates),
        *((p, "PASS") for p in examples),
    ]:
        r = fast_gate(path.read_bytes(), settings, ocr, fingerprints=fps)
        got = r.reason.value if r.reason else r.verdict.value
        if got != expected and not (expected == "PASS" and got == "PENDING_OCR"):
            failures.append(f"{path.relative_to(samples)}: {got} (expected {expected})")
    return {"templates": len(templates), "examples": len(examples), "failures": failures}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m eval.runner")
    p.add_argument("--split", default="test")
    p.add_argument("--dataset", type=Path, default=ROOT / "eval" / "dataset")
    p.add_argument("--ocr", choices=["oracle", "textract"], default="oracle")
    p.add_argument("--samples", type=Path, help="samples folder: {typeId}/{TEMPLATE|EXAMPLE}/*.pdf")
    p.add_argument("--threshold", type=float, default=0.95)
    p.add_argument("--report", type=Path, default=ROOT / "eval" / "reports")
    args = p.parse_args(argv)

    settings = FastGateSettings()
    entries, preds = run_split(args.dataset / args.split, args.ocr, settings)
    report = evaluate(entries, preds)
    out = {"split": args.split, "ocr": args.ocr, "fastgate": report.to_dict(args.threshold)}
    informational = args.split == "adversarial"
    go = True if informational else report.passes(args.threshold)
    if args.samples:
        out["samples"] = check_samples(args.samples, args.ocr, settings)
        go = go and not out["samples"]["failures"]
    out["go"] = go

    args.report.mkdir(parents=True, exist_ok=True)
    (args.report / f"fastgate-{args.split}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), "utf-8"
    )
    fg = out["fastgate"]
    lo, hi = fg["detectionCi95"]
    print(f"split={args.split} ocr={args.ocr}")
    if informational:
        print("INFORMATIONAL (not a gate)")
    print(
        f"  no-content detection: {fg['detection']:.1%} ({fg['detected']}/{fg['noContent']}),"
        f" 95% CI [{lo:.1%}, {hi:.1%}], threshold {args.threshold:.0%}"
    )
    print(f"  reason accuracy: {fg['reasonAccuracy']}")
    print(
        f"  controls: {fg['controls']}, false rejects: {len(fg['falseRejects'])}"
        f" {fg['falseRejects'] or ''}"
    )
    print(f"  unreadable caught: {fg['unreadable']}")
    if fg["misses"]:
        print(f"  misses: {fg['misses']}")
    if "samples" in out:
        s = out["samples"]
        print(
            f"  samples: {s['templates']} templates, {s['examples']} examples, "
            f"failures: {s['failures'] or 0}"
        )
    if informational:
        for sub, v in fg["bySubcategory"].items():
            print(f"  {sub}: {v['ok']}/{v['total']} detected")
        return 0
    print("GO" if go else "NO-GO")
    excluded = sum(
        1 for e in entries if e.category is Category.NO_CONTENT and not e.fastgate_detectable
    )
    print(f"  ({excluded} images with text are left to the agent's screening)")
    return 0 if go else 1


if __name__ == "__main__":
    raise SystemExit(main())
