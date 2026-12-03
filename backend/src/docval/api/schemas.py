# SPDX-License-Identifier: Apache-2.0
"""Input bodies of the service API (camelCase, no extra fields).

Document types are checked against the live catalog in the handler (it lives in DynamoDB).
"""

from __future__ import annotations

import hashlib
import json
from typing import Self

from pydantic import Field, model_validator

from docval.api.http import ID_PATTERN
from docval.models import ApiModel

MAX_DOCUMENTS = 20


class _Body(ApiModel):
    pass


class DocumentEntry(_Body):
    document_id: str = Field(pattern=ID_PATTERN)
    document_type: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")
    label: str | None = Field(default=None, max_length=80)


class CreateRequestBody(_Body):
    # Opaque reference of the caller's system; it travels in GET /requests/{id}, not in events
    external_reference: str | None = Field(default=None, max_length=120)
    documents: list[DocumentEntry] = Field(min_length=1, max_length=MAX_DOCUMENTS)

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [d.document_id for d in self.documents]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate documentId")
        return self

    def fingerprint(self) -> str:
        """Hash of the normalized body: the same body is a retry; another one is a conflict."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PutDocumentBody(_Body):
    document_type: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")
    label: str | None = Field(default=None, max_length=80)
