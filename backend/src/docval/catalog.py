# SPDX-License-Identifier: Apache-2.0
"""Document type catalog. It is data, not code: the admin portal edits it in DynamoDB.

DynamoDB layout (`config` table): pk="CATALOG", sk="TYPE#{id}", attribute `doc` with the type
in camelCase. One partition, so a single Query returns the whole catalog (at most 50 types).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Literal, Protocol, Self

import yaml
from pydantic import Field, field_validator, model_validator

from docval.models import ApiModel

MAX_TYPES = 50
MAX_EXTRACTION_FIELDS = 30
CATALOG_PK = "CATALOG"
TYPE_PREFIX = "TYPE#"


class Localized(ApiModel):
    es: str = Field(min_length=1, max_length=500)
    en: str = Field(min_length=1, max_length=500)

    def get(self, lang: str) -> str:
        return self.en if lang == "en" else self.es


class ExtractionField(ApiModel):
    name: str = Field(pattern=r"^[a-z][a-zA-Z0-9]{0,39}$")  # camelCase key in `fields`
    description: str = Field(min_length=3, max_length=300)
    type: Literal["string", "number", "date", "boolean", "list"] = "string"


class DocumentType(ApiModel):
    id: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")
    labels: Localized
    description: Localized
    indicators: list[str] = Field(min_length=1, max_length=30)  # what identifies the type
    allows_multiple: bool = False
    accepted_alternatives: list[str] = Field(default_factory=list, max_length=MAX_TYPES)
    extraction_fields: list[ExtractionField] = Field(
        default_factory=list, max_length=MAX_EXTRACTION_FIELDS
    )

    @field_validator("extraction_fields")
    @classmethod
    def _unique_fields(cls, fields: list[ExtractionField]) -> list[ExtractionField]:
        names = [f.name for f in fields]
        if len(names) != len(set(names)):
            raise ValueError("duplicate extraction field names")
        return fields


class Catalog(ApiModel):
    types: list[DocumentType] = Field(default_factory=list, max_length=MAX_TYPES)

    @model_validator(mode="after")
    def _check_ids(self) -> Self:
        ids = [t.id for t in self.types]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate type ids in the catalog")
        known = set(ids)
        for t in self.types:
            unknown = set(t.accepted_alternatives) - known
            if unknown:
                raise ValueError(f"{t.id}: unknown accepted_alternatives {sorted(unknown)}")
            if t.id in t.accepted_alternatives:
                raise ValueError(f"{t.id}: a type cannot be an alternative of itself")
        return self

    @property
    def ids(self) -> list[str]:
        return [t.id for t in self.types]

    def get(self, type_id: str) -> DocumentType:
        for t in self.types:
            if t.id == type_id:
                return t
        raise KeyError(f"unknown document type: {type_id}")

    def slot_accepts(self, expected_type: str) -> set[str]:
        """Types accepted as valid in a slot of `expected_type`."""
        t = self.get(expected_type)
        return {t.id, *t.accepted_alternatives}

    def with_type(self, doc_type: DocumentType) -> Catalog:
        """Copy with `doc_type` added or replaced (validated as a whole)."""
        others = [t for t in self.types if t.id != doc_type.id]
        return Catalog(types=[*others, doc_type])

    def without_type(self, type_id: str) -> Catalog:
        """Copy without `type_id`. Fails if another type still lists it as an alternative."""
        self.get(type_id)
        return Catalog(types=[t for t in self.types if t.id != type_id])


def parse_catalog(raw: str) -> Catalog:
    data = yaml.safe_load(raw) or {}
    return Catalog.model_validate(data)


def load_catalog_file(path: str | Path) -> Catalog:
    return parse_catalog(Path(path).read_text("utf-8"))


# --- sources ----------------------------------------------------------------------------------
class CatalogSource(Protocol):
    def load(self) -> Catalog: ...


class InMemoryCatalogSource:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog

    def load(self) -> Catalog:
        return self.catalog


class DynamoCatalogSource:
    """Catalog in the `config` table, with a short cache (the admin portal edits it live)."""

    def __init__(self, table: Any, ttl_seconds: float = 60.0) -> None:
        self.table = table  # boto3 DynamoDB Table resource
        self.ttl_seconds = ttl_seconds
        self._cached: Catalog | None = None
        self._loaded_at = 0.0

    def load(self) -> Catalog:
        if self._cached is not None and time.monotonic() - self._loaded_at < self.ttl_seconds:
            return self._cached
        items: list[dict] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "pk = :pk AND begins_with(sk, :sk)",
            "ExpressionAttributeValues": {":pk": CATALOG_PK, ":sk": TYPE_PREFIX},
        }
        while True:
            page = self.table.query(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        catalog = Catalog(types=[DocumentType.model_validate(i["doc"]) for i in items])
        self._cached, self._loaded_at = catalog, time.monotonic()
        return catalog

    def upsert(self, doc_type: DocumentType) -> Catalog:
        catalog = self._fresh().with_type(doc_type)  # validates the whole catalog first
        self.table.put_item(
            Item={
                "pk": CATALOG_PK,
                "sk": f"{TYPE_PREFIX}{doc_type.id}",
                "doc": doc_type.model_dump(mode="json", by_alias=True),
            }
        )
        self._cached = None
        return catalog

    def delete(self, type_id: str) -> Catalog:
        catalog = self._fresh().without_type(type_id)
        self.table.delete_item(Key={"pk": CATALOG_PK, "sk": f"{TYPE_PREFIX}{type_id}"})
        self._cached = None
        return catalog

    def _fresh(self) -> Catalog:
        self._cached = None
        return self.load()
