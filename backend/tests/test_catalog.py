# SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import boto3
import pytest
from moto import mock_aws
from pydantic import ValidationError

from docval import cli
from docval.catalog import (
    Catalog,
    DocumentType,
    DynamoCatalogSource,
    InMemoryCatalogSource,
    load_catalog_file,
)

SAMPLE = Path(__file__).parents[2] / "examples" / "catalog" / "sample_catalog.yaml"


def doc_type(type_id: str, **kw) -> DocumentType:
    return DocumentType(
        id=type_id,
        labels={"es": f"Tipo {type_id}", "en": f"Type {type_id}"},
        description={"es": "Descripción", "en": "Description"},
        indicators=["indicador"],
        **kw,
    )


def test_sample_catalog_is_valid():
    catalog = load_catalog_file(SAMPLE)
    assert "AUDIT_REPORT" in catalog.ids
    assert catalog.slot_accepts("FINANCIAL_STATEMENT") == {"FINANCIAL_STATEMENT", "AUDIT_REPORT"}
    minutes = catalog.get("MEETING_MINUTES")
    assert [f.name for f in minutes.extraction_fields] == ["sessionDate", "attendees", "decisions"]
    assert minutes.labels.get("en") == "Meeting minutes"


def test_duplicate_ids_rejected():
    with pytest.raises(ValidationError, match="duplicate type ids"):
        Catalog(types=[doc_type("A_TYPE"), doc_type("A_TYPE")])


def test_unknown_and_self_alternatives_rejected():
    with pytest.raises(ValidationError, match="unknown accepted_alternatives"):
        Catalog(types=[doc_type("A_TYPE", accepted_alternatives=["NOPE"])])
    with pytest.raises(ValidationError, match="alternative of itself"):
        Catalog(types=[doc_type("A_TYPE", accepted_alternatives=["A_TYPE"])])


def test_duplicate_extraction_fields_rejected():
    with pytest.raises(ValidationError, match="duplicate extraction field"):
        doc_type(
            "A_TYPE",
            extraction_fields=[
                {"name": "period", "description": "Período"},
                {"name": "period", "description": "Otra vez"},
            ],
        )


def test_invalid_ids_and_field_names():
    with pytest.raises(ValidationError):
        doc_type("lowercase")
    with pytest.raises(ValidationError):
        doc_type("A_TYPE", extraction_fields=[{"name": "Bad-Name", "description": "x y z"}])


def test_type_limit():
    with pytest.raises(ValidationError):
        Catalog(types=[doc_type(f"T_{i}") for i in range(51)])


def test_unknown_type():
    with pytest.raises(KeyError):
        Catalog(types=[doc_type("A_TYPE")]).get("B_TYPE")


def test_in_memory_source():
    catalog = Catalog(types=[doc_type("A_TYPE")])
    assert InMemoryCatalogSource(catalog).load() is catalog


@pytest.fixture
def config_table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="config",
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield table


def test_dynamo_source_crud(config_table):
    source = DynamoCatalogSource(config_table, ttl_seconds=0)
    assert source.load().types == []
    source.upsert(doc_type("AUDIT_REPORT"))
    source.upsert(doc_type("FINANCIAL_STATEMENT", accepted_alternatives=["AUDIT_REPORT"]))
    catalog = source.load()
    assert sorted(catalog.ids) == ["AUDIT_REPORT", "FINANCIAL_STATEMENT"]
    assert catalog.slot_accepts("FINANCIAL_STATEMENT") == {"FINANCIAL_STATEMENT", "AUDIT_REPORT"}
    # stored in camelCase (same shape as the API)
    item = config_table.get_item(Key={"pk": "CATALOG", "sk": "TYPE#FINANCIAL_STATEMENT"})["Item"]
    assert item["doc"]["acceptedAlternatives"] == ["AUDIT_REPORT"]


def test_dynamo_source_keeps_catalog_consistent(config_table):
    source = DynamoCatalogSource(config_table, ttl_seconds=0)
    with pytest.raises(ValidationError, match="unknown accepted_alternatives"):
        source.upsert(doc_type("FINANCIAL_STATEMENT", accepted_alternatives=["AUDIT_REPORT"]))
    source.upsert(doc_type("AUDIT_REPORT"))
    source.upsert(doc_type("FINANCIAL_STATEMENT", accepted_alternatives=["AUDIT_REPORT"]))
    # AUDIT_REPORT cannot be deleted while FINANCIAL_STATEMENT accepts it
    with pytest.raises(ValidationError):
        source.delete("AUDIT_REPORT")
    source.delete("FINANCIAL_STATEMENT")
    source.delete("AUDIT_REPORT")
    assert source.load().types == []


def test_dynamo_source_cache(config_table):
    source = DynamoCatalogSource(config_table, ttl_seconds=300)
    first = source.load()
    config_table.put_item(
        Item={
            "pk": "CATALOG",
            "sk": "TYPE#A_TYPE",
            "doc": doc_type("A_TYPE").model_dump(by_alias=True),
        }
    )
    assert source.load() is first  # cached
    source.upsert(doc_type("B_TYPE"))  # writes invalidate the cache
    assert sorted(source.load().ids) == ["A_TYPE", "B_TYPE"]


def test_cli_catalog(capsys):
    assert cli.main(["catalog", "--file", str(SAMPLE), "--lang", "en"]) == 0
    out = capsys.readouterr().out
    assert "AUDIT_REPORT" in out
    assert "Meeting minutes" in out
    assert "6 types" in out
