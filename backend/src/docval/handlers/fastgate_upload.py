# SPDX-License-Identifier: Apache-2.0
"""FastGate Lambda: triggered by every uploaded PDF (S3 "Object Created" via EventBridge).

Decides WITHOUT AI whether the document has no content or is unreadable. A rejection is ready at
once (the client sees it when polling) and publishes `idp.document.rejected` (`live=true`). If
the document has content, its extracted text stays in S3 for the agent, and the agent screens it.
"""

from __future__ import annotations

import hashlib
from datetime import datetime

from docval.fastgate import Verdict, fast_gate
from docval.handlers import common
from docval.store import NotRegistered, StaleUpload, parse_upload_key
from docval.validate import gate_result

LOG = common.logger("fastgate")


def handler(event: dict, _context=None) -> dict:
    detail = event.get("detail", {})
    key = detail.get("object", {}).get("key", "")
    ids = parse_upload_key(key)
    if ids is None:
        common.log(LOG, "ignored: key outside the pattern", key_prefix=key.split("/")[0])
        return {"status": "ignored"}
    request_id, document_id = ids
    store = common.store()
    doc = store.get_document(request_id, document_id)
    if doc is None:
        common.log(LOG, "ignored: not registered", request_id=request_id, document_id=document_id)
        return {"status": "not_registered"}
    meta = store.get_request(request_id)
    if meta is not None and meta.get("status") != "CREATED":
        # Late upload with a still valid URL after the submit: a document in process is not touched
        common.log(LOG, "ignored: already submitted", request_id=request_id)
        return {"status": "already_submitted"}

    settings = common.fastgate_settings()
    size = int(detail.get("object", {}).get("size", 0))
    object_ts = datetime.fromisoformat(
        event.get("time", "1970-01-01T00:00:00Z").replace("Z", "+00:00")
    ).timestamp()
    max_bytes = int(common.env("MAX_UPLOAD_BYTES", str(settings.max_file_mb * 1024 * 1024)))
    oversize = size > max_bytes
    if oversize:
        data = b"%PDF-" + b"0" * (max_bytes + 1)  # forces TOO_LARGE without downloading
    else:
        data = store.read_pdf(request_id, document_id)
    g = fast_gate(data, settings, common.ocr(), common.fingerprint_source().load())
    gate_record = g.to_dict()
    if not oversize:
        gate_record["sha256"] = hashlib.sha256(data).hexdigest()  # integrity check (T005)
    store.write_gate(request_id, document_id, gate_record)
    summary = {
        "verdict": g.verdict.value,
        "reason": g.reason.value if g.reason else None,
        "layer": g.layer.value if g.layer else None,
        "pages": g.pages_total,
        "blank_pages": g.blank_pages,
        "ocr_pages": g.ocr_pages,
        "latency_ms": round(g.latency_ms, 1),
    }
    result = None
    screen = g.verdict is Verdict.PASS and common.env("SCREEN_ON_UPLOAD", "false") == "true"
    if g.verdict is not Verdict.PASS:
        result = gate_result(request_id, document_id, doc["document_type"], g)
    try:
        store.record_gate(
            request_id,
            document_id,
            object_ts=object_ts,
            summary=summary,
            result=result,
            screen_pending=screen,
        )
    except StaleUpload:
        common.log(LOG, "discarded: a newer upload exists", request_id=request_id)
        return {"status": "stale"}
    except NotRegistered:
        return {"status": "not_registered"}
    if oversize and store.delete_oversize_pdf(request_id, document_id, max_bytes):
        # S3 enforces the limit in the POST policy; this covers objects written by other means
        common.log(LOG, "deleted: exceeds the maximum size", request_id=request_id, size=size)
    common.log(LOG, "fastgate", request_id=request_id, document_id=document_id, **summary)
    if result is not None:
        common.publish_document(result, doc["document_type"], live=True)
    elif screen:
        common.request_screening(request_id, document_id, object_ts)
    return {"status": summary["verdict"], "requestId": request_id, "documentId": document_id}
