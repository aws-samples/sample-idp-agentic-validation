# SPDX-License-Identifier: Apache-2.0
"""Events on the custom bus `idp-events`. This is THE integration point for notifications.

Detail-types (source `docval`):
    idp.document.approved | idp.document.rejected | idp.document.needs_review
    idp.request.completed | idp.request.failed

`detail.channels` comes from the "outcome → channels" table of the admin portal. The system does
not send anything over the channels: consumers subscribe to the bus with a rule such as
`{"source": ["docval"], "detail": {"channels": ["whatsapp"]}}` and do the sending.

The detail is a SUMMARY: ids, outcome, reason, detected type, confidence, the extraction summary
and counts. Names, addresses and field values stay in DynamoDB (GET /requests/{id}).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from docval.models import DocumentResult, Outcome
from docval.settings import ROUTE_OF_OUTCOME, NotificationSettings

SOURCE = "docval"
DOCUMENT_EVENTS: dict[Outcome, str] = {
    Outcome.APPROVED: "idp.document.approved",
    Outcome.REJECTED: "idp.document.rejected",
    Outcome.NEEDS_REVIEW: "idp.document.needs_review",
}
REQUEST_COMPLETED = "idp.request.completed"
REQUEST_FAILED = "idp.request.failed"
DETAIL_TYPES = (*DOCUMENT_EVENTS.values(), REQUEST_COMPLETED, REQUEST_FAILED)

# Internal (default bus): FastGate asks the agent to screen an upload. Not part of the contract.
INTERNAL_SOURCE = "docval.internal"
SCREEN_REQUESTED = "document.screen"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def decided_by(result: DocumentResult) -> str:
    from docval.models import DecisionLayer

    return "AGENT" if result.layer_decided is DecisionLayer.AGENT else "FAST_GATE"


def reason_code(result: DocumentResult) -> str | None:
    """Same `reason` as the API (`docval.api.views.reason_code`)."""
    from docval.api.views import reason_code as api_reason

    return api_reason(result.model_dump(mode="json", by_alias=True))


def document_event(
    result: DocumentResult,
    *,
    document_type: str,
    settings: NotificationSettings,
    live: bool,
) -> tuple[str, dict[str, Any]]:
    """(detail-type, detail) of a document result. `live`: rejected right after the upload."""
    outcome = result.outcome
    e = result.extraction
    detail = {
        "requestId": result.request_id,
        "documentId": result.document_id,
        "documentType": document_type,
        "outcome": outcome.value,
        "status": result.status.value,
        "reason": reason_code(result),
        "decidedBy": decided_by(result),
        "live": live,
        "detectedType": result.detected_type,
        "typeConfidence": result.type_confidence,
        "extraction": {"summary": e.summary, "counts": e.counts()} if e else None,
        "channels": settings.channels_for(ROUTE_OF_OUTCOME[outcome]),
        "occurredAt": _now(),
    }
    return DOCUMENT_EVENTS[outcome], detail


def request_event(
    request_id: str,
    summary: dict[str, int],
    *,
    settings: NotificationSettings,
    failed: bool,
) -> tuple[str, dict[str, Any]]:
    route = "request_failed" if failed else "request_completed"
    detail = {
        "requestId": request_id,
        "status": "COMPLETED",
        "summary": summary,
        "channels": settings.channels_for(route),
        "occurredAt": _now(),
    }
    return (REQUEST_FAILED if failed else REQUEST_COMPLETED), detail


def put_event(client: Any, bus: str, source: str, detail_type: str, detail: dict) -> None:
    resp = client.put_events(
        Entries=[
            {
                "Source": source,
                "DetailType": detail_type,
                "EventBusName": bus,
                "Detail": json.dumps(detail, ensure_ascii=False),
            }
        ]
    )
    if resp.get("FailedEntryCount"):
        raise RuntimeError(f"EventBridge rejected {detail_type}: {resp['Entries']}")
