# SPDX-License-Identifier: Apache-2.0
import pytest
from pydantic import ValidationError

from docval.models import (
    DocumentResult,
    Extraction,
    FieldValue,
    NoContentReason,
    Outcome,
    Subject,
    ValidationStatus,
    outcome_of,
)


def result(**kw) -> DocumentResult:
    base = {"request_id": "R1", "document_id": "D1", "expected_type": "AUDIT_REPORT"}
    return DocumentResult(**{**base, **kw})


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (ValidationStatus.VALID, Outcome.APPROVED),
        (ValidationStatus.NEEDS_REVIEW, Outcome.NEEDS_REVIEW),
        (ValidationStatus.INVALID_NO_CONTENT, Outcome.REJECTED),
        (ValidationStatus.INVALID_WRONG_TYPE, Outcome.REJECTED),
        (ValidationStatus.ERROR_UNREADABLE, Outcome.REJECTED),
        (None, Outcome.PENDING),
    ],
)
def test_outcome_of(status, outcome):
    assert outcome_of(status) is outcome


def test_no_content_requires_reason():
    with pytest.raises(ValidationError, match="requires no_content_reason"):
        result(status=ValidationStatus.INVALID_NO_CONTENT)
    ok = result(status=ValidationStatus.INVALID_NO_CONTENT, no_content_reason=NoContentReason.BLANK)
    assert ok.outcome is Outcome.REJECTED


def test_reason_only_for_no_content():
    with pytest.raises(ValidationError, match="only applies"):
        result(status=ValidationStatus.VALID, no_content_reason=NoContentReason.BLANK)


def test_blank_pages_in_range():
    with pytest.raises(ValidationError, match="out of the page range"):
        result(status=ValidationStatus.VALID, pages=2, blank_pages=[3])
    with pytest.raises(ValidationError, match="1-based"):
        result(status=ValidationStatus.VALID, blank_pages=[0])


def test_confidence_bounds():
    with pytest.raises(ValidationError):
        Subject(name="Ana", confidence=1.5)


def test_camel_case_round_trip():
    r = result(
        status=ValidationStatus.VALID,
        type_confidence=0.9,
        extraction=Extraction(
            subjects=[Subject(name="Ana Ruiz", role="auditor", confidence=0.8)],
            fields={"opinion": FieldValue(value="limpia", confidence=0.7)},
            summary="Informe de auditoría 2025.",
        ),
    )
    data = r.model_dump(mode="json", by_alias=True)
    assert data["typeConfidence"] == 0.9
    assert data["extraction"]["fields"]["opinion"]["value"] == "limpia"
    assert DocumentResult.model_validate(data) == r


def test_extraction_counts_have_no_personal_data():
    e = Extraction(
        subjects=[Subject(name="Ana", confidence=0.9)],
        fields={
            "a": FieldValue(value="x", confidence=1),
            "b": FieldValue(value=None, confidence=0),
        },
    )
    counts = e.counts()
    assert counts == {
        "subjects": 1,
        "addresses": 0,
        "organizations": 0,
        "dates": 0,
        "amounts": 0,
        "fields": 1,
    }
    assert "Ana" not in str(counts)
