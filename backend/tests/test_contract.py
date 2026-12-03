# SPDX-License-Identifier: Apache-2.0
"""The Lambda routes and the OpenAPI contract stay in sync."""

from pathlib import Path

import yaml

from docval.api import admin, service

SPEC = yaml.safe_load(
    (Path(__file__).parents[2] / "docs" / "api" / "openapi.yaml").read_text("utf-8")
)


def _routes(spec: dict) -> set[str]:
    out = set()
    for path, ops in spec["paths"].items():
        for method in ops:
            if method in {"get", "put", "post", "delete"}:
                out.add(f"{method.upper()} {path}")
    return out


def test_every_lambda_route_is_in_the_contract():
    assert set(service.ROUTES) | set(admin.ROUTES) == _routes(SPEC)


def test_admin_routes_declare_the_admin_token():
    for path, ops in SPEC["paths"].items():
        for method, op in ops.items():
            if method in {"get", "put", "post", "delete"}:
                expected = [{"AdminToken": []}] if path.startswith("/admin") else None
                assert op.get("security") == expected, f"{method} {path}"


def test_event_types_match():
    from docval import events

    assert set(SPEC["webhooks"]) == set(events.DETAIL_TYPES)


def test_documents_upload_with_a_presigned_post():
    schemas = SPEC["components"]["schemas"]
    ref = schemas["DocumentUpload"]["properties"]["upload"]["$ref"]
    assert ref == "#/components/schemas/PostUpload"
    assert schemas["PostUpload"]["properties"]["method"]["const"] == "POST"
    assert schemas["Upload"]["properties"]["method"]["const"] == "PUT"
