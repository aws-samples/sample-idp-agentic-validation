# SPDX-License-Identifier: Apache-2.0
"""Domain models: states, reasons, extraction and the validation result.

Codes and identifiers are in English. User-facing texts come from `docval.messages` (i18n).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

Confidence = Annotated[float, Field(ge=0.0, le=1.0)]


class ApiModel(BaseModel):
    """camelCase in JSON (API, events, DynamoDB) and snake_case in Python."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class ValidationStatus(StrEnum):
    """Final state of a document."""

    VALID = "VALID"
    INVALID_NO_CONTENT = "INVALID_NO_CONTENT"  # primary metric (≥95%)
    INVALID_WRONG_TYPE = "INVALID_WRONG_TYPE"
    NEEDS_REVIEW = "NEEDS_REVIEW"  # low confidence: a person reviews it
    ERROR_UNREADABLE = "ERROR_UNREADABLE"


class NoContentReason(StrEnum):
    BLANK = "BLANK"  # blank page or empty scan
    EMPTY_FORM = "EMPTY_FORM"  # template uploaded without filling it in
    NOT_DOCUMENT = "NOT_DOCUMENT"  # photo, meme or screenshot


class Outcome(StrEnum):
    """Client-facing state. The event detail-types are named after it."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    PENDING = "PENDING"


def outcome_of(status: ValidationStatus | None) -> Outcome:
    if status is None:
        return Outcome.PENDING
    if status is ValidationStatus.VALID:
        return Outcome.APPROVED
    if status is ValidationStatus.NEEDS_REVIEW:
        return Outcome.NEEDS_REVIEW
    return Outcome.REJECTED


class DecisionLayer(StrEnum):
    """Layer that decided. PRECHECK..L3_OCR are FastGate (deterministic, no AI)."""

    PRECHECK = "PRECHECK"  # not a readable PDF
    L0_STRUCTURE = "L0_STRUCTURE"  # pages without objects (digital blank), no rendering
    L1_TEMPLATE = "L1_TEMPLATE"  # the text is only that of a known empty template
    L2_INK = "L2_INK"  # no real ink on any page (blank scan or photo of a blank sheet)
    L3_OCR = "L3_OCR"  # OCR finds too little text (photo, drawing)
    AGENT = "AGENT"


# --- extraction (what the agent found; the system reports, it does not compare) ---------------
class Subject(ApiModel):
    name: str = Field(min_length=1, max_length=200)
    role: str | None = Field(default=None, max_length=80)  # free text: holder, auditor, chair...
    confidence: Confidence


class Address(ApiModel):
    text: str = Field(min_length=1, max_length=400)
    confidence: Confidence


class Organization(ApiModel):
    name: str = Field(min_length=1, max_length=200)
    confidence: Confidence


class DateItem(ApiModel):
    value: str = Field(min_length=1, max_length=40)  # ISO 8601 when it can be normalized
    label: str | None = Field(default=None, max_length=80)
    confidence: Confidence


class Amount(ApiModel):
    value: float
    currency: str | None = Field(default=None, max_length=8)
    label: str | None = Field(default=None, max_length=80)
    confidence: Confidence


class FieldValue(ApiModel):
    value: str | float | bool | list[str] | None
    confidence: Confidence


class Extraction(ApiModel):
    subjects: list[Subject] = Field(default_factory=list, max_length=100)
    addresses: list[Address] = Field(default_factory=list, max_length=100)
    organizations: list[Organization] = Field(default_factory=list, max_length=100)
    dates: list[DateItem] = Field(default_factory=list, max_length=100)
    amounts: list[Amount] = Field(default_factory=list, max_length=100)
    fields: dict[str, FieldValue] = Field(default_factory=dict)  # the type's own fields
    summary: str = Field(default="", max_length=2000)

    def counts(self) -> dict[str, int]:
        """Summarized view for events: no names or addresses leave the system."""
        return {
            "subjects": len(self.subjects),
            "addresses": len(self.addresses),
            "organizations": len(self.organizations),
            "dates": len(self.dates),
            "amounts": len(self.amounts),
            "fields": sum(1 for f in self.fields.values() if f.value not in (None, "", [])),
        }


class DocumentResult(ApiModel):
    """Result of validating one document. Same shape for the API, the store and the CLI."""

    request_id: str
    document_id: str
    expected_type: str
    status: ValidationStatus
    no_content_reason: NoContentReason | None = None
    detected_type: str | None = None
    type_confidence: Confidence | None = None
    pages: int | None = Field(default=None, ge=0)
    blank_pages: list[int] = Field(default_factory=list)  # 1-based, informative only
    reasons: list[str] = Field(default_factory=list)  # in the deployment language
    flags: list[str] = Field(default_factory=list)
    extraction: Extraction | None = None
    layer_decided: DecisionLayer | None = None
    latency_ms: float | None = Field(default=None, ge=0.0)
    model_id: str | None = None
    usage: dict[str, int] | None = None  # agent tokens (for cost tracking)

    @property
    def outcome(self) -> Outcome:
        return outcome_of(self.status)

    @model_validator(mode="after")
    def _check_consistency(self) -> DocumentResult:
        no_content = self.status is ValidationStatus.INVALID_NO_CONTENT
        if no_content and self.no_content_reason is None:
            raise ValueError("INVALID_NO_CONTENT requires no_content_reason")
        if not no_content and self.no_content_reason is not None:
            raise ValueError("no_content_reason only applies to INVALID_NO_CONTENT")
        if any(p < 1 for p in self.blank_pages):
            raise ValueError("blank_pages is 1-based")
        if self.pages is not None and any(p > self.pages for p in self.blank_pages):
            raise ValueError("blank_pages out of the page range")
        return self
