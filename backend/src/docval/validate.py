# SPDX-License-Identifier: Apache-2.0
"""End-to-end validation: FastGate (no AI) → agent (type + extraction) → decision.

The same function serves the Lambdas, the eval and the CLI.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from docval.agent.assessor import Assessor
from docval.agent.decide import DecisionSettings, decide
from docval.agent.document import DocumentContext
from docval.agent.masking import mask
from docval.catalog import Catalog
from docval.fastgate import (
    FastGateResult,
    FastGateSettings,
    OcrProvider,
    TemplateFingerprint,
    Verdict,
    fast_gate,
)
from docval.messages import status_message
from docval.models import DecisionLayer, DocumentResult, ValidationStatus


def gate_result(
    request_id: str,
    document_id: str,
    expected_type: str,
    g: FastGateResult,
    lang: str | None = None,
) -> DocumentResult:
    """Result of a document that FastGate rejected (no content or unreadable)."""
    if g.verdict is Verdict.UNREADABLE:
        status, reason = ValidationStatus.ERROR_UNREADABLE, None
    else:
        status, reason = ValidationStatus.INVALID_NO_CONTENT, g.reason
    return DocumentResult(
        request_id=request_id,
        document_id=document_id,
        expected_type=expected_type,
        status=status,
        no_content_reason=reason,
        pages=g.pages_total or None,
        blank_pages=g.blank_pages if g.pages_total else [],
        reasons=[status_message(status, reason, lang)],
        layer_decided=g.layer,
        latency_ms=g.latency_ms,
    )


def validate_document(
    data: bytes,
    *,
    request_id: str,
    document_id: str,
    expected_type: str,
    catalog: Catalog,
    assessor: Assessor,
    ocr: OcrProvider | None,
    fingerprints: tuple[TemplateFingerprint, ...] = (),
    fastgate_settings: FastGateSettings | None = None,
    decision_settings: DecisionSettings | None = None,
    gate: FastGateResult | None = None,
    lang: str | None = None,
) -> DocumentResult:
    """`gate`: the FastGate verdict already computed at upload time (it is reused)."""
    started = time.perf_counter()
    g = gate or fast_gate(data, fastgate_settings, ocr, fingerprints)
    if g.verdict is not Verdict.PASS:
        return gate_result(request_id, document_id, expected_type, g, lang)
    ctx = DocumentContext(data, g, ocr)
    run = assessor.assess(ctx, expected_type)
    a = run.assessment
    d = decide(a, expected_type, catalog, decision_settings, lang)
    detected = (
        a.detected_type
        if a.detected_type in catalog.ids
        else f"OTHER:{a.other_type_description or ''}".rstrip(":")
    )
    return DocumentResult(
        request_id=request_id,
        document_id=document_id,
        expected_type=expected_type,
        status=d.status,
        no_content_reason=d.no_content_reason,
        detected_type=detected,
        type_confidence=a.type_confidence,
        pages=g.pages_total,
        blank_pages=g.blank_pages,
        reasons=[status_message(d.status, d.no_content_reason, lang), *map(mask, d.reasons)],
        flags=d.flags,
        extraction=a.to_extraction() if a.is_document else None,
        layer_decided=DecisionLayer.AGENT,
        latency_ms=(time.perf_counter() - started) * 1000,
        model_id=run.model_id,
        usage={
            "input_tokens": run.input_tokens,
            "output_tokens": run.output_tokens,
            "cache_read_tokens": run.cache_read_tokens,
            "cache_write_tokens": run.cache_write_tokens,
            "ocr_pages_extra": ctx.ocr_calls,
            "images": ctx.images_sent,
            **{f"tool_{k}": v for k, v in run.tool_calls.items()},
        },
    )


@dataclass
class RequestDocument:
    document_id: str
    expected_type: str
    data: bytes


def validate_request(
    request_id: str,
    documents: list[RequestDocument],
    **kwargs,
) -> list[DocumentResult]:
    """Every document is independent (no cross-document comparison): validated one by one."""
    return [
        validate_document(
            d.data,
            request_id=request_id,
            document_id=d.document_id,
            expected_type=d.expected_type,
            **kwargs,
        )
        for d in documents
    ]
