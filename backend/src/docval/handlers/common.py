# SPDX-License-Identifier: Apache-2.0
"""Handler utilities: config from environment variables, cached clients, events and JSON logs.

Logs carry ids and metrics. They NEVER carry document content, names or field values.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config

from docval import events
from docval.catalog import Catalog, DynamoCatalogSource
from docval.models import DocumentResult
from docval.settings import NotificationSettings, SettingsStore
from docval.store import Store

if TYPE_CHECKING:  # FastGate (numpy, pdfium) is only imported by the Lambdas that use it
    from docval.fastgate import FastGateSettings, S3FingerprintSource, TextractOcr

BOTO = Config(retries={"max_attempts": 5, "mode": "adaptive"}, connect_timeout=5, read_timeout=60)


def content_changed(gate_raw: dict | None, data: bytes) -> bool:
    """True only when the gate record has a `sha256` and it differs from the current bytes.
    Records without the key (older ones) skip the check."""
    expected = (gate_raw or {}).get("sha256")
    return bool(expected) and hashlib.sha256(data).hexdigest() != expected


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"missing environment variable {name}")
    return value


@lru_cache(maxsize=1)
def store() -> Store:
    table = boto3.resource("dynamodb", config=BOTO).Table(env("TABLE_NAME"))
    return Store(
        table,
        boto3.client("s3", config=BOTO),
        env("BUCKET_NAME"),
        ttl_days=int(env("RECORD_TTL_DAYS", "90")),
        kms_key_id=os.environ.get("KMS_KEY_ARN"),
    )


@lru_cache(maxsize=1)
def config_table() -> Any:
    return boto3.resource("dynamodb", config=BOTO).Table(env("CONFIG_TABLE_NAME"))


@lru_cache(maxsize=1)
def catalog_source() -> DynamoCatalogSource:
    return DynamoCatalogSource(config_table(), ttl_seconds=float(env("CONFIG_TTL_SECONDS", "60")))


def catalog() -> Catalog:
    return catalog_source().load()


@lru_cache(maxsize=1)
def settings_store() -> SettingsStore:
    return SettingsStore(config_table(), ttl_seconds=float(env("CONFIG_TTL_SECONDS", "60")))


@lru_cache(maxsize=1)
def fastgate_settings() -> FastGateSettings:
    from docval.fastgate import FastGateSettings

    return FastGateSettings.model_validate_json(env("FASTGATE_SETTINGS", "{}"))


@lru_cache(maxsize=1)
def ocr() -> TextractOcr:
    from docval.fastgate import TextractOcr

    return TextractOcr(
        boto3.client("textract", config=BOTO),
        min_confidence=fastgate_settings().ocr_min_confidence,
    )


@lru_cache(maxsize=1)
def fingerprint_source() -> S3FingerprintSource:
    from docval.fastgate import S3FingerprintSource

    return S3FingerprintSource(
        boto3.client("s3", config=BOTO),
        env("SAMPLES_BUCKET_NAME"),
        ttl_seconds=float(env("CONFIG_TTL_SECONDS", "60")),
    )


@lru_cache(maxsize=1)
def events_client() -> Any:
    return boto3.client("events", config=BOTO)


def publish_document(result: DocumentResult, document_type: str, *, live: bool) -> None:
    """THE place where a document result becomes a notification event on `idp-events`."""
    settings = settings_store().get(NotificationSettings)
    detail_type, detail = events.document_event(
        result, document_type=document_type, settings=settings, live=live
    )
    events.put_event(events_client(), env("EVENT_BUS_NAME"), events.SOURCE, detail_type, detail)


def publish_request(request_id: str, summary: dict[str, int], *, failed: bool) -> None:
    settings = settings_store().get(NotificationSettings)
    detail_type, detail = events.request_event(
        request_id, summary, settings=settings, failed=failed
    )
    events.put_event(events_client(), env("EVENT_BUS_NAME"), events.SOURCE, detail_type, detail)


def request_screening(request_id: str, document_id: str, object_ts: float) -> None:
    """Internal event (default bus): the agent screens what FastGate let through."""
    events.put_event(
        events_client(),
        env("INTERNAL_BUS_NAME", "default"),
        events.INTERNAL_SOURCE,
        events.SCREEN_REQUESTED,
        {"requestId": request_id, "documentId": document_id, "objectTs": object_ts},
    )


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {"level": record.levelname, "msg": record.getMessage()}
        data.update(getattr(record, "fields", {}))
        if record.exc_info:
            data["error"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False)


def logger(name: str) -> logging.Logger:
    log = logging.getLogger(name)
    if not log.handlers:
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(_JsonFormatter())
        log.addHandler(h)
        log.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
        log.propagate = False
    return log


def log(lg: logging.Logger, msg: str, **fields) -> None:
    lg.info(msg, extra={"fields": fields})
