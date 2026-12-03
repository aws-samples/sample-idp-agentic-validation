# SPDX-License-Identifier: Apache-2.0
"""Admin API Lambda (portal). Cognito authorizer + the `admins` group on EVERY route.

Document types, samples (folder upload → presigned PUTs → commit: fingerprints, KB metadata and
ingestion), the service IdP (SSM + write-only secret), notifications, branding and the
"Probar validación" routes (`/admin/test/...`, the service routes with the admin as owner).
"""

from __future__ import annotations

import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import urllib.parse
import urllib.request
from collections.abc import Callable
from functools import lru_cache
from typing import Literal

import boto3
from botocore.exceptions import ClientError
from pydantic import Field

from docval.api import http, service
from docval.api.http import ApiError
from docval.auth import (
    Auth0Provider,
    ClientSecret,
    CognitoProvider,
    InvalidToken,
    allowed_issuers,
    check_allowed,
    dump_config,
    parse_config,
    verify_token,
)
from docval.catalog import DocumentType
from docval.handlers import common
from docval.models import ApiModel
from docval.settings import LOGO_PATH_RE, BrandingSettings, NotificationSettings

LOG = common.logger("admin")


def _audit(actor: str, action: str, **fields) -> None:
    """Who changed what (T012, T021): ids and counts only, never content or secrets."""
    common.log(LOG, "admin change", actor=actor, action=action, **fields)


MAX_SAMPLES_PER_TYPE = 50
MAX_SAMPLE_MB = 20
SAMPLE_MAX_BYTES = MAX_SAMPLE_MB * 1024 * 1024
SAMPLES_PREFIX = "samples/"
KINDS = ("TEMPLATE", "EXAMPLE")
LOGO_MAX_BYTES = 512 * 1024
LOGO_MAX_SIDE = 4096
LOGO_STAGING_KEY = "branding/pending/logo"
# Detected format -> (extension, content type). SVG is not accepted (same-origin script risk).
LOGO_FORMATS = {
    "PNG": ("png", "image/png"),
    "JPEG": ("jpg", "image/jpeg"),
    "WEBP": ("webp", "image/webp"),
}
SYNC_KEY = {"pk": "SETTINGS", "sk": "kb-sync"}
BINDING_KEY = {"pk": "SETTINGS", "sk": "auth-binding"}  # token host the stored secret belongs to
MAX_TOKEN_RESPONSE_BYTES = 64 * 1024


# --- clients -------------------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _s3():
    return boto3.client("s3", config=common.BOTO)


@lru_cache(maxsize=1)
def _ssm():
    return boto3.client("ssm", config=common.BOTO)


@lru_cache(maxsize=1)
def _secrets():
    return boto3.client("secretsmanager", config=common.BOTO)


@lru_cache(maxsize=1)
def _bedrock_agent():
    return boto3.client("bedrock-agent", config=common.BOTO)


def _samples_bucket() -> str:
    return common.env("SAMPLES_BUCKET_NAME")


# --- bodies --------------------------------------------------------------------------------------
class SampleFile(ApiModel):
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["TEMPLATE", "EXAMPLE"]
    size: int = Field(ge=1, le=MAX_SAMPLE_MB * 1024 * 1024)


class SampleUploadBody(ApiModel):
    files: list[SampleFile] = Field(min_length=1, max_length=MAX_SAMPLES_PER_TYPE)


class LogoUploadBody(ApiModel):
    content_type: Literal["image/png", "image/jpeg", "image/webp"]
    size: int = Field(ge=1, le=LOGO_MAX_BYTES)


class AuthSettingsBody(ApiModel):
    config: CognitoProvider | Auth0Provider = Field(discriminator="provider")
    secret: ClientSecret | None = None  # write-only
    clear_secret: bool = False


# --- document types ------------------------------------------------------------------------------
def list_types(_event: dict, _owner: str) -> dict:
    catalog = common.catalog_source().load()
    return http.response(200, {"types": [t.model_dump(by_alias=True) for t in catalog.types]})


def put_type(event: dict, owner: str) -> dict:
    type_id = http.path_id(event, "typeId")
    doc_type: DocumentType = http.body(event, DocumentType)
    if doc_type.id != type_id:
        raise ApiError(400, "VALIDATION_ERROR", [http.detail("id", "invalid")])
    try:
        common.catalog_source().upsert(doc_type)
    except ValueError as exc:  # whole-catalog validation (alternatives, limit)
        raise ApiError(400, "VALIDATION_ERROR", [http.detail("body", "invalid")]) from exc
    _audit(owner, "put_type", type_id=type_id)
    return http.response(200, doc_type.model_dump(by_alias=True))


def delete_type(event: dict, owner: str) -> dict:
    type_id = http.path_id(event, "typeId")
    _type_or_404(type_id)
    if common.store().has_active_documents(type_id):  # T020: nothing changes on refusal
        raise ApiError(409, "CONFLICT")
    try:
        common.catalog_source().delete(type_id)
    except KeyError as exc:
        raise ApiError(404, "NOT_FOUND") from exc
    except ValueError as exc:  # another type still accepts it as an alternative
        raise ApiError(409, "CONFLICT") from exc
    keys = [s["key"] for s in _list_samples(type_id)]
    keys += [f"{k}.metadata.json" for k in keys] + [f"fingerprints/{type_id}.json"]
    for i in range(0, len(keys), 1000):
        _s3().delete_objects(
            Bucket=_samples_bucket(),
            Delete={"Objects": [{"Key": k} for k in keys[i : i + 1000]], "Quiet": True},
        )
    _audit(owner, "delete_type", type_id=type_id, objects=len(keys))
    return http.response(200, {"deleted": type_id, "ingestion": _start_ingestion()})


# --- samples -------------------------------------------------------------------------------------
def _type_or_404(type_id: str) -> DocumentType:
    try:
        return common.catalog_source().load().get(type_id)
    except KeyError as exc:
        raise ApiError(404, "NOT_FOUND") from exc


def _safe_name(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]", "_", name.replace("\\", "/").rsplit("/", 1)[-1])
    base = base.strip("._") or "sample"
    stem = base[:-4] if base.lower().endswith(".pdf") else base
    return f"{stem[-116:]}.pdf"


def _list_samples(type_id: str) -> list[dict]:
    out = []
    paginator = _s3().get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=_samples_bucket(), Prefix=f"{SAMPLES_PREFIX}{type_id}/"):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if not key.endswith(".pdf"):
                continue
            kind = key.split("/")[2]
            out.append(
                {
                    "key": key,
                    "kind": kind,
                    "name": key.rsplit("/", 1)[-1],
                    "size": obj["Size"],
                    "lastModified": obj["LastModified"].isoformat(),
                }
            )
    return out


def list_samples(event: dict, _owner: str) -> dict:
    type_id = http.path_id(event, "typeId")
    _type_or_404(type_id)
    return http.response(200, {"samples": _list_samples(type_id)})


def upload_samples(event: dict, owner: str) -> dict:
    type_id = http.path_id(event, "typeId")
    _type_or_404(type_id)
    body: SampleUploadBody = http.body(event, SampleUploadBody)
    existing = {s["key"] for s in _list_samples(type_id)}
    keys = [f"{SAMPLES_PREFIX}{type_id}/{f.kind}/{_safe_name(f.name)}" for f in body.files]
    if len(existing | set(keys)) > MAX_SAMPLES_PER_TYPE:
        raise ApiError(409, "LIMIT_EXCEEDED")
    uploads = [
        {
            "name": f.name,
            "key": key,
            "kind": f.kind,
            "upload": service.presigned_put(_samples_bucket(), key, SAMPLE_MAX_BYTES),
        }
        for f, key in zip(body.files, keys, strict=True)
    ]
    _audit(owner, "upload_samples", type_id=type_id, files=len(uploads))
    return http.response(200, {"files": uploads})


def delete_sample(event: dict, owner: str) -> dict:
    type_id = http.path_id(event, "typeId")
    key = http.query(event, "key") or ""
    pattern = rf"^{SAMPLES_PREFIX}{re.escape(type_id)}/(TEMPLATE|EXAMPLE)/[A-Za-z0-9._-]+\.pdf$"
    if not re.match(pattern, key):
        raise ApiError(400, "VALIDATION_ERROR", [http.detail("key", "string_pattern_mismatch")])
    _s3().delete_objects(
        Bucket=_samples_bucket(),
        Delete={"Objects": [{"Key": key}, {"Key": f"{key}.metadata.json"}], "Quiet": True},
    )
    _audit(owner, "delete_sample", type_id=type_id, key=key)
    return http.response(200, {"deleted": key})


def commit_samples(event: dict, owner: str) -> dict:
    """Fingerprints of the TEMPLATE samples + KB metadata of every sample + KB ingestion."""
    from docval.fastgate import fingerprint_from_pdf
    from docval.fastgate.fingerprints import dump_type_fingerprints
    from docval.fastgate.pdfio import UnreadablePdf, open_pdf

    type_id = http.path_id(event, "typeId")
    _type_or_404(type_id)
    bucket, s3 = _samples_bucket(), _s3()
    fingerprints, failures, samples = [], [], []
    max_pages = common.fastgate_settings().max_pages_hard
    for sample in _list_samples(type_id):
        try:
            if sample["size"] > SAMPLE_MAX_BYTES:  # decided from the listing, before any download
                raise UnreadablePdf("TOO_LARGE", f"{sample['size']} bytes")
            data = s3.get_object(Bucket=bucket, Key=sample["key"])["Body"].read()
            open_pdf(data, SAMPLE_MAX_BYTES, max_pages).close()
        except UnreadablePdf as exc:  # never keep a file the pipeline cannot read
            s3.delete_objects(
                Bucket=bucket,
                Delete={
                    "Objects": [{"Key": sample["key"]}, {"Key": f"{sample['key']}.metadata.json"}],
                    "Quiet": True,
                },
            )
            failures.append({"key": sample["key"], "error": exc.code})
            common.log(LOG, "sample rejected", key=sample["key"], error=exc.code)
            continue
        samples.append(sample)
        common.log(
            LOG, "sample checked", key=sample["key"], sha256=hashlib.sha256(data).hexdigest()
        )
        meta = {"metadataAttributes": {"documentType": type_id, "kind": sample["kind"]}}
        s3.put_object(
            Bucket=bucket,
            Key=f"{sample['key']}.metadata.json",
            Body=json.dumps(meta).encode(),
            ContentType="application/json",
            **_sse(),
        )
        if sample["kind"] != "TEMPLATE":
            continue
        try:
            fp = fingerprint_from_pdf(
                data, f"{type_id}/{sample['name']}", sample["key"], common.ocr()
            )
            fingerprints.append(fp)
        except Exception as exc:  # one bad sample (EmptyTemplate) does not stop the others
            failures.append({"key": sample["key"], "error": type(exc).__name__})
    s3.put_object(
        Bucket=bucket,
        Key=f"fingerprints/{type_id}.json",
        Body=dump_type_fingerprints(type_id, fingerprints).encode("utf-8"),
        ContentType="application/json",
        **_sse(),
    )
    common.log(
        LOG,
        "commit",
        actor=owner,
        type_id=type_id,
        samples=len(samples),
        examples=sum(1 for x in samples if x["kind"] == "EXAMPLE"),
        templates_count=sum(1 for x in samples if x["kind"] == "TEMPLATE"),
        templates=len(fingerprints),
        failures=len(failures),
    )
    return http.response(
        200,
        {
            "samples": len(samples),
            "fingerprints": [f.template_id for f in fingerprints],
            "failures": failures,
            "ingestion": _start_ingestion(),
        },
    )


def _sse() -> dict:
    key = os.environ.get("KMS_KEY_ARN")
    return {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": key} if key else {}


def _start_ingestion() -> str:
    """STARTED, QUEUED (one is running: the status route starts it later) or DISABLED."""
    kb, ds = os.environ.get("KNOWLEDGE_BASE_ID"), os.environ.get("DATA_SOURCE_ID")
    if not kb or not ds:
        return "DISABLED"
    try:
        _bedrock_agent().start_ingestion_job(knowledgeBaseId=kb, dataSourceId=ds)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("ConflictException", "ThrottlingException"):
            raise
        common.config_table().put_item(Item={**SYNC_KEY, "pending": True})
        return "QUEUED"
    common.config_table().delete_item(Key=SYNC_KEY)
    return "STARTED"


def kb_status(_event: dict, _owner: str) -> dict:
    kb, ds = os.environ.get("KNOWLEDGE_BASE_ID"), os.environ.get("DATA_SOURCE_ID")
    if not kb or not ds:
        return http.response(200, {"enabled": False, "pendingSync": False, "jobs": []})
    resp = _bedrock_agent().list_ingestion_jobs(
        knowledgeBaseId=kb,
        dataSourceId=ds,
        sortBy={"attribute": "STARTED_AT", "order": "DESCENDING"},
        maxResults=5,
    )
    jobs = [
        {
            "id": j["ingestionJobId"],
            "status": j["status"],
            "startedAt": j["startedAt"].isoformat(),
            "updatedAt": j["updatedAt"].isoformat(),
            "statistics": j.get("statistics", {}),
        }
        for j in resp.get("ingestionJobSummaries", [])
    ]
    running = any(j["status"] in ("STARTING", "IN_PROGRESS", "STOPPING") for j in jobs)
    pending = bool(common.config_table().get_item(Key=SYNC_KEY).get("Item"))
    if pending and not running:  # the queued sync runs now
        pending = _start_ingestion() == "QUEUED"
    return http.response(200, {"enabled": True, "pendingSync": pending, "jobs": jobs})


# --- service IdP ---------------------------------------------------------------------------------
def _read_secret() -> ClientSecret | None:
    try:
        raw = _secrets().get_secret_value(SecretId=common.env("AUTH_SECRET_ID"))["SecretString"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] in (
            "ResourceNotFoundException",
            "InvalidRequestException",
        ):
            return None
        raise
    data = json.loads(raw or "{}")
    return ClientSecret.model_validate(data) if data.get("clientSecret") else None


def get_auth(_event: dict, _owner: str) -> dict:
    try:
        raw = _ssm().get_parameter(Name=common.env("AUTH_CONFIG_PARAMETER"))["Parameter"]["Value"]
        config = json.loads(dump_config(parse_config(raw)))
    except (ClientError, ValueError):
        config = None
    secret = _read_secret()
    return http.response(
        200,
        {
            "config": config,
            "hasSecret": secret is not None,
            "testClientId": secret.client_id if secret else None,  # the id is not secret
            "allowedIssuers": allowed_issuers(),
        },
    )


def _token_host(config: CognitoProvider | Auth0Provider) -> str | None:
    return urllib.parse.urlsplit(config.token_url).hostname if config.token_url else None


def put_auth(event: dict, owner: str) -> dict:
    body: AuthSettingsBody = http.body(event, AuthSettingsBody)
    try:
        check_allowed(body.config)
    except ValueError as exc:  # message = field key (issuerNotAllowed | tokenHostNotAllowed)
        raise ApiError(400, "VALIDATION_ERROR", [http.detail("config", str(exc))]) from exc
    _ssm().put_parameter(
        Name=common.env("AUTH_CONFIG_PARAMETER"),
        Value=dump_config(body.config),
        Type="String",  # public data (issuer, audience, client ids): the secret is not here
        Overwrite=True,
    )
    if body.secret is not None:
        _secrets().put_secret_value(
            SecretId=common.env("AUTH_SECRET_ID"),
            SecretString=body.secret.model_dump_json(by_alias=True),
        )
        host = _token_host(body.config)
        if host:  # the secret is only ever sent to the host it was saved for
            common.config_table().put_item(Item={**BINDING_KEY, "tokenHost": host})
    elif body.clear_secret:
        _secrets().put_secret_value(SecretId=common.env("AUTH_SECRET_ID"), SecretString="{}")
        common.config_table().delete_item(Key=BINDING_KEY)
    common.log(
        LOG,
        "auth settings",
        actor=owner,
        provider=body.config.provider,
        issuer=body.config.issuer,
        secret_changed=body.secret is not None,
    )
    return get_auth(event, owner)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 3xx from the token endpoint is an error: the secret must not travel to another host."""

    def redirect_request(self, *_args, **_kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class BlockedAddress(Exception):
    """The token host resolves to a non-public address."""


def _assert_public_host(host: str) -> None:
    for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise BlockedAddress(host)


def _request_token(config: CognitoProvider | Auth0Provider, secret: ClientSecret) -> str:
    if isinstance(config, Auth0Provider):
        url = config.token_url
        payload = {
            "client_id": secret.client_id,
            "client_secret": secret.client_secret,
            "audience": config.audience,
            "grant_type": "client_credentials",
        }
        data = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
    else:
        if not config.token_url:
            raise ApiError(400, "VALIDATION_ERROR", [http.detail("config.tokenDomain", "missing")])
        url = config.token_url
        data = urllib.parse.urlencode(
            {"grant_type": "client_credentials", "scope": config.required_scope}
        ).encode()
        basic = base64.b64encode(f"{secret.client_id}:{secret.client_secret}".encode()).decode()
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {basic}",
        }
    _assert_public_host(urllib.parse.urlsplit(url).hostname or "")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")  # noqa: S310 - https only
    with _OPENER.open(req, timeout=10) as resp:
        raw = resp.read(MAX_TOKEN_RESPONSE_BYTES + 1)
    if len(raw) > MAX_TOKEN_RESPONSE_BYTES:
        raise ValueError("token response too large")
    return json.loads(raw)["access_token"]


def test_auth(_event: dict, owner: str) -> dict:
    """Gets a real token with the stored test client and verifies it like the authorizer does."""
    try:
        raw = _ssm().get_parameter(Name=common.env("AUTH_CONFIG_PARAMETER"))["Parameter"]["Value"]
        config = parse_config(raw)
    except (ClientError, ValueError):
        return http.response(200, {"ok": False, "step": "config"})
    secret = _read_secret()
    if secret is None:
        return http.response(200, {"ok": False, "step": "secret"})
    binding = common.config_table().get_item(Key=BINDING_KEY).get("Item")
    if binding and binding.get("tokenHost") != _token_host(config):
        return _test_result(
            owner, config, {"ok": False, "step": "config", "error": "tokenHostChanged"}
        )
    try:
        token = _request_token(config, secret)
    except ApiError:
        raise
    except Exception as exc:
        return _test_result(
            owner, config, {"ok": False, "step": "token", "error": type(exc).__name__}
        )
    try:
        principal = verify_token(token, config)
    except InvalidToken as exc:
        return _test_result(owner, config, {"ok": False, "step": "verify", "error": str(exc)})
    return _test_result(
        owner, config, {"ok": True, "provider": config.provider, "clientId": principal.client_id}
    )


def _test_result(owner: str, config: CognitoProvider | Auth0Provider, result: dict) -> dict:
    common.log(
        LOG,
        "auth test",
        actor=owner,
        provider=config.provider,
        ok=result["ok"],
        step=result.get("step"),
        error=result.get("error"),
    )
    return http.response(200, result)


# --- notifications and branding ------------------------------------------------------------------
def _settings_routes(model) -> tuple[Callable, Callable]:
    def get(_event: dict, _owner: str) -> dict:
        return http.response(200, common.settings_store().get(model).model_dump(by_alias=True))

    def put(event: dict, owner: str) -> dict:
        value = http.body(event, model)
        common.settings_store().put(value)
        _audit(owner, f"put_{model.__name__}")
        return http.response(200, value.model_dump(by_alias=True))

    return get, put


get_notifications, put_notifications = _settings_routes(NotificationSettings)


def get_branding(_event: dict, _owner: str) -> dict:
    return http.response(
        200, common.settings_store().get(BrandingSettings).model_dump(by_alias=True)
    )


def put_branding(event: dict, owner: str) -> dict:
    """Name, color and language. `logoUrl` in the body is ignored (see the logo routes)."""
    value = http.body(event, BrandingSettings)
    current = common.settings_store().get(BrandingSettings)
    value = value.model_copy(update={"logo_url": current.logo_url})
    common.settings_store().put(value)
    _audit(owner, "put_BrandingSettings")
    return http.response(200, value.model_dump(by_alias=True))


# --- branding logo (T021): presigned PUT to staging -> commit validates by content ---------------
def _portal_bucket() -> str:
    bucket = os.environ.get("PORTAL_BUCKET_NAME")
    if not bucket:  # portal.enabled: false
        raise ApiError(409, "CONFLICT")
    return bucket


def create_logo_upload(event: dict, owner: str) -> dict:
    _portal_bucket()
    body: LogoUploadBody = http.body(event, LogoUploadBody)
    upload = service.presigned_put(
        _samples_bucket(), LOGO_STAGING_KEY, LOGO_MAX_BYTES, body.content_type
    )
    _audit(owner, "create_logo_upload", size=body.size)
    return http.response(200, {"upload": upload})


def _drop_staging() -> None:
    _s3().delete_object(Bucket=_samples_bucket(), Key=LOGO_STAGING_KEY)


def _logo_key(logo_url: str | None) -> str | None:
    return logo_url.lstrip("/") if logo_url and LOGO_PATH_RE.match(logo_url) else None


def _invalid_logo(code: str) -> ApiError:
    _drop_staging()
    return ApiError(400, "VALIDATION_ERROR", [http.detail("logo", code)])


def commit_logo(_event: dict, owner: str) -> dict:
    """Checks the staged image by content, stores it as `branding/logo-<hash>.<ext>` and sets it."""
    from PIL import Image

    portal = _portal_bucket()
    s3 = _s3()
    try:
        size = s3.head_object(Bucket=_samples_bucket(), Key=LOGO_STAGING_KEY)["ContentLength"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            raise ApiError(404, "NOT_FOUND") from exc
        raise
    if size > LOGO_MAX_BYTES:  # decided from the metadata, before any download
        raise _invalid_logo("tooLarge")
    data = s3.get_object(Bucket=_samples_bucket(), Key=LOGO_STAGING_KEY)["Body"].read()
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt, (width, height) = img.format or "", img.size
            if fmt not in LOGO_FORMATS:
                raise ValueError("format")
            if max(width, height) > LOGO_MAX_SIDE:
                raise _invalid_logo("tooLarge")
            img.verify()
    except ApiError:
        raise
    except Exception as exc:  # not an image, truncated, decompression bomb...
        raise _invalid_logo("invalidImage") from exc
    ext, content_type = LOGO_FORMATS[fmt]
    digest = hashlib.sha256(data).hexdigest()[:16]
    key = f"branding/logo-{digest}.{ext}"
    s3.put_object(
        Bucket=portal,
        Key=key,
        Body=data,
        ContentType=content_type,
        CacheControl="public, max-age=31536000, immutable",
    )
    settings = common.settings_store()
    current = settings.get(BrandingSettings)
    branding = current.model_copy(update={"logo_url": f"/{key}"})
    settings.put(branding)
    old = _logo_key(current.logo_url)
    if old and old != key:
        s3.delete_object(Bucket=portal, Key=old)
    _drop_staging()
    _audit(owner, "put_logo", sha256=digest, size=size)
    return http.response(200, branding.model_dump(by_alias=True))


def delete_logo(_event: dict, owner: str) -> dict:
    portal = _portal_bucket()
    settings = common.settings_store()
    current = settings.get(BrandingSettings)
    branding = current.model_copy(update={"logo_url": None})
    settings.put(branding)
    old = _logo_key(current.logo_url)
    if old:
        _s3().delete_object(Bucket=portal, Key=old)
    _audit(owner, "delete_logo")
    return http.response(200, branding.model_dump(by_alias=True))


def event_patterns(_event: dict, _owner: str) -> dict:
    """Ready-to-copy EventBridge patterns for each channel (the portal shows them)."""
    from docval import events

    bus = common.env("EVENT_BUS_NAME")
    channels = common.settings_store().get(NotificationSettings).channels
    return http.response(
        200,
        {
            "eventBusName": bus,
            "detailTypes": list(events.DETAIL_TYPES),
            "patterns": {
                c: {"source": [events.SOURCE], "detail": {"channels": [c]}} for c in channels
            },
        },
    )


ROUTES: dict[str, service.Route] = {
    "GET /admin/document-types": list_types,
    "PUT /admin/document-types/{typeId}": put_type,
    "DELETE /admin/document-types/{typeId}": delete_type,
    "GET /admin/document-types/{typeId}/samples": list_samples,
    "POST /admin/document-types/{typeId}/samples": upload_samples,
    "DELETE /admin/document-types/{typeId}/samples": delete_sample,
    "POST /admin/document-types/{typeId}/samples/commit": commit_samples,
    "GET /admin/knowledge-base/status": kb_status,
    "GET /admin/settings/auth": get_auth,
    "PUT /admin/settings/auth": put_auth,
    "POST /admin/settings/auth/test": test_auth,
    "GET /admin/settings/notifications": get_notifications,
    "PUT /admin/settings/notifications": put_notifications,
    "GET /admin/settings/notifications/patterns": event_patterns,
    "GET /admin/settings/branding": get_branding,
    "PUT /admin/settings/branding": put_branding,
    "POST /admin/settings/branding/logo": create_logo_upload,
    "DELETE /admin/settings/branding/logo": delete_logo,
    "POST /admin/settings/branding/logo/commit": commit_logo,
    # "Probar validación": the service routes, with the admin as owner
    **{
        f"{route.split(' ', 1)[0]} /admin/test{route.split(' ', 1)[1]}": fn
        for route, fn in service.ROUTES.items()
    },
}


# The IdP settings run in their own Lambda (own role: the only one that reads/writes the SSM
# parameter and the secret). `handler` still serves every route; API Gateway and IAM decide.
AUTH_ROUTES: dict[str, service.Route] = {
    route: fn
    for route, fn in ROUTES.items()
    if route.split(" ", 1)[1].startswith("/admin/settings/auth")
}


def handler(event: dict, _context=None) -> dict:
    return service.run(event, ROUTES.get(http.route_key(event)), http.require_admin)


def auth_handler(event: dict, _context=None) -> dict:
    return service.run(event, AUTH_ROUTES.get(http.route_key(event)), http.require_admin)
