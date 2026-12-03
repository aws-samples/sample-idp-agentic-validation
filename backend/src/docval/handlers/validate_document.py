# SPDX-License-Identifier: Apache-2.0
"""ValidateDocument Lambda: AI validation of ONE document (type + extraction).

Invoked by the request workflow (Step Functions Map) with {"requestId", "documentId"}. Reuses the
FastGate verdict and text (no repeated OCR) and the observation of the upload screening.
"""

from __future__ import annotations

import hashlib

import boto3

from docval.agent import (
    BedrockKnowledgeBase,
    DecisionSettings,
    FallbackKnowledge,
    LocalCatalogKnowledge,
    StoredAssessor,
    StrandsAssessor,
    run_from_dict,
)
from docval.catalog import Catalog
from docval.fastgate import FastGateResult, fast_gate
from docval.handlers import common
from docval.messages import language, status_message, t
from docval.models import DocumentResult, ValidationStatus
from docval.validate import validate_document

LOG = common.logger("validate")
_ASSESSORS: dict[str, StrandsAssessor] = {}


def assessor(catalog: Catalog) -> StrandsAssessor:
    """One assessor per catalog version (the system prompt lists the catalog types)."""
    key = hashlib.sha256(catalog.model_dump_json().encode()).hexdigest()
    if key not in _ASSESSORS:
        local = LocalCatalogKnowledge(catalog, language())
        kb_id = common.env("KNOWLEDGE_BASE_ID", "")
        knowledge = (
            FallbackKnowledge(
                BedrockKnowledgeBase(
                    boto3.client("bedrock-agent-runtime", config=common.BOTO), kb_id
                ),
                local,
            )
            if kb_id
            else local
        )
        _ASSESSORS.clear()
        _ASSESSORS[key] = StrandsAssessor(
            model_id=common.env("MODEL_ID"),
            catalog=catalog,
            knowledge=knowledge,
            lang=language(),
            boto_session=boto3.Session(),
        )
    return _ASSESSORS[key]


def decision_settings() -> DecisionSettings:
    return DecisionSettings(min_type_confidence=float(common.env("MIN_TYPE_CONFIDENCE", "0.6")))


def handler(event: dict, _context=None) -> dict:
    request_id, document_id = event["requestId"], event["documentId"]
    store = common.store()
    doc = store.get_document(request_id, document_id)
    if doc is None:
        raise ValueError(f"document not registered: {request_id}/{document_id}")
    if doc.get("result"):  # FastGate rejection or a Step Functions retry: not repeated
        return _summary(doc["result"])
    catalog = common.catalog()
    observer = assessor(catalog)
    stored = store.read_observation(
        request_id, document_id, object_ts=float(doc.get("object_ts", -1))
    )
    if stored is not None:
        observer = StoredAssessor(run_from_dict(stored), fallback=observer)
    data = store.read_pdf(request_id, document_id)
    raw = store.read_gate(request_id, document_id)
    if common.content_changed(raw, data):
        result = DocumentResult(
            request_id=request_id,
            document_id=document_id,
            expected_type=doc["document_type"],
            status=ValidationStatus.NEEDS_REVIEW,
            reasons=[status_message(ValidationStatus.NEEDS_REVIEW), t("reason.contentChanged")],
            flags=["content_changed"],
        )
        store.record_result(request_id, document_id, result)
        common.log(LOG, "content changed", request_id=request_id, document_id=document_id)
        common.publish_document(result, doc["document_type"], live=False)
        return _summary(result.model_dump(mode="json", by_alias=True))
    fps = common.fingerprint_source().load()
    gate = (
        FastGateResult.from_dict(raw)
        if raw
        else fast_gate(data, common.fastgate_settings(), common.ocr(), fps)
    )
    result = validate_document(
        data,
        request_id=request_id,
        document_id=document_id,
        expected_type=doc["document_type"],
        catalog=catalog,
        assessor=observer,
        ocr=common.ocr(),
        fingerprints=fps,
        fastgate_settings=common.fastgate_settings(),
        decision_settings=decision_settings(),
        gate=gate,
    )
    if isinstance(observer, StoredAssessor) and observer.used_stored:
        result.flags.append("reused_observation")
    store.record_result(request_id, document_id, result)
    common.log(
        LOG,
        "validated",
        request_id=request_id,
        document_id=document_id,
        status=result.status.value,
        latency_ms=round(result.latency_ms or 0, 1),
        **(result.usage or {}),
    )
    common.publish_document(result, doc["document_type"], live=False)
    return _summary(result.model_dump(mode="json", by_alias=True))


def _summary(result: dict) -> dict:
    """The minimum the workflow needs: no extraction (the Step Functions history would keep it)."""
    return {"documentId": result["documentId"], "status": result["status"]}
