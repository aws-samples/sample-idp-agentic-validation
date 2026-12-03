# SPDX-License-Identifier: Apache-2.0
import time

import boto3
import pytest
from conftest import DOCS_BUCKET, REQUESTS_TABLE

from docval.models import DocumentResult, ValidationStatus
from docval.store import (
    NotRegistered,
    QuotaExceeded,
    RequestConflict,
    StaleUpload,
    Store,
    parse_upload_key,
    upload_key,
)


@pytest.fixture
def store(aws):
    return Store(boto3.resource("dynamodb").Table(REQUESTS_TABLE), boto3.client("s3"), DOCS_BUCKET)


def _create(store, request_id="R1", body_hash="h1", owner="app-1", n=2):
    docs = [{"document_id": f"D{i}", "document_type": "AUDIT_REPORT"} for i in range(n)]
    return store.create_request(
        request_id, owner=owner, body_hash=body_hash, attributes={}, documents=docs
    )


def _result(doc="D0", status=ValidationStatus.VALID) -> DocumentResult:
    return DocumentResult(
        request_id="R1",
        document_id=doc,
        expected_type="AUDIT_REPORT",
        status=status,
        type_confidence=0.9,
    )


def test_keys():
    assert upload_key("R1", "D1") == "requests/R1/D1.pdf"
    assert parse_upload_key("requests/R1/D1.pdf") == ("R1", "D1")
    assert parse_upload_key("requests/R1/../x.pdf") is None


def test_create_is_idempotent_and_detects_conflicts(store):
    assert _create(store) is True
    assert _create(store) is False  # same body and owner: retry
    with pytest.raises(RequestConflict) as exc:
        _create(store, body_hash="other")
    assert exc.value.code == "CONFLICT"
    with pytest.raises(RequestConflict):
        _create(store, owner="app-2")
    meta, docs = store.query_request("R1")
    assert meta["status"] == "CREATED" and [d["document_id"] for d in docs] == ["D0", "D1"]


def test_register_document_limit_and_state(store):
    _create(store, n=2)
    with pytest.raises(RequestConflict) as exc:
        store.register_document("R1", "D9", "AUDIT_REPORT", None, max_documents=2)
    assert exc.value.code == "LIMIT_EXCEEDED"
    store.register_document("R1", "D1", "MEETING_MINUTES", "otra", max_documents=2)  # resubmit
    assert store.get_document("R1", "D1")["document_type"] == "MEETING_MINUTES"
    with pytest.raises(NotRegistered):
        store.register_document("NOPE", "D1", "AUDIT_REPORT", None, max_documents=20)
    store.mark_submitted("R1", estimated_seconds=30)
    with pytest.raises(RequestConflict) as exc:
        store.register_document("R1", "D1", "AUDIT_REPORT", None, max_documents=2)
    assert exc.value.code == "ALREADY_SUBMITTED"


def test_gate_and_result(store):
    _create(store)
    store.record_gate(
        "R1", "D0", object_ts=10.0, summary={"verdict": "PASS"}, result=None, screen_pending=True
    )
    doc = store.get_document("R1", "D0")
    assert (doc["processing_state"], doc["screen_pending"]) == ("UPLOADED", True)
    with pytest.raises(StaleUpload):  # an older upload cannot overwrite a newer verdict
        store.record_gate("R1", "D0", object_ts=5.0, summary={}, result=None)
    with pytest.raises(NotRegistered):
        store.record_gate("R1", "D7", object_ts=1.0, summary={}, result=None)
    store.record_result("R1", "D0", _result())
    doc = store.get_document("R1", "D0")
    assert doc["result"]["typeConfidence"] == 0.9  # camelCase, like the API
    assert DocumentResult.model_validate(doc["result"]).status is ValidationStatus.VALID


def test_submit_revert_and_claims(store):
    _create(store)
    store.mark_submitted("R1", estimated_seconds=40)
    with pytest.raises(RequestConflict):
        store.mark_submitted("R1", estimated_seconds=40)
    store.revert_submitted("R1")
    assert store.get_request("R1")["status"] == "CREATED"
    assert store.claim_once("R1", "completed_event_at") is True
    assert store.claim_once("R1", "completed_event_at") is False


def test_processing_time_stats(store):
    assert store.seconds_per_document() is None
    store.record_processing_time(60, 3)
    store.record_processing_time(30, 3)
    assert store.seconds_per_document() == 15.0


def test_gate_and_observation_json(store):
    _create(store)
    store.write_gate("R1", "D0", {"verdict": "PASS"})
    assert store.read_gate("R1", "D0") == {"verdict": "PASS"}
    assert store.read_gate("R1", "D1") is None
    store.write_observation("R1", "D0", {"model_id": "m"}, object_ts=3.0)
    assert store.read_observation("R1", "D0", object_ts=3.0) == {"model_id": "m"}
    assert store.read_observation("R1", "D0", object_ts=4.0) is None  # from an older upload


def test_quota_counter_limits_refunds_and_expires(store):
    store.consume_quota("app-1", "20260101", 3, 5)
    store.consume_quota("app-1", "20260101", 2, 5)
    with pytest.raises(QuotaExceeded):
        store.consume_quota("app-1", "20260101", 1, 5)
    store.refund_quota("app-1", "20260101", 2)
    store.consume_quota("app-1", "20260101", 2, 5)
    store.refund_quota("app-1", "20260101", 50)  # more than used: ignored
    item = store.table.get_item(Key={"pk": "QUOTA#app-1", "sk": "DAY#20260101"})["Item"]
    assert item["used"] == 5 and item["ttl"] > time.time()
    with pytest.raises(QuotaExceeded):
        store.consume_quota("app-1", "20260102", 6, 5)  # more than the whole limit
    store.consume_quota("app-1", "20260102", 5, 5)  # another day starts at zero


def _doc_state(store, request_id: str, document_type: str, state: str) -> None:
    store.table.put_item(
        Item={
            "pk": f"REQ#{request_id}",
            "sk": "DOC#D1",
            "document_type": document_type,
            "processing_state": state,
        }
    )


def test_has_active_documents_only_counts_processing_of_that_type(store):
    assert not store.has_active_documents("AUDIT_REPORT")
    _doc_state(store, "R1", "AUDIT_REPORT", "UPLOADED")
    _doc_state(store, "R2", "OTHER", "PROCESSING")
    assert not store.has_active_documents("AUDIT_REPORT")
    _doc_state(store, "R3", "AUDIT_REPORT", "PROCESSING")
    assert store.has_active_documents("AUDIT_REPORT")


def test_has_active_documents_pages_and_fails_open_at_the_cap(store, monkeypatch, caplog):
    import docval.store as store_module

    monkeypatch.setattr(store_module, "SCAN_PAGE_SIZE", 1)
    for i in range(3):
        _doc_state(store, f"R{i}", "OTHER", "COMPLETED")
    _doc_state(store, "R9", "AUDIT_REPORT", "PROCESSING")
    assert store.has_active_documents("AUDIT_REPORT")  # found across several pages
    monkeypatch.setattr(store_module, "SCAN_MAX_PAGES", 1)
    with caplog.at_level("WARNING"):
        assert not store.has_active_documents("AUDIT_REPORT")
    assert "page cap" in caplog.text
