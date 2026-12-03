# SPDX-License-Identifier: Apache-2.0
"""Empty-template fingerprints (FastGate L1), generated from the TEMPLATE samples.

S3 layout (`samples` bucket): `fingerprints/{typeId}.json` with
`{"typeId": ..., "templates": [TemplateFingerprint.to_dict(), ...]}`. FastGate compares a
document against the templates of ALL types: an empty form is empty whatever slot it was sent to.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Protocol

from docval.fastgate import pdfio
from docval.fastgate.ocr import OcrProvider
from docval.fastgate.settings import FastGateSettings
from docval.fastgate.text import TemplateFingerprint, fingerprint_from_text, tokenize

FINGERPRINTS_PREFIX = "fingerprints/"


class EmptyTemplate(ValueError):
    """The template has no readable text, so it cannot identify an empty form."""


def fingerprint_from_pdf(
    data: bytes,
    template_id: str,
    source: str,
    ocr: OcrProvider | None = None,
    settings: FastGateSettings | None = None,
) -> TemplateFingerprint:
    """Vocabulary of an empty template. Native text per page; OCR for scanned pages if given."""
    s = settings or FastGateSettings()
    doc = pdfio.open_pdf(data, s.max_file_mb * 1024 * 1024, s.max_pages_hard)
    parts: list[str] = []
    try:
        for i in range(min(len(doc), s.max_pages)):
            page = doc[i]
            try:
                native = pdfio.native_text(page)
                if native.strip():
                    parts.append(native)
                elif ocr is not None:
                    parts.append(
                        ocr.detect_text(
                            pdfio.render(page, s.ocr_dpi, max_pixels=s.max_render_pixels)
                        ).text
                    )
            finally:
                page.close()
    finally:
        doc.close()
    raw = " ".join(parts)
    tokens = len(tokenize(raw))
    # L1 only decides on documents with ≥ template_min_tokens: a shorter template never matches
    if tokens < s.template_min_tokens:
        raise EmptyTemplate(f"{source}: {tokens} tokens; at least {s.template_min_tokens} needed")
    return fingerprint_from_text(template_id, source, raw)


def dump_type_fingerprints(type_id: str, fps: list[TemplateFingerprint]) -> str:
    return json.dumps(
        {"typeId": type_id, "templates": [f.to_dict() for f in fps]}, ensure_ascii=False
    )


def parse_type_fingerprints(raw: str) -> tuple[TemplateFingerprint, ...]:
    return tuple(TemplateFingerprint.from_dict(t) for t in json.loads(raw)["templates"])


class FingerprintSource(Protocol):
    def load(self) -> tuple[TemplateFingerprint, ...]: ...


class LocalFingerprintSource:
    """In memory or from local files (CLI, eval and tests)."""

    def __init__(self, fingerprints: tuple[TemplateFingerprint, ...] = ()) -> None:
        self.fingerprints = fingerprints

    @classmethod
    def from_files(cls, paths: list[Path]) -> LocalFingerprintSource:
        fps: list[TemplateFingerprint] = []
        for p in paths:
            fps.extend(parse_type_fingerprints(Path(p).read_text("utf-8")))
        return cls(tuple(fps))

    def load(self) -> tuple[TemplateFingerprint, ...]:
        return self.fingerprints


class S3FingerprintSource:
    """Reads every `fingerprints/*.json`, cached for `ttl_seconds` (the portal adds templates)."""

    def __init__(self, client: Any, bucket: str, ttl_seconds: float = 60.0) -> None:
        self.client = client
        self.bucket = bucket
        self.ttl_seconds = ttl_seconds
        self._cached: tuple[TemplateFingerprint, ...] | None = None
        self._loaded_at = 0.0

    def load(self) -> tuple[TemplateFingerprint, ...]:
        if self._cached is not None and time.monotonic() - self._loaded_at < self.ttl_seconds:
            return self._cached
        fps: list[TemplateFingerprint] = []
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=FINGERPRINTS_PREFIX):
            for obj in page.get("Contents", []):
                if not obj["Key"].endswith(".json"):
                    continue
                body = self.client.get_object(Bucket=self.bucket, Key=obj["Key"])["Body"].read()
                fps.extend(parse_type_fingerprints(body.decode("utf-8")))
        self._cached, self._loaded_at = tuple(fps), time.monotonic()
        return self._cached
