# SPDX-License-Identifier: Apache-2.0
"""Steps of the request workflow (Step Functions Standard: Prepare → Map → Finalize).

    prepare  → marks PROCESSING the documents that go to the agent and returns their ids
    finalize → closes the request: whatever has no result goes to review; publishes the event
State travels through DynamoDB: Step Functions only sees ids and counts (no content).
"""

from __future__ import annotations

from datetime import datetime

from docval.api import views
from docval.handlers import common
from docval.messages import status_message, t
from docval.models import DecisionLayer, DocumentResult, ValidationStatus
from docval.store import now_iso

LOG = common.logger("workflow")


def needs_agent(doc: dict) -> bool:
    return not doc.get("result") and (doc.get("gate") or {}).get("verdict") == "PASS"


def prepare(request_id: str) -> dict:
    store = common.store()
    _, docs = store.query_request(request_id)
    items = []
    for d in docs:
        if needs_agent(d):
            store.set_processing(request_id, d["document_id"])
            items.append({"requestId": request_id, "documentId": d["document_id"]})
    common.log(LOG, "prepare", request_id=request_id, to_agent=len(items), documents=len(docs))
    return {"requestId": request_id, "documents": items}


def finalize(request_id: str, failed: bool = False) -> dict:
    store = common.store()
    meta, docs = store.query_request(request_id)
    if meta is None:
        raise ValueError(f"request not registered: {request_id}")
    unfinished = [d for d in docs if not d.get("result")]
    for d in unfinished:
        status = ValidationStatus.NEEDS_REVIEW
        result = DocumentResult(
            request_id=request_id,
            document_id=d["document_id"],
            expected_type=d["document_type"],
            status=status,
            reasons=[status_message(status), t("reason.processingError")],
            flags=["processing_error"],
        )
        store.record_result(request_id, d["document_id"], result)
        common.publish_document(result, d["document_type"], live=False)
    completed_at = now_iso()
    states = [views.document_state(d) for d in store.query_request(request_id)[1]]
    counts = views.summary_counts(states)
    store.update_request(request_id, status="COMPLETED", completed_at=completed_at, counts=counts)
    by_agent = sum(
        1 for d in docs if (d.get("result") or {}).get("layerDecided") == DecisionLayer.AGENT.value
    )
    if not failed and not unfinished and meta.get("submitted_at") and by_agent:
        seconds = (
            datetime.fromisoformat(completed_at) - datetime.fromisoformat(meta["submitted_at"])
        ).total_seconds()
        store.record_processing_time(seconds, by_agent)
    # a Step Functions retry does not publish the request event twice
    if store.claim_once(request_id, "request_event_at"):
        try:
            common.publish_request(request_id, counts, failed=failed or bool(unfinished))
        except Exception:
            store.release_claim(request_id, "request_event_at")
            raise
    summary = {"requestId": request_id, "documents": len(docs), "toReview": len(unfinished)}
    common.log(LOG, "finalize", failed=failed, **summary)
    return summary


def handler(event: dict, _context=None) -> dict:
    action, request_id = event["action"], event["requestId"]
    if action == "prepare":
        return prepare(request_id)
    if action == "finalize":
        return finalize(request_id, failed=bool(event.get("failed")))
    raise ValueError(f"unknown action: {action}")
