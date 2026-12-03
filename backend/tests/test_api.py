# SPDX-License-Identifier: Apache-2.0
"""Service API + processing handlers end to end, against moto (no real AWS)."""

from __future__ import annotations

import base64
import json
import logging
import threading

import boto3
import pytest
from conftest import DOCS_BUCKET, REQUESTS_TABLE
from pdfs import LETTER_LINES, blank_pdf, text_pdf

from docval import events, messages
from docval.agent import FakeAssessor
from docval.api import service
from docval.fastgate import FastGateSettings
from docval.handlers import common, fastgate_upload, screen_document, validate_document, workflow
from docval.store import upload_key

APP = {"clientId": "app-1", "sub": "app-1"}


def call(
    method: str, resource: str, path: dict | None = None, body=None, ctx=APP
) -> tuple[int, dict]:
    event = {
        "httpMethod": method,
        "resource": resource,
        "pathParameters": path or {},
        "body": json.dumps(body) if body is not None else None,
        "requestContext": {"authorizer": ctx},
        "headers": {"Origin": "https://portal.test"},
    }
    resp = service.handler(event)
    return resp["statusCode"], json.loads(resp["body"])


CREATE = {
    "externalReference": "CASE-1",
    "documents": [
        {"documentId": "D1", "documentType": "ACCOUNT_STATEMENT", "label": "mayo"},
        {"documentId": "D2", "documentType": "AUDIT_REPORT"},
    ],
}


@pytest.fixture
def api(catalog_in_dynamo, monkeypatch):
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(events, "put_event", lambda c, bus, src, dt, d: sent.append((dt, d)))
    started: list[dict] = []

    class Sfn:
        def start_execution(self, **kw):
            started.append(kw)

    monkeypatch.setattr(service, "_sfn", lambda: Sfn())
    monkeypatch.setenv("STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123456789012:stateMachine:x")
    return {"events": sent, "started": started}


def test_requires_an_identity(api):
    status, body = call("GET", "/document-types", ctx={})
    assert (status, body["error"]["code"]) == (401, "UNAUTHORIZED")


def test_document_types(api):
    status, body = call("GET", "/document-types")
    assert status == 200
    audit = next(t for t in body["types"] if t["id"] == "AUDIT_REPORT")
    assert audit["labels"]["en"] == "Audit report" and "indicators" not in audit


def test_create_is_idempotent_and_owned(api):
    status, body = call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)
    assert status == 201 and len(body["documents"]) == 2
    upload = body["documents"][0]["upload"]
    assert upload["method"] == "POST" and upload["fields"]["Content-Type"] == "application/pdf"
    assert upload["maxBytes"] == 104857600 and upload["url"].startswith("https://")
    assert call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)[0] == 200
    other = {**CREATE, "externalReference": "CASE-2"}
    assert call("PUT", "/requests/{requestId}", {"requestId": "R1"}, other)[0] == 409
    # another client application never sees it
    stranger = {"clientId": "app-2", "sub": "app-2"}
    assert call("GET", "/requests/{requestId}", {"requestId": "R1"}, ctx=stranger)[0] == 404
    status, state = call("GET", "/requests/{requestId}", {"requestId": "R1"})
    assert (state["status"], state["externalReference"], state["summary"]["pending"]) == (
        "CREATED",
        "CASE-1",
        2,
    )


def test_validation_errors(api):
    bad = {"documents": [{"documentId": "D1", "documentType": "UNKNOWN_TYPE"}]}
    status, body = call("PUT", "/requests/{requestId}", {"requestId": "R1"}, bad)
    assert status == 400 and body["error"]["details"][0]["field"] == "documents.0.documentType"
    assert call("PUT", "/requests/{requestId}", {"requestId": "bad id!"}, CREATE)[0] == 400
    many = {
        "documents": [{"documentId": f"D{i}", "documentType": "AUDIT_REPORT"} for i in range(21)]
    }
    assert call("PUT", "/requests/{requestId}", {"requestId": "R1"}, many)[0] == 400
    extra = {**CREATE, "unexpected": True}
    assert call("PUT", "/requests/{requestId}", {"requestId": "R1"}, extra)[0] == 400


def _upload(request_id: str, document_id: str, data: bytes, ts: str = "2026-11-26T10:00:00Z"):
    boto3.client("s3").put_object(
        Bucket=DOCS_BUCKET, Key=upload_key(request_id, document_id), Body=data
    )
    event = {
        "time": ts,
        "detail": {"object": {"key": upload_key(request_id, document_id), "size": len(data)}},
    }
    return fastgate_upload.handler(event)


def test_full_flow(api, monkeypatch):
    call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)
    status, body = call("POST", "/requests/{requestId}/submit", {"requestId": "R1"})
    assert (status, body["error"]["code"]) == (409, "NOT_UPLOADED")

    # D1 has content (passes FastGate), D2 is blank (live rejection + event)
    assert _upload("R1", "D1", text_pdf(LETTER_LINES))["status"] == "PASS"
    assert _upload("R1", "D2", blank_pdf(2))["status"] == "NO_CONTENT"
    assert api["events"][-1][0] == "idp.document.rejected" and api["events"][-1][1]["live"]
    _, state = call("GET", "/requests/{requestId}", {"requestId": "R1"})
    d2 = state["documents"][1]
    assert (d2["outcome"], d2["isValid"], d2["reason"], d2["message"]) == (
        "REJECTED",
        False,
        "BLANK_PAGE",
        "El documento está en blanco.",
    )

    status, state = call("POST", "/requests/{requestId}/submit", {"requestId": "R1"})
    assert status == 202 and state["status"] == "PROCESSING"
    assert state["estimatedCompletionSeconds"] == 20  # 1 document for the agent, no history
    assert json.loads(api["started"][0]["input"]) == {"requestId": "R1"}

    # the workflow: prepare → validate (fake agent) → finalize
    monkeypatch.setattr(validate_document, "assessor", lambda catalog: FakeAssessor(catalog))
    prepared = workflow.handler({"action": "prepare", "requestId": "R1"})
    assert prepared["documents"] == [{"requestId": "R1", "documentId": "D1"}]
    out = validate_document.handler(prepared["documents"][0])
    assert out == {"documentId": "D1", "status": "VALID"}
    workflow.handler({"action": "finalize", "requestId": "R1"})
    workflow.handler({"action": "finalize", "requestId": "R1"})  # a retry does not repeat it

    _, state = call("GET", "/requests/{requestId}", {"requestId": "R1"})
    assert state["status"] == "COMPLETED"
    assert state["summary"] == {
        "total": 2,
        "approved": 1,
        "rejected": 1,
        "needsReview": 0,
        "pending": 0,
    }
    d1 = state["documents"][0]
    assert d1["detail"]["decidedBy"] == "AGENT" and d1["extraction"]["summary"]
    types = [dt for dt, _ in api["events"]]
    assert types.count("idp.request.completed") == 1 and "idp.document.approved" in types


def test_finalize_after_error_sends_to_review(api):
    call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)
    _upload("R1", "D1", text_pdf(LETTER_LINES))
    _upload("R1", "D2", text_pdf(LETTER_LINES))
    call("POST", "/requests/{requestId}/submit", {"requestId": "R1"})
    workflow.handler({"action": "prepare", "requestId": "R1"})
    workflow.handler({"action": "finalize", "requestId": "R1", "failed": True})
    _, state = call("GET", "/requests/{requestId}", {"requestId": "R1"})
    assert state["summary"]["needsReview"] == 2
    assert state["documents"][0]["detail"]["flags"] == ["processing_error"]
    assert [dt for dt, _ in api["events"]][-1] == "idp.request.failed"


def test_resubmit_and_limits(api):
    call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)
    _upload("R1", "D2", blank_pdf(1))
    path = {"requestId": "R1", "documentId": "D2"}
    status, body = call(
        "PUT",
        "/requests/{requestId}/documents/{documentId}",
        path,
        {"documentType": "AUDIT_REPORT"},
    )
    assert status == 200 and body["upload"]["url"].startswith("https://")
    status, doc = call("GET", "/requests/{requestId}/documents/{documentId}", path)
    assert (doc["processingState"], doc["outcome"]) == ("PENDING_UPLOAD", "PENDING")


def _policy(upload: dict) -> list:
    return json.loads(base64.b64decode(upload["fields"]["policy"]))["conditions"]


def test_presigned_post_policy_has_size_condition(api, monkeypatch):
    key_arn = "arn:aws:kms:us-east-1:123456789012:key/k1"
    monkeypatch.setenv("KMS_KEY_ARN", key_arn)
    upload = call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)[1]["documents"][0][
        "upload"
    ]
    conditions = _policy(upload)
    assert ["content-length-range", 1, 104857600] in conditions
    assert {"Content-Type": "application/pdf"} in conditions
    assert {"x-amz-server-side-encryption": "aws:kms"} in conditions
    assert {"x-amz-server-side-encryption-aws-kms-key-id": key_arn} in conditions
    assert upload["fields"]["x-amz-server-side-encryption-aws-kms-key-id"] == key_arn
    assert upload["fields"]["key"] == upload_key("R1", "D1")


def test_configured_upload_limit_is_honored(api, monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "5242880")
    upload = call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)[1]["documents"][0][
        "upload"
    ]
    assert ["content-length-range", 1, 5242880] in _policy(upload)
    assert upload["maxBytes"] == 5242880


def test_fastgate_rejects_object_over_the_limit(api, monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_BYTES", str(1024 * 1024))
    monkeypatch.setattr(common, "fastgate_settings", lambda: FastGateSettings(max_file_mb=1))
    call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)
    out = _upload("R1", "D1", b"%PDF-1.4" + b"0" * (2 * 1024 * 1024))
    assert out["status"] == "UNREADABLE"
    gate = common.store().read_gate("R1", "D1")
    assert gate["unreadable_code"] == "TOO_LARGE"
    s3 = boto3.client("s3")
    keys = s3.list_objects_v2(Bucket=DOCS_BUCKET, Prefix=upload_key("R1", "D1")).get("Contents")
    assert not keys


def test_uploads_outside_the_pattern_are_ignored(api):
    event = {
        "time": "2026-11-26T10:00:00Z",
        "detail": {"object": {"key": "other/x.pdf", "size": 1}},
    }
    assert fastgate_upload.handler(event)["status"] == "ignored"
    assert _upload("NOPE", "D1", blank_pdf(1))["status"] == "not_registered"


def test_cors_only_for_allowed_origins(api, monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", '["https://portal.test"]')
    event = {
        "httpMethod": "GET",
        "resource": "/document-types",
        "requestContext": {"authorizer": APP},
        "headers": {"Origin": "https://portal.test"},
    }
    assert service.handler(event)["headers"]["Access-Control-Allow-Origin"] == "https://portal.test"
    event["headers"]["Origin"] = "https://evil.test"
    assert "Access-Control-Allow-Origin" not in service.handler(event)["headers"]
    common.log(common.logger("t"), "ok")


STRANGER = {"clientId": "app-2", "sub": "app-2"}
DOC_PATH = {"requestId": "R1", "documentId": "D1"}


def test_api_log_has_the_owner(api, monkeypatch):
    records: list[tuple[str, dict]] = []
    monkeypatch.setattr(common, "log", lambda lg, msg, **f: records.append((msg, f)))
    call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)
    call("GET", "/requests/{requestId}", {"requestId": "R1"}, ctx=STRANGER)
    call("GET", "/document-types", ctx={})  # no identity: logged without owner
    owners = [f["owner"] for m, f in records if m == "api"]
    assert owners == ["app:app-1", "app:app-2", None]


def test_foreign_owner_never_reaches_another_clients_request(api):
    call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)
    _upload("R1", "D1", text_pdf(LETTER_LINES))
    before = call("GET", "/requests/{requestId}", {"requestId": "R1"})[1]
    attempts = [
        # T003: the 409 on a foreign create is the accepted existence signal (ADR 0007)
        (("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE), {409}),
        (
            (
                "PUT",
                "/requests/{requestId}/documents/{documentId}",
                DOC_PATH,
                {"documentType": "AUDIT_REPORT"},
            ),
            {404},
        ),
        (("POST", "/requests/{requestId}/submit", {"requestId": "R1"}, None), {404}),
        (("GET", "/requests/{requestId}/documents/{documentId}", DOC_PATH, None), {404}),
        (("GET", "/requests/{requestId}", {"requestId": "R1"}, None), {404}),
    ]
    for args, allowed in attempts:
        status, body = call(*args, ctx=STRANGER)
        assert status in allowed, (args[:2], status)
        text = json.dumps(body)
        for private in ("CASE-1", "ACCOUNT_STATEMENT", "mayo", "PASS", "PENDING"):
            assert private not in text, (args[:2], private)
    assert call("GET", "/requests/{requestId}", {"requestId": "R1"})[1] == before
    assert call("GET", "/requests/{requestId}", {"requestId": "R1"})[1]["status"] == "CREATED"


def test_parallel_submit_starts_exactly_once(api):
    call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)
    _upload("R1", "D1", text_pdf(LETTER_LINES))
    _upload("R1", "D2", blank_pdf(1))
    barrier, statuses = threading.Barrier(2), []

    def submit():
        barrier.wait()
        statuses.append(call("POST", "/requests/{requestId}/submit", {"requestId": "R1"})[0])

    threads = [threading.Thread(target=submit) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(statuses) == [202, 409]
    assert len(api["started"]) == 1


def test_full_flow_logs_no_document_content(api, monkeypatch):
    """T013: logs carry ids and counters, never extracted data, text or labels."""
    lines: list[str] = []
    original = logging.Logger.callHandlers
    formatter = common._JsonFormatter()

    def spy(self, record):
        lines.append(formatter.format(record))
        original(self, record)

    monkeypatch.setattr(logging.Logger, "callHandlers", spy)
    test_full_flow(api, monkeypatch)
    state = call("GET", "/requests/{requestId}", {"requestId": "R1"})[1]
    extraction = state["documents"][0]["extraction"]
    assert extraction["summary"]
    private = [
        "Ana Rivera Torres",
        "Monte Verde",
        "TEST-****1234",
        "15,000.10",
        extraction["summary"],
        "mayo",  # document label chosen by the client
        "CASE-1",  # external reference chosen by the client
    ]
    log_text = "\n".join(lines)
    assert '"msg": "api"' in log_text  # the capture works
    for value in private:
        assert value not in log_text, value


class _NoCallAssessor(FakeAssessor):
    def assess(self, ctx, expected_type):
        raise AssertionError("the agent must not be called")


def _replaced_after_gate(api, monkeypatch, *, drop_sha: bool = False):
    monkeypatch.setattr(common, "request_screening", lambda *a, **k: None)
    monkeypatch.setenv("SCREEN_ON_UPLOAD", "true")
    call("PUT", "/requests/{requestId}", {"requestId": "R1"}, CREATE)
    assert _upload("R1", "D1", text_pdf(LETTER_LINES))["status"] == "PASS"
    s3 = boto3.client("s3")
    gate = common.store().read_gate("R1", "D1")
    assert len(gate["sha256"]) == 64
    if drop_sha:
        del gate["sha256"]
        common.store().write_gate("R1", "D1", gate)
    s3.put_object(
        Bucket=DOCS_BUCKET,
        Key=upload_key("R1", "D1"),
        Body=text_pdf(LETTER_LINES, extra=["changed after the check"]),
    )


def test_replaced_object_goes_to_review_without_the_agent(api, monkeypatch):
    _replaced_after_gate(api, monkeypatch)
    monkeypatch.setattr(validate_document, "assessor", lambda catalog: _NoCallAssessor(catalog))
    doc = common.store().get_document("R1", "D1")
    out = screen_document.handler(
        {"detail": {"requestId": "R1", "documentId": "D1", "objectTs": doc["object_ts"]}}
    )
    assert out == {"status": "content_changed"}
    assert _upload("R1", "D2", text_pdf(LETTER_LINES))["status"] == "PASS"
    call("POST", "/requests/{requestId}/submit", {"requestId": "R1"})
    prepared = workflow.handler({"action": "prepare", "requestId": "R1"})
    out = validate_document.handler({"requestId": "R1", "documentId": "D1"})
    assert out == {"documentId": "D1", "status": "NEEDS_REVIEW"}
    assert prepared["documents"]
    result = common.store().get_document("R1", "D1")["result"]
    assert "content_changed" in result["flags"]
    assert api["events"][-1][0] == "idp.document.needs_review"


def test_gate_record_without_sha256_validates_as_before(api, monkeypatch):
    _replaced_after_gate(api, monkeypatch, drop_sha=True)
    _upload("R1", "D2", text_pdf(LETTER_LINES))
    call("POST", "/requests/{requestId}/submit", {"requestId": "R1"})
    monkeypatch.setattr(validate_document, "assessor", lambda catalog: FakeAssessor(catalog))
    out = validate_document.handler({"requestId": "R1", "documentId": "D1"})
    assert out["status"] == "VALID"


# --- daily quota per client id ---------------------------------------------------------------
BASE = "/requests/{requestId}"
DOC = "/requests/{requestId}/documents/{documentId}"


def _body(n: int) -> dict:
    return {
        "documents": [{"documentId": f"D{i}", "documentType": "AUDIT_REPORT"} for i in range(n)]
    }


def _used(owner: str = "app:app-1") -> int:
    table = boto3.resource("dynamodb").Table(REQUESTS_TABLE)
    items = table.query(
        KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": f"QUOTA#{owner}"}
    )["Items"]
    return int(sum(i["used"] for i in items))


def test_quota_blocks_the_client_that_exceeds_it_and_only_that_one(api, monkeypatch):
    monkeypatch.setenv("MAX_DOCUMENTS_PER_CLIENT_PER_DAY", "3")
    assert call("PUT", BASE, {"requestId": "R1"}, _body(3))[0] == 201
    status, body = call("PUT", DOC, {"requestId": "R1", "documentId": "D9"}, _doc("AUDIT_REPORT"))
    assert (status, body["error"]["code"]) == (429, "QUOTA_EXCEEDED")
    assert body["error"]["message"] == messages.t("error.QUOTA_EXCEEDED")
    assert call("PUT", BASE, {"requestId": "R2"}, _body(1))[0] == 429
    other = {"clientId": "app-2", "sub": "app-2"}
    assert call("PUT", BASE, {"requestId": "R3"}, _body(3), ctx=other)[0] == 201


def _doc(document_type: str) -> dict:
    return {"documentType": document_type}


@pytest.mark.parametrize("value", [None, "", "0"])
def test_quota_is_off_without_a_limit_and_does_not_touch_dynamo(api, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("MAX_DOCUMENTS_PER_CLIENT_PER_DAY", raising=False)
    else:
        monkeypatch.setenv("MAX_DOCUMENTS_PER_CLIENT_PER_DAY", value)
    assert call("PUT", BASE, {"requestId": "R1"}, _body(20))[0] == 201
    assert _used() == 0


@pytest.mark.parametrize(
    ("value", "expected"),
    [("abc", None), ("-5", None), ("", None), ("0", None), ("7", 7), ("1.5", None), (" 12 ", 12)],
)
def test_quota_limit_never_raises_on_a_bad_value(monkeypatch, value, expected):
    monkeypatch.setenv("MAX_DOCUMENTS_PER_CLIENT_PER_DAY", value)
    assert service._quota_limit() == expected


def test_a_non_numeric_quota_does_not_break_requests(api, monkeypatch):
    monkeypatch.setenv("MAX_DOCUMENTS_PER_CLIENT_PER_DAY", "abc")
    assert call("PUT", BASE, {"requestId": "R1"}, _body(2))[0] == 201
    assert _used() == 0


def test_idempotent_retry_does_not_consume_and_failed_create_refunds(api, monkeypatch):
    monkeypatch.setenv("MAX_DOCUMENTS_PER_CLIENT_PER_DAY", "5")
    assert call("PUT", BASE, {"requestId": "R1"}, _body(2))[0] == 201
    assert call("PUT", BASE, {"requestId": "R1"}, _body(2))[0] == 200
    assert _used() == 2
    assert call("PUT", BASE, {"requestId": "R1"}, _body(3))[0] == 409  # different body
    assert _used() == 2
    stranger = {"clientId": "app-2", "sub": "app-2"}
    assert call("PUT", BASE, {"requestId": "R1"}, _body(2), ctx=stranger)[0] == 409
    assert _used("app:app-2") == 0


def test_put_document_charges_one_and_refunds_when_the_request_is_full(api, monkeypatch):
    monkeypatch.setenv("MAX_DOCUMENTS_PER_CLIENT_PER_DAY", "50")
    call("PUT", BASE, {"requestId": "R1"}, _body(19))
    assert call("PUT", DOC, {"requestId": "R1", "documentId": "X1"}, _doc("AUDIT_REPORT"))[0] == 200
    assert _used() == 20
    full = call("PUT", DOC, {"requestId": "R1", "documentId": "X2"}, _doc("AUDIT_REPORT"))
    assert full[0] == 409
    assert _used() == 20


def test_quota_parallel_calls_never_exceed_the_limit(api, monkeypatch):
    monkeypatch.setenv("MAX_DOCUMENTS_PER_CLIENT_PER_DAY", "4")
    call("PUT", BASE, {"requestId": "R1"}, _body(1))
    statuses: list[int] = []

    def put(i: int) -> None:
        statuses.append(
            call("PUT", DOC, {"requestId": "R1", "documentId": f"P{i}"}, _doc("AUDIT_REPORT"))[0]
        )

    threads = [threading.Thread(target=put, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert statuses.count(200) == 3 and statuses.count(429) == 7
    assert _used() == 4
