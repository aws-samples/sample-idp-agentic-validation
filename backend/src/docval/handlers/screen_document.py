# SPDX-License-Identifier: Apache-2.0
"""Screening at upload: the agent observes the document as soon as FastGate lets it through.

Triggered by the internal `document.screen` event. Goal: report AT ONCE what FastGate (no AI)
cannot know, such as a meme or a screenshot with text (INVALID_NO_CONTENT / NOT_DOCUMENT).
- It only rejects for "no content". The type is decided after the submit.
- It stores the observation in work/: after the submit, ValidateDocument reuses it and does not
  pay the model again.
- If the document was uploaded again or the request was already submitted, it does nothing.
"""

from __future__ import annotations

from docval.agent import run_to_dict
from docval.fastgate import FastGateResult
from docval.handlers import common
from docval.handlers.validate_document import assessor, decision_settings
from docval.models import ValidationStatus
from docval.store import StaleUpload
from docval.validate import validate_document

LOG = common.logger("screen")


class _Recorder:
    """Keeps the agent's observation to reuse it after the submit."""

    def __init__(self, inner):
        self.inner, self.model_id, self.run = inner, inner.model_id, None

    def assess(self, ctx, expected_type):
        self.run = self.inner.assess(ctx, expected_type)
        return self.run


def handler(event: dict, _context=None) -> dict:
    detail = event.get("detail") or {}
    request_id, document_id = detail.get("requestId"), detail.get("documentId")
    if not request_id or not document_id:
        return {"status": "ignored"}
    store = common.store()
    doc = store.get_document(request_id, document_id)
    ids = {"request_id": request_id, "document_id": document_id}
    if doc is None or doc.get("result") or doc.get("processing_state") != "UPLOADED":
        common.log(LOG, "skipped: nothing to screen", **ids)
        return {"status": "skipped"}
    object_ts = float(doc.get("object_ts", 0))
    if abs(object_ts - float(detail.get("objectTs", object_ts))) > 1e-6:
        common.log(LOG, "skipped: a newer upload exists", **ids)
        return {"status": "stale"}
    meta = store.get_request(request_id)
    if meta is not None and meta.get("status") != "CREATED":
        store.finish_screen(request_id, document_id, object_ts=object_ts)
        return {"status": "already_submitted"}
    raw = store.read_gate(request_id, document_id)
    if raw is None:
        store.finish_screen(request_id, document_id, object_ts=object_ts)
        return {"status": "no_gate"}
    data = store.read_pdf(request_id, document_id)
    if common.content_changed(raw, data):
        store.finish_screen(request_id, document_id, object_ts=object_ts)
        common.log(LOG, "content changed", **ids)
        return {"status": "content_changed"}
    catalog = common.catalog()
    recorder = _Recorder(assessor(catalog))
    result = validate_document(
        data,
        request_id=request_id,
        document_id=document_id,
        expected_type=doc["document_type"],
        catalog=catalog,
        assessor=recorder,
        ocr=common.ocr(),
        fastgate_settings=common.fastgate_settings(),
        decision_settings=decision_settings(),
        gate=FastGateResult.from_dict(raw),
    )
    if recorder.run is not None:
        store.write_observation(
            request_id, document_id, run_to_dict(recorder.run), object_ts=object_ts
        )
    if result.status is not ValidationStatus.INVALID_NO_CONTENT:
        store.finish_screen(request_id, document_id, object_ts=object_ts)
        common.log(LOG, "screened: it is a document", **ids, **(result.usage or {}))
        return {"status": "screened", "requestId": request_id, "documentId": document_id}
    try:
        store.record_screen(request_id, document_id, result, object_ts=object_ts)
    except StaleUpload:
        common.log(LOG, "discarded: the document changed during the screening", **ids)
        return {"status": "stale"}
    common.log(LOG, "screened: no content", **ids, **(result.usage or {}))
    common.publish_document(result, doc["document_type"], live=True)
    return {"status": "rejected", "requestId": request_id, "documentId": document_id}
