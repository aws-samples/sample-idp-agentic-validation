# SPDX-License-Identifier: Apache-2.0
"""Generates the generic dataset (deterministic, no AWS).

    uv run --all-packages python -m eval.generator --split all --out eval/dataset

Output per split: `files/*.pdf`, `templates/*.pdf` (the empty forms, for the L1 fingerprints)
and `manifest.jsonl` with the expected result and the sha256 of each file.
"""

from __future__ import annotations

import argparse
import hashlib
import random
from pathlib import Path

from eval.generator import documents, negatives
from eval.generator.spec import (
    ADVERSARIAL_PLAN,
    CONTROL_PLAN,
    DEFAULT_SPLITS,
    NO_CONTENT_PLAN,
    SPLITS,
    UNREADABLE_PLAN,
    BuildCtx,
    Category,
    ManifestEntry,
)


def generate_split(name: str, out: Path) -> list[ManifestEntry]:
    spec = SPLITS[name]
    files, templates = out / name / "files", out / name / "templates"
    files.mkdir(parents=True, exist_ok=True)
    templates.mkdir(parents=True, exist_ok=True)
    entries: list[ManifestEntry] = []

    def ctx(key: str) -> BuildCtx:
        return BuildCtx(random.Random(f"{spec.seed}/{key}"), spec.variant, f"{name}/{key}")

    def write(key: str, built, category: Category, sub: str, **kw) -> None:
        path = files / f"{key}.pdf"
        path.write_bytes(built.data)
        entries.append(
            ManifestEntry(
                id=key,
                file=f"files/{key}.pdf",
                sha256=hashlib.sha256(built.data).hexdigest(),
                category=category,
                subcategory=sub,
                blank_pages=built.blank_pages if category is Category.CONTROL else [],
                ocr_texts=built.ocr_texts,
                **kw,
            )
        )

    adversarial = name == "adversarial"
    plan = ADVERSARIAL_PLAN if adversarial else NO_CONTENT_PLAN
    for sub, (reason, count, detectable) in plan.items():
        for i in range(count):
            key = f"{sub}_{i:02d}"
            built = negatives.build_no_content(ctx(key), sub, i)
            write(
                key,
                built,
                Category.NO_CONTENT,
                sub,
                expected_reason=reason,
                fastgate_detectable=detectable,
            )
    for sub, count in {} if adversarial else CONTROL_PLAN.items():
        for i in range(count):
            key = f"{sub}_{i:02d}"
            write(key, negatives.build_control(ctx(key), sub, i), Category.CONTROL, sub)
    for sub, count in {} if adversarial else UNREADABLE_PLAN.items():
        for i in range(count):
            key = f"{sub}_{i:02d}"
            write(key, negatives.build_unreadable(ctx(key), sub), Category.UNREADABLE, sub)
    for form in documents.FORMS:  # what an admin would upload as TEMPLATE samples
        data, _ = documents.form_pdf(form, random.Random(form.form_id))
        (templates / f"{form.form_id}.pdf").write_bytes(data)

    manifest = out / name / "manifest.jsonl"
    manifest.write_text("".join(e.model_dump_json() + "\n" for e in entries), "utf-8")
    return entries


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m eval.generator")
    p.add_argument("--split", choices=[*SPLITS, "all"], default="all")
    p.add_argument("--out", type=Path, default=Path("eval/dataset"))
    args = p.parse_args(argv)
    for name in DEFAULT_SPLITS if args.split == "all" else [args.split]:
        entries = generate_split(name, args.out)
        by_cat: dict[str, int] = {}
        for e in entries:
            by_cat[e.category.value] = by_cat.get(e.category.value, 0) + 1
        print(f"{name}: {len(entries)} files {by_cat}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
