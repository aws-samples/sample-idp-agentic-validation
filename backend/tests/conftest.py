# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: simulated AWS (moto) with the project's buckets, tables and event bus."""

from __future__ import annotations

from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from docval.catalog import DynamoCatalogSource, load_catalog_file

DOCS_BUCKET, SAMPLES_BUCKET = "docs-bucket", "samples-bucket"
REQUESTS_TABLE, CONFIG_TABLE, BUS = "requests-table", "config-table", "idp-events"
SAMPLE_CATALOG = Path(__file__).parents[2] / "examples" / "catalog" / "sample_catalog.yaml"


def _table(name: str) -> None:
    boto3.client("dynamodb").create_table(
        TableName=name,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
    )


@pytest.fixture
def aws(monkeypatch):
    env = {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",  # pragma: allowlist secret
        "TABLE_NAME": REQUESTS_TABLE,
        "CONFIG_TABLE_NAME": CONFIG_TABLE,
        "BUCKET_NAME": DOCS_BUCKET,
        "SAMPLES_BUCKET_NAME": SAMPLES_BUCKET,
        "EVENT_BUS_NAME": BUS,
        "MODEL_ID": "fake",
        "DOCVAL_LANGUAGE": "es",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    from docval.handlers import common

    for fn in (
        common.store,
        common.config_table,
        common.catalog_source,
        common.settings_store,
        common.fingerprint_source,
        common.events_client,
    ):
        fn.cache_clear()
    with mock_aws():
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket=DOCS_BUCKET)
        s3.create_bucket(Bucket=SAMPLES_BUCKET)
        _table(REQUESTS_TABLE)
        _table(CONFIG_TABLE)
        boto3.client("events").create_event_bus(Name=BUS)
        yield


@pytest.fixture
def catalog_in_dynamo(aws):
    """The sample catalog loaded in the config table (what the admin portal would create)."""
    source = DynamoCatalogSource(boto3.resource("dynamodb").Table(CONFIG_TABLE), ttl_seconds=0)
    for t in sorted(
        load_catalog_file(SAMPLE_CATALOG).types, key=lambda t: t.accepted_alternatives != []
    ):
        source.upsert(t)
    return source
