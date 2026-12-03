# SPDX-License-Identifier: Apache-2.0
"""Service API Lambda (contract: docs/api/openapi.yaml, service routes).

Each request belongs to the client application that created it (authorizer context); any other
caller gets 404, so existence is not revealed. The admin "Probar validación" screen reuses these
same functions through `/admin/test/...` with the admin as owner (`docval.api.admin`).
This Lambda does not import FastGate or the agent.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import boto3
from botocore.config import Config

from docval.api import http, views
from docval.api.http import ApiError
from docval.api.schemas import MAX_DOCUMENTS, CreateRequestBody, PutDocumentBody
from docval.handlers import common
from docval.store import NotRegistered, QuotaExceeded, RequestConflict, upload_key

LOG = common.logger("api")
UPLOAD_EXPIRES_SECONDS = 900  # 15 min
CONFLICT_STATUS = {"CONFLICT": 409, "ALREADY_SUBMITTED": 409, "LIMIT_EXCEEDED": 409}


@lru_cache(maxsize=1)
def presigner():
    region = os.environ.get("AWS_REGION", "us-east-1")
    return boto3.client(
        "s3",
        region_name=region,
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


@lru_cache(maxsize=1)
def _sfn():
    return boto3.client("stepfunctions", config=common.BOTO)


def presigned_put(
    bucket: str, key: str, max_bytes: int, content_type: str = "application/pdf"
) -> dict:
    """Presigned PUT (SSE-KMS with the project key). The client sends exactly `headers`.

    Used for admin sample (PDF) and logo (image) uploads, size declared in the body.
    Documents use `presigned_post`.
    """
    key_arn = os.environ.get("KMS_KEY_ARN")
    headers = {"Content-Type": content_type}
    params = {"Bucket": bucket, "Key": key, "ContentType": content_type}
    if key_arn:
        headers |= {
            "x-amz-server-side-encryption": "aws:kms",
            "x-amz-server-side-encryption-aws-kms-key-id": key_arn,
        }
        params |= {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": key_arn}
    url = presigner().generate_presigned_url(
        "put_object", Params=params, ExpiresIn=UPLOAD_EXPIRES_SECONDS, HttpMethod="PUT"
    )
    expires = datetime.now(UTC) + timedelta(seconds=UPLOAD_EXPIRES_SECONDS)
    return {
        "url": url,
        "method": "PUT",
        "headers": headers,
        "expiresAt": expires.isoformat(timespec="seconds"),
        "maxBytes": max_bytes,
    }


def presigned_post(bucket: str, key: str) -> dict:
    """Presigned POST form (PDF + SSE-KMS) whose policy makes S3 enforce the size limit."""
    max_bytes = int(common.env("MAX_UPLOAD_BYTES", "104857600"))
    key_arn = os.environ.get("KMS_KEY_ARN")
    fields = {"Content-Type": "application/pdf"}
    conditions: list = [
        {"Content-Type": "application/pdf"},
        ["content-length-range", 1, max_bytes],
    ]
    if key_arn:
        sse = {
            "x-amz-server-side-encryption": "aws:kms",
            "x-amz-server-side-encryption-aws-kms-key-id": key_arn,
        }
        fields |= sse
        conditions += [{k: v} for k, v in sse.items()]
    post = presigner().generate_presigned_post(
        bucket, key, Fields=fields, Conditions=conditions, ExpiresIn=UPLOAD_EXPIRES_SECONDS
    )
    expires = datetime.now(UTC) + timedelta(seconds=UPLOAD_EXPIRES_SECONDS)
    return {
        "url": post["url"],
        "method": "POST",
        "fields": post["fields"],
        "expiresAt": expires.isoformat(timespec="seconds"),
        "maxBytes": max_bytes,
    }


def _upload(request_id: str, document_id: str, document_type: str) -> dict:
    return {
        "documentId": document_id,
        "documentType": document_type,
        "upload": presigned_post(common.env("BUCKET_NAME"), upload_key(request_id, document_id)),
    }


def _owned_request(request_id: str, owner: str) -> tuple[dict, list[dict]]:
    meta, docs = common.store().query_request(request_id)
    if meta is None or meta.get("owner") != owner:
        raise ApiError(404, "NOT_FOUND")
    return meta, docs


def _check_types(types: list[str]) -> None:
    known = set(common.catalog().ids)
    bad = [i for i, t in enumerate(types) if t not in known]
    if bad:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            [http.detail(f"documents.{i}.documentType", "unknownType") for i in bad],
        )


def estimate_seconds(documents_for_agent: int) -> int:
    if documents_for_agent == 0:
        return 5
    per_doc = common.store().seconds_per_document() or float(
        common.env("DEFAULT_SECONDS_PER_DOCUMENT", "20")
    )
    return max(5, math.ceil(per_doc * documents_for_agent))


def _needs_agent(doc: dict) -> bool:
    return not doc.get("result") and (doc.get("gate") or {}).get("verdict") == "PASS"


# --- routes (owner = the caller, already authorized) --------------------------------------------
def list_document_types(_event: dict, _owner: str) -> dict:
    return http.response(200, views.document_types(common.catalog()))


def _quota_limit() -> int | None:
    """Documentos por cliente y día UTC; ausente, vacío o 0 = sin límite."""
    name = "MAX_DOCUMENTS_PER_CLIENT_PER_DAY"
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        limit = int(raw)
    except ValueError:
        limit = -1
    if limit < 0:  # a bad value must not break every request: no limit, and say so
        common.log(LOG, "invalid_quota_limit", variable=name)
        return None
    return limit or None


def _charge(owner: str, units: int) -> str | None:
    """Consume cuota. Devuelve el día cobrado (para reembolsar) o None si no hay límite."""
    limit = _quota_limit()
    if limit is None:
        return None
    day = datetime.now(UTC).strftime("%Y%m%d")
    try:
        common.store().consume_quota(owner, day, units, limit)
    except QuotaExceeded as exc:
        common.log(LOG, "quota_exceeded", owner=owner, limit=limit)
        raise ApiError(429, "QUOTA_EXCEEDED") from exc
    return day


def _refund(owner: str, day: str | None, units: int) -> None:
    if day is not None:
        common.store().refund_quota(owner, day, units)


def create_request(event: dict, owner: str) -> dict:
    request_id = http.path_id(event, "requestId")
    body: CreateRequestBody = http.body(event, CreateRequestBody)
    _check_types([d.document_type for d in body.documents])
    existing = common.store().get_request(request_id)
    retry = existing is not None and existing.get("owner") == owner
    units = len(body.documents)
    day = None if retry else _charge(owner, units)
    try:
        created = common.store().create_request(
            request_id,
            owner=owner,
            body_hash=body.fingerprint(),
            attributes={"external_reference": body.external_reference},
            documents=[d.model_dump() for d in body.documents],
        )
    except Exception:
        _refund(owner, day, units)
        raise
    if not created:
        _refund(owner, day, units)
    meta = common.store().get_request(request_id) or {}
    return http.response(
        201 if created else 200,
        {
            "requestId": request_id,
            "status": meta.get("status", "CREATED"),
            "createdAt": meta.get("created_at"),
            "documents": [
                _upload(request_id, d.document_id, d.document_type) for d in body.documents
            ],
        },
    )


def get_request(event: dict, owner: str) -> dict:
    meta, docs = _owned_request(http.path_id(event, "requestId"), owner)
    return http.response(200, views.request_state(meta, docs))


def put_document(event: dict, owner: str) -> dict:
    request_id, document_id = http.path_id(event, "requestId"), http.path_id(event, "documentId")
    body: PutDocumentBody = http.body(event, PutDocumentBody)
    _check_types([body.document_type])
    _owned_request(request_id, owner)
    day = _charge(owner, 1)
    try:
        common.store().register_document(
            request_id, document_id, body.document_type, body.label, max_documents=MAX_DOCUMENTS
        )
    except NotRegistered as exc:
        _refund(owner, day, 1)
        raise ApiError(404, "NOT_FOUND") from exc
    except Exception:
        _refund(owner, day, 1)
        raise
    return http.response(200, _upload(request_id, document_id, body.document_type))


def get_document(event: dict, owner: str) -> dict:
    request_id, document_id = http.path_id(event, "requestId"), http.path_id(event, "documentId")
    _, docs = _owned_request(request_id, owner)
    doc = next((d for d in docs if d["document_id"] == document_id), None)
    if doc is None:
        raise ApiError(404, "NOT_FOUND")
    return http.response(200, views.document_state(doc))


def submit_request(event: dict, owner: str) -> dict:
    request_id = http.path_id(event, "requestId")
    meta, docs = _owned_request(request_id, owner)
    if meta["status"] != "CREATED":
        raise ApiError(409, "ALREADY_SUBMITTED")
    pending = [d for d in docs if d["processing_state"] == "PENDING_UPLOAD"]
    if pending:
        raise ApiError(
            409, "NOT_UPLOADED", [http.detail(d["document_id"], "notUploaded") for d in pending]
        )
    store = common.store()
    store.mark_submitted(
        request_id, estimated_seconds=estimate_seconds(sum(1 for d in docs if _needs_agent(d)))
    )
    name = f"{re.sub(r'[^A-Za-z0-9_-]', '_', request_id)[:64]}-{int(time.time())}"
    try:
        _sfn().start_execution(
            stateMachineArn=common.env("STATE_MACHINE_ARN"),
            name=name,
            input=json.dumps({"requestId": request_id}),
        )
    except Exception:
        store.revert_submitted(request_id)
        raise
    meta, docs = _owned_request(request_id, owner)
    return http.response(202, views.request_state(meta, docs))


Route = Callable[[dict, str], dict]
ROUTES: dict[str, Route] = {
    "GET /document-types": list_document_types,
    "PUT /requests/{requestId}": create_request,
    "GET /requests/{requestId}": get_request,
    "PUT /requests/{requestId}/documents/{documentId}": put_document,
    "GET /requests/{requestId}/documents/{documentId}": get_document,
    "POST /requests/{requestId}/submit": submit_request,
}


def run(event: dict, fn: Route | None, caller: Callable[[dict], str]) -> dict:
    """Runs a route with uniform errors, a JSON access log and CORS."""
    route = http.route_key(event)
    started = time.perf_counter()
    owner: str | None = None
    try:
        if fn is None:
            raise ApiError(404, "NOT_FOUND")
        owner = caller(event)
        resp = fn(event, owner)
    except ApiError as err:
        resp = http.error(err)
    except RequestConflict as exc:
        resp = http.error(ApiError(CONFLICT_STATUS.get(exc.code, 409), exc.code))
    except Exception:
        LOG.exception("internal error", extra={"fields": {"route": route}})
        resp = http.error(ApiError(500, "INTERNAL"))
    common.log(
        LOG,
        "api",
        route=route,
        owner=owner,
        status=resp["statusCode"],
        request_id=(event.get("pathParameters") or {}).get("requestId"),
        latency_ms=round((time.perf_counter() - started) * 1000, 1),
    )
    return http.add_cors(resp, event)


def handler(event: dict, _context=None) -> dict:
    return run(event, ROUTES.get(http.route_key(event)), http.service_caller)
