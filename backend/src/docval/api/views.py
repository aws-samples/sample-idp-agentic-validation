# SPDX-License-Identifier: Apache-2.0
"""Internal records (DynamoDB) → contract shapes (camelCase). Pure functions, no AWS calls."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from docval.catalog import Catalog
from docval.messages import outcome_label
from docval.models import DecisionLayer, Outcome, ValidationStatus, outcome_of

# If the AI screening did not finish in this time (e.g. it failed and went to the DLQ), it is no
# longer reported as pending: the document is fully validated after the submit anyway
LIVE_CHECK_MAX_SECONDS = 180

IS_VALID = {Outcome.APPROVED: True, Outcome.REJECTED: False}


def reason_code(result: dict) -> str | None:
    """Contract `reason` from the stored result (camelCase). None when it is valid."""
    status = ValidationStatus(result["status"])
    if status is ValidationStatus.VALID:
        return None
    if status is ValidationStatus.INVALID_NO_CONTENT:
        reason = result.get("noContentReason")
        if reason == "BLANK":
            return "BLANK_PAGE"
        if reason == "EMPTY_FORM":
            return "EMPTY_FORM"
        # An image that is not a document: without text (FastGate OCR) or with text (agent)
        return (
            "NO_TEXT"
            if result.get("layerDecided") == DecisionLayer.L3_OCR.value
            else ("NOT_DOCUMENT")
        )
    return {
        ValidationStatus.INVALID_WRONG_TYPE: "WRONG_TYPE",
        ValidationStatus.NEEDS_REVIEW: "NEEDS_REVIEW",
        ValidationStatus.ERROR_UNREADABLE: "UNREADABLE",
    }[status]


def live_check_pending(doc: dict, now: datetime | None = None) -> bool:
    """True while the AI screening after FastGate can still reject the document."""
    if (
        doc.get("processing_state") != "UPLOADED"
        or doc.get("result")
        or not doc.get("screen_pending")
    ):
        return False
    try:
        uploaded = datetime.fromisoformat(doc["uploaded_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return ((now or datetime.now(UTC)) - uploaded).total_seconds() < LIVE_CHECK_MAX_SECONDS


def document_state(doc: dict, now: datetime | None = None) -> dict:
    result = doc.get("result")
    state: dict[str, Any] = {
        "documentId": doc["document_id"],
        "documentType": doc["document_type"],
        "label": doc.get("label"),
        "processingState": doc["processing_state"],
        "outcome": Outcome.PENDING.value,
        "outcomeLabel": outcome_label(Outcome.PENDING),
        "isValid": None,
        "reason": None,
        "message": None,
        "uploadedAt": doc.get("uploaded_at"),
        "updatedAt": doc["updated_at"],
        "liveCheckPending": live_check_pending(doc, now),
        "detail": None,
        "extraction": None,
    }
    if not result:
        return state
    reasons = result.get("reasons") or []
    outcome = outcome_of(ValidationStatus(result["status"]))
    layer = result.get("layerDecided")
    state.update(
        outcome=outcome.value,
        outcomeLabel=outcome_label(outcome),
        isValid=IS_VALID.get(outcome),
        reason=reason_code(result),
        message=reasons[0] if reasons else None,
        detail={
            "status": result["status"],
            "noContentReason": result.get("noContentReason"),
            "reasons": reasons[1:],  # additional explanations: the main one is in `message`
            "detectedType": result.get("detectedType"),
            "typeConfidence": result.get("typeConfidence"),
            "pages": result.get("pages"),
            "blankPages": result.get("blankPages") or [],
            "flags": result.get("flags") or [],
            "decidedBy": "AGENT" if layer == DecisionLayer.AGENT.value else "FAST_GATE",
        },
        extraction=result.get("extraction"),
    )
    return state


def summary_counts(documents: list[dict]) -> dict[str, int]:
    """Counts by `outcome`; total = approved + rejected + needsReview + pending."""

    def count(o: Outcome) -> int:
        return sum(1 for d in documents if d["outcome"] == o.value)

    return {
        "total": len(documents),
        "approved": count(Outcome.APPROVED),
        "rejected": count(Outcome.REJECTED),
        "needsReview": count(Outcome.NEEDS_REVIEW),
        "pending": count(Outcome.PENDING),
    }


def request_state(meta: dict, docs: list[dict]) -> dict:
    documents = [document_state(d) for d in docs]
    return {
        "requestId": meta["request_id"],
        "status": meta["status"],
        "externalReference": meta.get("external_reference"),
        "createdAt": meta["created_at"],
        "submittedAt": meta.get("submitted_at"),
        "completedAt": meta.get("completed_at"),
        "updatedAt": meta["updated_at"],
        "estimatedCompletionSeconds": meta.get("estimated_completion_seconds"),
        "documents": documents,
        "summary": summary_counts(documents),
    }


def document_types(catalog: Catalog) -> dict[str, Any]:
    """Public catalog for the clients (no indicators: they only matter to the agent)."""
    return {
        "types": [
            {
                "id": t.id,
                "labels": t.labels.model_dump(),
                "description": t.description.model_dump(),
                "allowsMultiple": t.allows_multiple,
                "acceptedAlternatives": list(t.accepted_alternatives),
                "extractionFields": [f.model_dump() for f in t.extraction_fields],
            }
            for t in catalog.types
        ]
    }
