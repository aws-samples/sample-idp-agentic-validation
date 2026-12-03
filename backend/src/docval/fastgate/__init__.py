# SPDX-License-Identifier: Apache-2.0
"""FastGate: deterministic (no AI) detection of documents without content."""

from docval.fastgate.fingerprints import (
    EmptyTemplate,
    FingerprintSource,
    LocalFingerprintSource,
    S3FingerprintSource,
    fingerprint_from_pdf,
)
from docval.fastgate.gate import FastGateResult, PageAnalysis, Verdict, fast_gate
from docval.fastgate.ocr import NoOcr, OcrProvider, OcrResult, TextractOcr
from docval.fastgate.settings import FastGateSettings
from docval.fastgate.text import TemplateFingerprint

__all__ = [
    "EmptyTemplate",
    "FastGateResult",
    "FastGateSettings",
    "FingerprintSource",
    "LocalFingerprintSource",
    "NoOcr",
    "OcrProvider",
    "OcrResult",
    "PageAnalysis",
    "S3FingerprintSource",
    "TemplateFingerprint",
    "TextractOcr",
    "Verdict",
    "fast_gate",
    "fingerprint_from_pdf",
]
