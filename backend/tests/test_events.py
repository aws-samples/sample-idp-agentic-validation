# SPDX-License-Identifier: Apache-2.0
import json

import boto3
import pytest
from conftest import BUS, CONFIG_TABLE
from pydantic import ValidationError

from docval import events
from docval.handlers import common
from docval.models import (
    DecisionLayer,
    DocumentResult,
    Extraction,
    NoContentReason,
    Subject,
    ValidationStatus,
)
from docval.settings import BrandingSettings, NotificationSettings, SettingsStore

SETTINGS = NotificationSettings(
    channels=["ses", "whatsapp", "api"],
    routes={"rejected": ["whatsapp", "ses"], "approved": ["api"], "request_completed": ["api"]},
)


def _result(status, **kw) -> DocumentResult:
    return DocumentResult(
        request_id="R1", document_id="D1", expected_type="AUDIT_REPORT", status=status, **kw
    )


@pytest.mark.parametrize(
    ("status", "detail_type"),
    [
        (ValidationStatus.VALID, "idp.document.approved"),
        (ValidationStatus.NEEDS_REVIEW, "idp.document.needs_review"),
        (ValidationStatus.INVALID_WRONG_TYPE, "idp.document.rejected"),
        (ValidationStatus.ERROR_UNREADABLE, "idp.document.rejected"),
    ],
)
def test_detail_type_per_state(status, detail_type):
    assert (
        events.document_event(
            _result(status), document_type="AUDIT_REPORT", settings=SETTINGS, live=False
        )[0]
        == detail_type
    )


def test_rejected_event_carries_channels_and_no_personal_data():
    r = _result(
        ValidationStatus.INVALID_NO_CONTENT,
        no_content_reason=NoContentReason.BLANK,
        layer_decided=DecisionLayer.L0_STRUCTURE,
    )
    detail_type, detail = events.document_event(
        r, document_type="AUDIT_REPORT", settings=SETTINGS, live=True
    )
    assert detail_type == "idp.document.rejected"
    assert detail["channels"] == ["whatsapp", "ses"]
    assert (detail["reason"], detail["decidedBy"], detail["live"]) == (
        "BLANK_PAGE",
        "FAST_GATE",
        True,
    )

    valid = _result(
        ValidationStatus.VALID,
        layer_decided=DecisionLayer.AGENT,
        extraction=Extraction(
            subjects=[Subject(name="Ana Ruiz", confidence=0.9)], summary="Informe"
        ),
    )
    _, detail = events.document_event(
        valid, document_type="AUDIT_REPORT", settings=SETTINGS, live=False
    )
    assert detail["channels"] == ["api"]
    assert detail["extraction"] == {"summary": "Informe", "counts": valid.extraction.counts()}
    assert "Ana Ruiz" not in json.dumps(detail)


def test_request_events():
    assert events.request_event("R1", {"total": 1}, settings=SETTINGS, failed=False)[1][
        "channels"
    ] == ["api"]
    detail_type, detail = events.request_event("R1", {"total": 1}, settings=SETTINGS, failed=True)
    assert (detail_type, detail["channels"]) == ("idp.request.failed", [])


def test_settings_validation():
    with pytest.raises(ValidationError, match="unknown channels"):
        NotificationSettings(channels=["ses"], routes={"rejected": ["whatsapp"]})
    with pytest.raises(ValidationError, match="invalid channel labels"):
        NotificationSettings(channels=["WhatsApp!"])
    with pytest.raises(ValidationError):
        BrandingSettings(primary_color="blue")
    with pytest.raises(ValidationError):
        BrandingSettings(logo_url="http://insecure.test/logo.png")


def test_settings_store_round_trip(aws):
    store = SettingsStore(boto3.resource("dynamodb").Table(CONFIG_TABLE), ttl_seconds=0)
    assert store.get(NotificationSettings) == NotificationSettings()  # defaults
    store.put(SETTINGS)
    assert store.get(NotificationSettings) == SETTINGS
    assert store.get(BrandingSettings).name == "Document Validator"


def test_publish_document_puts_event_on_the_bus(aws, monkeypatch):
    for fn in (common.config_table, common.settings_store, common.events_client):
        fn.cache_clear()
    common.settings_store().put(SETTINGS)
    sent = []
    monkeypatch.setattr(
        events, "put_event", lambda c, bus, src, dt, d: sent.append((bus, src, dt, d))
    )
    common.publish_document(_result(ValidationStatus.VALID), "AUDIT_REPORT", live=False)
    assert sent[0][:3] == (BUS, "docval", "idp.document.approved")
    assert sent[0][3]["channels"] == ["api"]


def test_put_event_fails_loudly():
    class Client:
        def put_events(self, Entries):
            return {"FailedEntryCount": 1, "Entries": [{"ErrorCode": "x"}]}

    with pytest.raises(RuntimeError):
        events.put_event(Client(), "bus", "docval", "idp.request.completed", {})
