# SPDX-License-Identifier: Apache-2.0
"""Local command line. Each task adds its subcommand (catalog, fastgate, validate...)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from docval import __version__
from docval.catalog import load_catalog_file
from docval.messages import LANGUAGES


def cmd_catalog(args: argparse.Namespace) -> int:
    catalog = load_catalog_file(args.file)
    for t in catalog.types:
        alts = t.accepted_alternatives
        alternatives = f"  (+ {', '.join(alts)})" if alts else ""
        print(f"{t.id:<22} {t.labels.get(args.lang)}{alternatives}")
        for f in t.extraction_fields:
            print(f"{'':<22}   · {f.name} [{f.type}]: {f.description}")
    print(f"\n{len(catalog.types)} tipos" if args.lang == "es" else f"\n{len(catalog.types)} types")
    return 0


def _ocr(kind: str):
    if kind == "none":
        return None
    import boto3  # only with --ocr textract (needs AWS credentials)

    from docval.fastgate import TextractOcr

    return TextractOcr(boto3.client("textract"))


def cmd_fastgate(args: argparse.Namespace) -> int:
    from docval.fastgate import fast_gate, fingerprint_from_pdf

    ocr = _ocr(args.ocr)
    fps = tuple(
        fingerprint_from_pdf(Path(t).read_bytes(), f"local/{Path(t).stem}", Path(t).name, ocr)
        for t in args.template
    )
    r = fast_gate(Path(args.file).read_bytes(), ocr=ocr, fingerprints=fps)
    summary = {
        "verdict": r.verdict.value,
        "reason": r.reason.value if r.reason else None,
        "layer": r.layer.value if r.layer else None,
        "templateId": r.template_id,
        "pages": r.pages_total,
        "blankPages": r.blank_pages,
        "words": r.words,
        "ocrPages": r.ocr_pages,
        "unreadableCode": r.unreadable_code,
        "latencyMs": round(r.latency_ms, 1),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _assessor(args: argparse.Namespace, catalog):
    from docval.agent import FakeAssessor, LocalCatalogKnowledge, StrandsAssessor

    if args.fake_agent:
        return FakeAssessor(catalog)
    if not args.model:
        raise SystemExit("--model <bedrock model id> or --fake-agent is required")
    return StrandsAssessor(
        model_id=args.model,
        catalog=catalog,
        knowledge=LocalCatalogKnowledge(catalog, args.lang),
        lang=args.lang,
    )


def _validate_kwargs(args: argparse.Namespace) -> dict:
    from docval.fastgate import fingerprint_from_pdf

    catalog = load_catalog_file(args.catalog)
    ocr = _ocr(args.ocr)
    fps = tuple(
        fingerprint_from_pdf(Path(t).read_bytes(), f"local/{Path(t).stem}", Path(t).name, ocr)
        for t in args.template
    )
    return {
        "catalog": catalog,
        "assessor": _assessor(args, catalog),
        "ocr": ocr,
        "fingerprints": fps,
        "lang": args.lang,
    }


def _print_results(results) -> None:
    out = [r.model_dump(mode="json", by_alias=True, exclude_none=True) for r in results]
    print(json.dumps(out[0] if len(out) == 1 else out, ensure_ascii=False, indent=2))


def cmd_validate(args: argparse.Namespace) -> int:
    from docval.validate import validate_document

    kwargs = _validate_kwargs(args)
    path = Path(args.file)
    r = validate_document(
        path.read_bytes(),
        request_id="local",
        document_id=path.stem,
        expected_type=args.type,
        **kwargs,
    )
    _print_results([r])
    return 0


def cmd_validate_request(args: argparse.Namespace) -> int:
    import yaml

    from docval.validate import RequestDocument, validate_request

    folder = Path(args.folder)
    types: dict[str, str] = yaml.safe_load(Path(args.types).read_text("utf-8"))
    docs = [
        RequestDocument(Path(name).stem, t, (folder / name).read_bytes())
        for name, t in types.items()
    ]
    _print_results(validate_request("local", docs, **_validate_kwargs(args)))
    return 0


def _validation_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--catalog", required=True, help="catalog YAML file")
    p.add_argument("--fake-agent", action="store_true", help="deterministic agent, no Bedrock")
    p.add_argument("--model", help="Bedrock model id (uses AWS credentials)")
    p.add_argument("--template", action="append", default=[], help="empty template PDF")
    p.add_argument("--ocr", choices=["none", "textract"], default="none")
    p.add_argument("--lang", choices=LANGUAGES, default="es")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docval", description="White-label document validator")
    parser.add_argument("--version", action="version", version=f"docval {__version__}")
    sub = parser.add_subparsers(dest="command")

    catalog = sub.add_parser("catalog", help="Validates and shows a catalog file (YAML)")
    catalog.add_argument("--file", required=True, help="catalog YAML file")
    catalog.add_argument("--lang", choices=LANGUAGES, default="es")
    catalog.set_defaults(func=cmd_catalog)

    gate = sub.add_parser("fastgate", help="Runs FastGate (no AI) on a PDF")
    gate.add_argument("file", help="PDF to check")
    gate.add_argument(
        "--template", action="append", default=[], help="empty template PDF (repeatable)"
    )
    gate.add_argument(
        "--ocr",
        choices=["none", "textract"],
        default="none",
        help="OCR for scanned pages (textract uses AWS credentials)",
    )
    gate.set_defaults(func=cmd_fastgate)

    validate = sub.add_parser("validate", help="Validates one PDF: FastGate + agent + decision")
    validate.add_argument("file")
    validate.add_argument("--type", required=True, help="requested document type id")
    _validation_args(validate)
    validate.set_defaults(func=cmd_validate)

    request = sub.add_parser("validate-request", help="Validates a folder of PDFs")
    request.add_argument("folder")
    request.add_argument("--types", required=True, help="YAML {file.pdf: TYPE_ID}")
    _validation_args(request)
    request.set_defaults(func=cmd_validate_request)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
