# SPDX-License-Identifier: Apache-2.0
"""Admin API against moto, with stubs for Bedrock Agent and the token endpoint."""

from __future__ import annotations

import io
import json
import re
from datetime import UTC, datetime

import boto3
import pytest
from botocore.exceptions import ClientError
from conftest import SAMPLES_BUCKET
from pdfs import FILLED_VALUES, TEMPLATE_LINES, text_pdf
from PIL import Image

from docval.api import admin
from docval.auth import InvalidToken, Principal

ADMIN = {"claims": {"sub": "admin-1", "cognito:groups": "admins"}}
DUMMY_SECRET = "s3cr3t-value"  # pragma: allowlist secret  # nosec B105
SECRET_ID, PARAM = "docval/test/auth/service-client", "/docval/test/auth/service"


class BedrockAgent:
    def __init__(self):
        self.started, self.busy = 0, False

    def start_ingestion_job(self, **kw):
        if self.busy:
            raise ClientError({"Error": {"Code": "ConflictException", "Message": "busy"}}, "Start")
        self.started += 1

    def list_ingestion_jobs(self, **kw):
        now = datetime.now(UTC)
        status = "IN_PROGRESS" if self.busy else "COMPLETE"
        return {
            "ingestionJobSummaries": [
                {"ingestionJobId": "j1", "status": status, "startedAt": now, "updatedAt": now}
            ]
        }


@pytest.fixture
def env(catalog_in_dynamo, monkeypatch):
    monkeypatch.setenv("AUTH_CONFIG_PARAMETER", PARAM)
    monkeypatch.setenv("AUTH_SECRET_ID", SECRET_ID)
    monkeypatch.setenv("KNOWLEDGE_BASE_ID", "KB1")
    monkeypatch.setenv("DATA_SOURCE_ID", "DS1")
    boto3.client("secretsmanager").create_secret(Name=SECRET_ID, SecretString="{}")
    for fn in (admin._s3, admin._ssm, admin._secrets):
        fn.cache_clear()
    agent = BedrockAgent()
    monkeypatch.setattr(admin, "_bedrock_agent", lambda: agent)
    monkeypatch.setattr(admin.common, "ocr", lambda: None)
    return agent


def call(method, resource, path=None, body=None, ctx=ADMIN, query=None):
    event = {
        "httpMethod": method,
        "resource": resource,
        "pathParameters": path or {},
        "queryStringParameters": query,
        "body": json.dumps(body) if body is not None else None,
        "requestContext": {"authorizer": ctx},
    }
    resp = admin.handler(event)
    return resp["statusCode"], json.loads(resp["body"])


def test_admin_group_is_required(env):
    assert call("GET", "/admin/document-types", ctx={})[0] == 401
    user = {"claims": {"sub": "u1", "cognito:groups": "readers"}}
    assert call("GET", "/admin/document-types", ctx=user)[0] == 403


def test_document_types_crud(env):
    status, body = call("GET", "/admin/document-types")
    assert status == 200 and "indicators" in body["types"][0]
    new = {
        "id": "SUPPLIER_FORM",
        "labels": {"es": "Registro de proveedor", "en": "Supplier form"},
        "description": {"es": "Formulario de registro", "en": "Registration form"},
        "indicators": ["razón social"],
        "extractionFields": [{"name": "taxId", "description": "Identificación tributaria"}],
    }
    assert call("PUT", "/admin/document-types/{typeId}", {"typeId": "SUPPLIER_FORM"}, new)[0] == 200
    mismatch = call("PUT", "/admin/document-types/{typeId}", {"typeId": "OTHER_ID"}, new)
    assert mismatch[0] == 400
    bad_alt = {**new, "acceptedAlternatives": ["NOPE"]}
    assert (
        call("PUT", "/admin/document-types/{typeId}", {"typeId": "SUPPLIER_FORM"}, bad_alt)[0]
        == 400
    )
    # AUDIT_REPORT is an alternative of FINANCIAL_STATEMENT: it cannot be deleted
    assert call("DELETE", "/admin/document-types/{typeId}", {"typeId": "AUDIT_REPORT"})[0] == 409
    status, body = call("DELETE", "/admin/document-types/{typeId}", {"typeId": "SUPPLIER_FORM"})
    assert (status, body["ingestion"]) == (200, "STARTED")


def test_samples_upload_commit_and_kb(env):
    path = {"typeId": "AUDIT_REPORT"}
    files = {
        "files": [
            {"name": "plantillas/form vacío.pdf", "kind": "TEMPLATE", "size": 1000},
            {"name": "ejemplos/lleno.PDF", "kind": "EXAMPLE", "size": 2000},
        ]
    }
    status, body = call("POST", "/admin/document-types/{typeId}/samples", path, files)
    assert status == 200
    upload = body["files"][0]["upload"]
    assert (upload["method"], upload["maxBytes"]) == ("PUT", 20971520)
    keys = [f["key"] for f in body["files"]]
    assert keys == [
        "samples/AUDIT_REPORT/TEMPLATE/form_vac_o.pdf",
        "samples/AUDIT_REPORT/EXAMPLE/lleno.pdf",
    ]
    s3 = boto3.client("s3")
    s3.put_object(Bucket=SAMPLES_BUCKET, Key=keys[0], Body=text_pdf(TEMPLATE_LINES))
    s3.put_object(
        Bucket=SAMPLES_BUCKET, Key=keys[1], Body=text_pdf(TEMPLATE_LINES, extra=FILLED_VALUES)
    )

    status, body = call("POST", "/admin/document-types/{typeId}/samples/commit", path)
    assert (status, body["fingerprints"], body["ingestion"]) == (
        200,
        ["AUDIT_REPORT/form_vac_o.pdf"],
        "STARTED",
    )
    meta = json.loads(
        s3.get_object(Bucket=SAMPLES_BUCKET, Key=f"{keys[1]}.metadata.json")["Body"].read()
    )
    assert meta == {"metadataAttributes": {"documentType": "AUDIT_REPORT", "kind": "EXAMPLE"}}
    fps = json.loads(
        s3.get_object(Bucket=SAMPLES_BUCKET, Key="fingerprints/AUDIT_REPORT.json")["Body"].read()
    )
    assert fps["templates"][0]["templateId"] == "AUDIT_REPORT/form_vac_o.pdf"

    # an ingestion is running: the next commit is queued and the status route starts it later
    env.busy = True
    assert (
        call("POST", "/admin/document-types/{typeId}/samples/commit", path)[1]["ingestion"]
        == "QUEUED"
    )
    assert call("GET", "/admin/knowledge-base/status")[1]["pendingSync"] is True
    env.busy = False
    status, body = call("GET", "/admin/knowledge-base/status")
    assert body["pendingSync"] is False and env.started == 2

    status, body = call("GET", "/admin/document-types/{typeId}/samples", path)
    assert [s["kind"] for s in body["samples"]] == ["EXAMPLE", "TEMPLATE"]
    status, _ = call(
        "DELETE", "/admin/document-types/{typeId}/samples", path, query={"key": keys[1]}
    )
    assert status == 200
    bad = call("DELETE", "/admin/document-types/{typeId}/samples", path, query={"key": "../x.pdf"})
    assert bad[0] == 400


def test_sample_limits(env):
    path = {"typeId": "AUDIT_REPORT"}
    too_big = {"files": [{"name": "a.pdf", "kind": "EXAMPLE", "size": 21 * 1024 * 1024}]}
    assert call("POST", "/admin/document-types/{typeId}/samples", path, too_big)[0] == 400
    many = {"files": [{"name": f"{i}.pdf", "kind": "EXAMPLE", "size": 10} for i in range(51)]}
    assert call("POST", "/admin/document-types/{typeId}/samples", path, many)[0] == 400
    s3 = boto3.client("s3")
    for i in range(49):
        s3.put_object(Bucket=SAMPLES_BUCKET, Key=f"samples/AUDIT_REPORT/EXAMPLE/{i}.pdf", Body=b"x")
    two = {
        "files": [
            {"name": "x1.pdf", "kind": "EXAMPLE", "size": 10},
            {"name": "x2.pdf", "kind": "EXAMPLE", "size": 10},
        ]
    }
    assert call("POST", "/admin/document-types/{typeId}/samples", path, two)[1]["error"][
        "code"
    ] == ("LIMIT_EXCEEDED")
    assert call("POST", "/admin/document-types/{typeId}/samples", {"typeId": "NOPE"}, two)[0] == 404


AUTH0 = {
    "provider": "auth0",
    "domain": "tenant.us.auth0.com",
    "audience": "https://api.test",
    "requiredScope": "validate:documents",
}


def test_auth_settings_secret_is_write_only(env):
    assert call("GET", "/admin/settings/auth")[1] == {
        "config": None,
        "hasSecret": False,
        "testClientId": None,
        "allowedIssuers": [],
    }
    body = {
        "config": AUTH0,
        "secret": {"clientId": "abc", "clientSecret": DUMMY_SECRET},
    }
    status, out = call("PUT", "/admin/settings/auth", body=body)
    assert status == 200 and out["hasSecret"] and out["testClientId"] == "abc"
    assert DUMMY_SECRET not in json.dumps(out)
    assert DUMMY_SECRET not in json.dumps(call("GET", "/admin/settings/auth")[1])
    stored = boto3.client("ssm").get_parameter(Name=PARAM)["Parameter"]["Value"]
    assert json.loads(stored)["domain"] == "tenant.us.auth0.com" and "s3cr3t" not in stored
    # switching to an existing Cognito pool needs no redeploy: same parameter
    cognito = {
        "provider": "cognito",
        "userPoolId": "us-east-1_Abc123",
        "allowedClientIds": ["client1"],
        "requiredScope": "docval/validate",
    }
    assert call("PUT", "/admin/settings/auth", body={"config": cognito})[1]["hasSecret"] is True
    assert (
        call("PUT", "/admin/settings/auth", body={"config": cognito, "clearSecret": True})[1][
            "hasSecret"
        ]
        is False
    )
    bad = {"config": {**AUTH0, "domain": "169.254.169.254"}}
    assert call("PUT", "/admin/settings/auth", body=bad)[0] == 400


def test_auth_connection_test(env, monkeypatch):
    assert call("POST", "/admin/settings/auth/test")[1] == {"ok": False, "step": "config"}
    call("PUT", "/admin/settings/auth", body={"config": AUTH0})
    assert call("POST", "/admin/settings/auth/test")[1] == {"ok": False, "step": "secret"}
    call(
        "PUT",
        "/admin/settings/auth",
        body={"config": AUTH0, "secret": {"clientId": "abc", "clientSecret": "x"}},
    )
    monkeypatch.setattr(admin, "_request_token", lambda config, client: "tok")
    monkeypatch.setattr(
        admin, "verify_token", lambda token, config: Principal("abc", "abc@clients")
    )
    assert call("POST", "/admin/settings/auth/test")[1] == {
        "ok": True,
        "provider": "auth0",
        "clientId": "abc",
    }

    def deny(token, config):
        raise InvalidToken("missing scope")

    monkeypatch.setattr(admin, "verify_token", deny)
    assert call("POST", "/admin/settings/auth/test")[1]["step"] == "verify"


def test_notifications_branding_and_patterns(env):
    settings = {"channels": ["ses", "whatsapp"], "routes": {"rejected": ["whatsapp"]}}
    assert call("PUT", "/admin/settings/notifications", body=settings)[0] == 200
    assert call("GET", "/admin/settings/notifications")[1]["routes"] == {"rejected": ["whatsapp"]}
    bad = {"channels": ["ses"], "routes": {"rejected": ["sms"]}}
    assert call("PUT", "/admin/settings/notifications", body=bad)[0] == 400
    _, patterns = call("GET", "/admin/settings/notifications/patterns")
    assert patterns["patterns"]["whatsapp"] == {
        "source": ["docval"],
        "detail": {"channels": ["whatsapp"]},
    }
    assert "idp.document.rejected" in patterns["detailTypes"]
    brand = {"name": "Banco Demo", "primaryColor": "#112233", "defaultLanguage": "en"}
    assert call("PUT", "/admin/settings/branding", body=brand)[1]["name"] == "Banco Demo"


def test_test_routes_count_the_quota_under_the_admin_owner(env, monkeypatch):
    monkeypatch.setenv("MAX_DOCUMENTS_PER_CLIENT_PER_DAY", "1")
    body = {"documents": [{"documentId": "D1", "documentType": "AUDIT_REPORT"}]}
    assert call("PUT", "/admin/test/requests/{requestId}", {"requestId": "Q1"}, body)[0] == 201
    status, err = call("PUT", "/admin/test/requests/{requestId}", {"requestId": "Q2"}, body)
    assert (status, err["error"]["code"]) == (429, "QUOTA_EXCEEDED")
    other_admin = {"claims": {"sub": "admin-2", "cognito:groups": "admins"}}
    path = {"requestId": "Q3"}
    assert call("PUT", "/admin/test/requests/{requestId}", path, body, ctx=other_admin)[0] == 201


def test_test_routes_reuse_the_service_with_the_admin_as_owner(env):
    body = {"documents": [{"documentId": "D1", "documentType": "AUDIT_REPORT"}]}
    status, created = call("PUT", "/admin/test/requests/{requestId}", {"requestId": "T1"}, body)
    assert status == 201 and created["documents"][0]["upload"]["url"]
    assert call("GET", "/admin/test/requests/{requestId}", {"requestId": "T1"})[0] == 200
    other_admin = {"claims": {"sub": "admin-2", "cognito:groups": "admins"}}
    assert (
        call("GET", "/admin/test/requests/{requestId}", {"requestId": "T1"}, ctx=other_admin)[0]
        == 404
    )
    assert call("GET", "/admin/test/document-types")[0] == 200


COGNITO = {
    "provider": "cognito",
    "userPoolId": "us-east-1_Abc123",
    "allowedClientIds": ["client1"],
    "requiredScope": "docval/validate",
}
OWN_DOMAIN = "my-pool.auth.us-east-1.amazoncognito.com"
SECRET_BODY = {"clientId": "abc", "clientSecret": DUMMY_SECRET}


def _stored_param():
    try:
        return boto3.client("ssm").get_parameter(Name=PARAM)["Parameter"]["Value"]
    except ClientError:
        return None


def test_issuer_outside_allowlist_is_rejected_and_not_written(env, monkeypatch):
    monkeypatch.setenv("AUTH_ALLOWED_ISSUERS", json.dumps(["https://tenant.us.auth0.com/"]))
    other = {**AUTH0, "domain": "attacker.us.auth0.com"}
    status, out = call("PUT", "/admin/settings/auth", body={"config": other})
    assert status == 400 and out["error"]["details"][0]["field"] == "config"
    assert _stored_param() is None
    assert call("PUT", "/admin/settings/auth", body={"config": AUTH0})[1]["allowedIssuers"] == [
        "https://tenant.us.auth0.com/"
    ]
    assert call("PUT", "/admin/settings/auth", body={"config": COGNITO})[0] == 400


def test_empty_allowlist_still_saves(env):
    assert call("PUT", "/admin/settings/auth", body={"config": AUTH0})[0] == 200
    assert _stored_param() is not None


@pytest.mark.parametrize(
    "domain",
    ["my-pool.auth.eu-west-1.amazoncognito.com", "login.attacker.example.com"],
)
def test_cognito_token_domain_must_belong_to_the_pool_region(env, domain):
    status, out = call(
        "PUT", "/admin/settings/auth", body={"config": {**COGNITO, "tokenDomain": domain}}
    )
    assert status == 400 and out["error"]["details"][0]["message"]
    assert _stored_param() is None


def test_cognito_custom_token_host_needs_the_allowlist(env, monkeypatch):
    config = {**COGNITO, "tokenDomain": "login.example.com"}
    assert call("PUT", "/admin/settings/auth", body={"config": config})[0] == 400
    monkeypatch.setenv("AUTH_ALLOWED_TOKEN_HOSTS", json.dumps(["login.example.com"]))
    assert call("PUT", "/admin/settings/auth", body={"config": config})[0] == 200
    own = {**COGNITO, "tokenDomain": OWN_DOMAIN}
    assert call("PUT", "/admin/settings/auth", body={"config": own})[0] == 200


class _Response:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]


def test_token_request_does_not_follow_redirects(monkeypatch):
    import http.server
    import threading

    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/second")
            self.end_headers()

        def log_message(self, *_):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(admin, "_assert_public_host", lambda host: None)
    config = admin.Auth0Provider.model_validate({**AUTH0})
    monkeypatch.setattr(
        type(config), "token_url", f"http://127.0.0.1:{server.server_port}/oauth/token"
    )
    try:
        with pytest.raises(Exception, match="302"):
            admin._request_token(config, admin.ClientSecret(client_id="abc", client_secret="x"))  # nosec B106
    finally:
        server.shutdown()
    assert hits == ["/oauth/token"]  # the redirect target was never requested


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "10.0.0.1"])
def test_token_host_resolving_to_a_non_public_address_is_refused(monkeypatch, address):
    monkeypatch.setattr(
        admin.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (address, 443))]
    )
    opened = []
    monkeypatch.setattr(admin._OPENER, "open", lambda *a, **k: opened.append(a))
    config = admin.Auth0Provider.model_validate({**AUTH0})
    with pytest.raises(admin.BlockedAddress):
        admin._request_token(config, admin.ClientSecret(client_id="abc", client_secret="x"))  # nosec B106
    assert opened == []


def test_token_response_is_capped(monkeypatch):
    monkeypatch.setattr(admin, "_assert_public_host", lambda host: None)
    huge = b"x" * (admin.MAX_TOKEN_RESPONSE_BYTES + 10)
    monkeypatch.setattr(admin._OPENER, "open", lambda *a, **k: _Response(huge))
    config = admin.Auth0Provider.model_validate({**AUTH0})
    with pytest.raises(ValueError, match="too large"):
        admin._request_token(config, admin.ClientSecret(client_id="abc", client_secret="x"))  # nosec B106


def test_changed_token_host_sends_nothing(env, monkeypatch):
    call("PUT", "/admin/settings/auth", body={"config": AUTH0, "secret": SECRET_BODY})
    sent = []
    monkeypatch.setattr(admin, "_request_token", lambda config, client: sent.append(client))
    call("PUT", "/admin/settings/auth", body={"config": {**AUTH0, "domain": "other.us.auth0.com"}})
    assert call("POST", "/admin/settings/auth/test")[1] == {
        "ok": False,
        "step": "config",
        "error": "tokenHostChanged",
    }
    assert sent == []
    # saving the secret again rebinds it to the new host; clearing it removes the binding
    call(
        "PUT",
        "/admin/settings/auth",
        body={"config": {**AUTH0, "domain": "other.us.auth0.com"}, "secret": SECRET_BODY},
    )
    monkeypatch.setattr(admin, "_request_token", lambda config, client: "tok")
    monkeypatch.setattr(admin, "verify_token", lambda token, config: Principal("abc", "abc@c"))
    assert call("POST", "/admin/settings/auth/test")[1]["ok"] is True
    call("PUT", "/admin/settings/auth", body={"config": AUTH0, "clearSecret": True})
    assert admin.common.config_table().get_item(Key=admin.BINDING_KEY).get("Item") is None


def test_legacy_secret_without_binding_still_works(env, monkeypatch):
    call("PUT", "/admin/settings/auth", body={"config": AUTH0, "secret": SECRET_BODY})
    admin.common.config_table().delete_item(Key=admin.BINDING_KEY)
    monkeypatch.setattr(admin, "_request_token", lambda config, client: "tok")
    monkeypatch.setattr(admin, "verify_token", lambda token, config: Principal("abc", "abc@c"))
    assert call("POST", "/admin/settings/auth/test")[1]["ok"] is True


def test_actor_is_logged_and_the_secret_never_is(env, monkeypatch):
    records = []
    monkeypatch.setattr(admin.common, "log", lambda lg, msg, **f: records.append((msg, f)))
    call("PUT", "/admin/settings/auth", body={"config": AUTH0, "secret": SECRET_BODY})

    def boom(config, client):
        raise RuntimeError(f"failed with {client.client_secret}")

    monkeypatch.setattr(admin, "_request_token", boom)
    assert call("POST", "/admin/settings/auth/test")[1]["step"] == "token"
    msgs = [m for m, _ in records]
    assert "auth settings" in msgs and "auth test" in msgs
    assert all(f["actor"] == "admin:admin-1" for m, f in records if m.startswith("auth "))
    assert DUMMY_SECRET not in json.dumps(records, default=str)


def _records(monkeypatch):
    records: list[tuple[str, dict]] = []
    monkeypatch.setattr(admin.common, "log", lambda lg, msg, **f: records.append((msg, f)))
    return records


LOGO = "/admin/settings/branding/logo"
LOGO_STAGING = admin.LOGO_STAGING_KEY
PORTAL_BUCKET = "portal-bucket"
HASHED = re.compile(r"^/branding/logo-[0-9a-f]{16}\.png$")


@pytest.fixture
def portal(env, monkeypatch):
    monkeypatch.setenv("PORTAL_BUCKET_NAME", PORTAL_BUCKET)
    boto3.client("s3").create_bucket(Bucket=PORTAL_BUCKET)


def _image(fmt: str, size=(8, 8)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "#336699").save(out, format=fmt)
    return out.getvalue()


def test_every_state_changing_route_logs_the_actor(env, portal, monkeypatch):
    records = _records(monkeypatch)
    _put(LOGO_STAGING, _image("PNG"))
    type_body = {
        "id": "MY_TYPE",
        "labels": {"es": "Mi tipo", "en": "My type"},
        "description": {"es": "Descripción", "en": "Description"},
        "indicators": ["indicador"],
    }
    path = {"typeId": "MY_TYPE"}
    samples = {"files": [{"name": "t.pdf", "kind": "TEMPLATE", "size": 1000}]}
    key = {"key": f"{admin.SAMPLES_PREFIX}MY_TYPE/TEMPLATE/t.pdf"}
    steps = [
        ("PUT", "/admin/document-types/{typeId}", path, type_body, None),
        ("POST", "/admin/document-types/{typeId}/samples", path, samples, None),
        ("DELETE", "/admin/document-types/{typeId}/samples", path, None, key),
        ("POST", "/admin/document-types/{typeId}/samples/commit", path, None, None),
        ("PUT", "/admin/settings/auth", None, {"config": AUTH0}, None),
        ("PUT", "/admin/settings/notifications", None, {"channels": ["ops"]}, None),
        ("PUT", "/admin/settings/branding", None, {"name": "Acme"}, None),
        ("POST", LOGO, None, {"contentType": "image/png", "size": 100}, None),
        ("POST", LOGO + "/commit", None, None, None),
        ("DELETE", LOGO, None, None, None),
        ("DELETE", "/admin/document-types/{typeId}", path, None, None),
    ]
    for method, resource, p, body, query in steps:
        status, out = call(method, resource, p, body, query=query)
        assert status == 200, (method, resource, out)
    changes = [(m, f) for m, f in records if m in {"admin change", "commit", "auth settings"}]
    assert len(changes) == len(steps)
    assert all(f["actor"] == "admin:admin-1" for _, f in changes)
    actions = {f["action"] for m, f in changes if m == "admin change"}
    assert {"put_type", "delete_type", "upload_samples", "delete_sample"} <= actions
    assert {"put_NotificationSettings", "put_BrandingSettings"} <= actions
    assert {"create_logo_upload", "put_logo", "delete_logo"} <= actions


@pytest.mark.parametrize("route", sorted(admin.ROUTES))
def test_every_admin_route_requires_the_admins_group(env, route):
    method, resource = route.split(" ", 1)
    path = {"typeId": "X", "requestId": "R1", "documentId": "D1"}
    status, _ = call(method, resource, path, ctx={})
    assert status == 401
    readers = {"claims": {"sub": "u1", "cognito:groups": "readers"}}
    assert call(method, resource, path, ctx=readers)[0] == 403


# --- sample validation at commit (T019) and path/key hardening (T020) ----------------------------
COMMIT = "/admin/document-types/{typeId}/samples/commit"
SAMPLES = "/admin/document-types/{typeId}/samples"
PATH = {"typeId": "AUDIT_REPORT"}


def _put(key: str, body: bytes) -> None:
    boto3.client("s3").put_object(Bucket=SAMPLES_BUCKET, Key=key, Body=body)


def _exists(key: str) -> bool:
    try:
        boto3.client("s3").head_object(Bucket=SAMPLES_BUCKET, Key=key)
    except ClientError:
        return False
    return True


class _Settings:
    def __init__(self, max_pages_hard: int):
        self.max_pages_hard = max_pages_hard


@pytest.mark.parametrize(
    "code",
    ["NOT_PDF", "CORRUPT", "TOO_LARGE", "TOO_MANY_PAGES", "EMPTY_FILE"],
)
def test_invalid_samples_are_deleted_and_reported_with_a_code(env, monkeypatch, code):
    good = "samples/AUDIT_REPORT/EXAMPLE/good.pdf"
    good_bytes = text_pdf(TEMPLATE_LINES, extra=FILLED_VALUES)
    _put(good, good_bytes)
    data = {
        "NOT_PDF": b"x",
        "CORRUPT": b"%PDF-1.4\n" + text_pdf(TEMPLATE_LINES)[:60],
        "TOO_LARGE": good_bytes + b" " * 10,
        "TOO_MANY_PAGES": text_pdf(TEMPLATE_LINES, pages=3),
        "EMPTY_FILE": b"",
    }[code]
    if code == "TOO_LARGE":
        monkeypatch.setattr(admin, "SAMPLE_MAX_BYTES", len(good_bytes))
    if code == "TOO_MANY_PAGES":
        monkeypatch.setattr(admin.common, "fastgate_settings", lambda: _Settings(2))
    key = f"samples/AUDIT_REPORT/EXAMPLE/bad_{code}.pdf"
    _put(key, data)
    _put(f"{key}.metadata.json", b"{}")
    status, body = call("POST", COMMIT, PATH)
    assert status == 200
    assert body["failures"] == [{"key": key, "error": code}]
    assert not _exists(key) and not _exists(f"{key}.metadata.json")
    assert set(body) == {"samples", "fingerprints", "failures", "ingestion"}
    assert body["samples"] == 1 and _exists(good) and _exists(f"{good}.metadata.json")


def test_oversized_sample_is_rejected_without_downloading_it(env, monkeypatch):
    key = "samples/AUDIT_REPORT/EXAMPLE/huge.pdf"
    _put(key, text_pdf(TEMPLATE_LINES))
    monkeypatch.setattr(admin, "SAMPLE_MAX_BYTES", 10)
    real = admin._s3()
    reads: list[str] = []

    class Spy:
        def __getattr__(self, name):
            return getattr(real, name)

        def get_object(self, **kwargs):
            reads.append(kwargs["Key"])
            return real.get_object(**kwargs)

    monkeypatch.setattr(admin, "_s3", lambda: Spy())
    status, body = call("POST", COMMIT, PATH)
    assert status == 200
    assert body["failures"] == [{"key": key, "error": "TOO_LARGE"}]
    assert reads == [] and not _exists(key)


def test_invalid_sample_gets_no_metadata_and_is_logged(env, monkeypatch):
    records = _records(monkeypatch)
    key = "samples/AUDIT_REPORT/EXAMPLE/bad.pdf"
    _put(key, b"x")
    status, body = call("POST", COMMIT, PATH)
    assert (status, body["samples"]) == (200, 0)
    assert not _exists(f"{key}.metadata.json")
    commit = next(f for m, f in records if m == "commit")
    assert commit["actor"] == "admin:admin-1" and commit["failures"] == 1


@pytest.mark.parametrize("type_id", ["../x", "a/b", "A" * 65, "", "fingerprints"])
@pytest.mark.parametrize(
    ("method", "resource", "body", "query"),
    [
        ("POST", SAMPLES, {"files": [{"name": "a.pdf", "kind": "EXAMPLE", "size": 10}]}, None),
        ("POST", COMMIT, None, None),
        ("DELETE", SAMPLES, None, {"key": "samples/x/EXAMPLE/a.pdf"}),
    ],
)
def test_bad_type_ids_are_rejected_without_s3_writes(env, type_id, method, resource, body, query):
    status, _ = call(method, resource, {"typeId": type_id}, body, query=query)
    assert status in (400, 404)
    listing = boto3.client("s3").list_objects_v2(Bucket=SAMPLES_BUCKET)
    assert listing.get("KeyCount", 0) == 0


@pytest.mark.parametrize(
    "key",
    [
        "samples/AUDIT_REPORT/TEMPLATE/../../x.pdf",
        "samples/AUDIT_REPORT/OTHER/a.pdf",
        "samples/AUDIT_REPORT/EXAMPLE/a.txt",
        "samples/OTHER_TYPE/EXAMPLE/a.pdf",
        "fingerprints/AUDIT_REPORT.json",
        "samples/AUDIT_REPORT/EXAMPLE/sub/a.pdf",
    ],
)
def test_delete_key_pattern_rejects_foreign_keys(env, key):
    _put(key.replace("../../", ""), b"keep")
    assert call("DELETE", SAMPLES, PATH, query={"key": key})[0] == 400


# --- T021: logo upload (staging -> commit by content) -------------------------------------------
def _portal_keys() -> list[str]:
    listing = boto3.client("s3").list_objects_v2(Bucket=PORTAL_BUCKET)
    return sorted(o["Key"] for o in listing.get("Contents", []))


def test_logo_upload_commit_and_delete(portal):
    status, body = call("POST", LOGO, body={"contentType": "image/png", "size": 100})
    upload = body["upload"]
    assert status == 200 and upload["headers"]["Content-Type"] == "image/png"
    assert upload["method"] == "PUT" and upload["maxBytes"] == admin.LOGO_MAX_BYTES
    assert "branding/pending/logo" in upload["url"]
    _put(LOGO_STAGING, _image("PNG"))
    status, branding = call("POST", LOGO + "/commit")
    assert status == 200 and HASHED.match(branding["logoUrl"])
    key = branding["logoUrl"].lstrip("/")
    assert _portal_keys() == [key] and not _exists(LOGO_STAGING)
    head = boto3.client("s3").head_object(Bucket=PORTAL_BUCKET, Key=key)
    assert head["ContentType"] == "image/png" and "immutable" in head["CacheControl"]
    assert call("GET", "/admin/settings/branding")[1]["logoUrl"] == branding["logoUrl"]
    # a new logo replaces (and removes) the previous object
    _put(LOGO_STAGING, _image("PNG", (9, 9)))
    new = call("POST", LOGO + "/commit")[1]["logoUrl"]
    assert new != branding["logoUrl"] and _portal_keys() == [new.lstrip("/")]
    status, cleared = call("DELETE", LOGO)
    assert status == 200 and cleared["logoUrl"] is None and _portal_keys() == []


@pytest.mark.parametrize(("fmt", "ext"), [("JPEG", "jpg"), ("WEBP", "webp")])
def test_logo_formats_are_detected_by_content(portal, fmt, ext):
    _put(LOGO_STAGING, _image(fmt))
    url = call("POST", LOGO + "/commit")[1]["logoUrl"]
    assert url.endswith(f".{ext}")


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"not an image at all", "invalidImage"),
        (
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            "invalidImage",
        ),
        (_image("PNG")[:40], "invalidImage"),
        (_image("GIF"), "invalidImage"),
        (b"\x89PNG" + b"0" * (admin.LOGO_MAX_BYTES + 1), "tooLarge"),
        (_image("PNG", (admin.LOGO_MAX_SIDE + 1, 1)), "tooLarge"),
    ],
)
def test_invalid_logo_is_deleted_and_not_published(portal, data, code):
    _put(LOGO_STAGING, data)
    status, body = call("POST", LOGO + "/commit")
    assert status == 400 and body["error"]["details"][0]["field"] == "logo"
    assert body["error"]["details"][0]["message"] == admin.http.t(f"field.{code}")
    assert not _exists(LOGO_STAGING) and _portal_keys() == []
    assert call("GET", "/admin/settings/branding")[1]["logoUrl"] is None


def test_logo_commit_without_an_upload_is_404(portal):
    assert call("POST", LOGO + "/commit")[0] == 404


@pytest.mark.parametrize(
    "body",
    [
        {"contentType": "image/svg+xml", "size": 10},
        {"contentType": "image/gif", "size": 10},
        {"contentType": "image/png", "size": 0},
        {"contentType": "image/png", "size": admin.LOGO_MAX_BYTES + 1},
        {"contentType": "image/png", "size": 10, "extra": 1},
    ],
)
def test_logo_upload_request_is_validated(portal, body):
    assert call("POST", LOGO, body=body)[0] == 400


def test_logo_routes_answer_409_when_the_portal_is_disabled(env, monkeypatch):
    monkeypatch.delenv("PORTAL_BUCKET_NAME", raising=False)
    assert call("POST", LOGO, body={"contentType": "image/png", "size": 10})[0] == 409
    assert call("POST", LOGO + "/commit")[0] == 409
    assert call("DELETE", LOGO)[0] == 409


def test_put_branding_ignores_the_logo_in_the_body(portal):
    _put(LOGO_STAGING, _image("PNG"))
    stored = call("POST", LOGO + "/commit")[1]["logoUrl"]
    body = {"name": "Acme", "logoUrl": "https://evil.example/x.png"}
    status, out = call("PUT", "/admin/settings/branding", body=body)
    assert status == 200 and out["name"] == "Acme" and out["logoUrl"] == stored


def test_legacy_https_logo_still_validates_and_can_be_deleted(portal):
    from docval.settings import BrandingSettings

    legacy = BrandingSettings(logo_url="https://cdn.example/logo.png")
    admin.common.settings_store().put(legacy)
    assert call("GET", "/admin/settings/branding")[1]["logoUrl"] == "https://cdn.example/logo.png"
    assert call("DELETE", LOGO)[1]["logoUrl"] is None
    for bad in ("http://x.example/a.png", "/branding/../x.png", "javascript:alert(1)"):
        with pytest.raises(ValueError):
            BrandingSettings(logo_url=bad)


# --- T020: the delete guard ------------------------------------------------------------------------
def _record(request_id: str, document_type: str, state: str) -> None:
    table = boto3.resource("dynamodb").Table("requests-table")
    table.put_item(
        Item={
            "pk": f"REQ#{request_id}",
            "sk": "DOC#D1",
            "document_type": document_type,
            "processing_state": state,
        }
    )


DELETE_TYPE = "/admin/document-types/{typeId}"


def test_delete_type_is_refused_while_a_document_is_processing(env):
    _record("R1", "MEETING_MINUTES", "PROCESSING")
    _put("samples/MEETING_MINUTES/EXAMPLE/a.pdf", b"keep")
    status, body = call("DELETE", DELETE_TYPE, {"typeId": "MEETING_MINUTES"})
    assert (status, body["error"]["code"]) == (409, "CONFLICT")
    assert _exists("samples/MEETING_MINUTES/EXAMPLE/a.pdf") and env.started == 0
    assert any(
        t["id"] == "MEETING_MINUTES" for t in call("GET", "/admin/document-types")[1]["types"]
    )


@pytest.mark.parametrize("state", ["PENDING_UPLOAD", "UPLOADED", "COMPLETED"])
def test_delete_type_ignores_inactive_and_other_type_records(env, state):
    _record("R1", "MEETING_MINUTES", state)
    _record("R2", "AUDIT_REPORT", "PROCESSING")
    assert call("DELETE", DELETE_TYPE, {"typeId": "MEETING_MINUTES"})[0] == 200


def test_delete_type_unknown_is_404_and_skips_the_scan(env, monkeypatch):
    monkeypatch.setattr(
        admin.common.store().__class__,
        "has_active_documents",
        lambda *_: pytest.fail("scan for an unknown type"),
    )
    assert call("DELETE", DELETE_TYPE, {"typeId": "NOPE_TYPE"})[0] == 404


AUTH_PATHS = {"/admin/settings/auth", "/admin/settings/auth/test"}


def test_auth_handler_serves_only_the_idp_routes(env):
    assert set(admin.AUTH_ROUTES) == {
        "GET /admin/settings/auth",
        "PUT /admin/settings/auth",
        "POST /admin/settings/auth/test",
    }

    def run(method, resource, ctx=ADMIN):
        event = {
            "httpMethod": method,
            "resource": resource,
            "pathParameters": {},
            "body": None,
            "requestContext": {"authorizer": ctx},
        }
        return admin.auth_handler(event)["statusCode"]

    readers = {"claims": {"sub": "u1", "cognito:groups": "readers"}}
    for route in admin.AUTH_ROUTES:
        method, resource = route.split(" ", 1)
        assert run(method, resource, ctx={}) == 401
        assert run(method, resource, ctx=readers) == 403
    assert run("GET", "/admin/settings/auth") == 200
    assert run("GET", "/admin/settings/branding") == 404
    assert run("GET", "/admin/document-types") == 404
