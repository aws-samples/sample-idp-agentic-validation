# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path

import yaml
from pdfs import FILLED_VALUES, LETTER_LINES, TEMPLATE_LINES, blank_pdf, text_pdf

from docval import cli
from docval.agent import AgentAssessment, FakeAssessor
from docval.catalog import load_catalog_file
from docval.fastgate import fingerprint_from_pdf
from docval.models import DecisionLayer, NoContentReason, Outcome, ValidationStatus
from docval.validate import RequestDocument, validate_document, validate_request

SAMPLE = Path(__file__).parents[2] / "examples" / "catalog" / "sample_catalog.yaml"
CATALOG = load_catalog_file(SAMPLE)


def _validate(data: bytes, assessor=None, **kw):
    return validate_document(
        data,
        request_id="R1",
        document_id="D1",
        expected_type=kw.pop("expected_type", "AUDIT_REPORT"),
        catalog=CATALOG,
        assessor=assessor or FakeAssessor(CATALOG),
        ocr=None,
        **kw,
    )


def test_fastgate_rejection_does_not_call_the_agent():
    class Boom(FakeAssessor):
        def assess(self, *a):
            raise AssertionError("the agent must not run")

    r = _validate(blank_pdf(2), Boom(CATALOG))
    assert (r.status, r.no_content_reason, r.layer_decided) == (
        ValidationStatus.INVALID_NO_CONTENT,
        NoContentReason.BLANK,
        DecisionLayer.L0_STRUCTURE,
    )
    assert r.reasons == ["El documento está en blanco."] and r.extraction is None


def test_empty_form_with_uploaded_template():
    fp = fingerprint_from_pdf(text_pdf(TEMPLATE_LINES), "SUPPLIER/1", "t.pdf")
    r = _validate(text_pdf(TEMPLATE_LINES), fingerprints=(fp,))
    assert r.no_content_reason is NoContentReason.EMPTY_FORM
    assert _validate(text_pdf(TEMPLATE_LINES, extra=FILLED_VALUES), fingerprints=(fp,)).status


def test_agent_result_with_extraction():
    a = AgentAssessment(
        is_document=True,
        detected_type="AUDIT_REPORT",
        type_confidence=0.93,
        type_evidence=["opinión del auditor"],
        subjects=[{"name": "Ana Ruiz", "role": "auditora", "confidence": 0.9}],
        addresses=[{"text": "Calle Sol 12", "confidence": 0.7}],
        fields={"opinion": {"value": "limpia", "confidence": 0.8}},
        summary="Informe de auditoría del ejercicio 2025.",
    )
    r = _validate(text_pdf(LETTER_LINES), FakeAssessor(CATALOG, a), lang="en")
    assert (r.status, r.outcome, r.layer_decided) == (
        ValidationStatus.VALID,
        Outcome.APPROVED,
        DecisionLayer.AGENT,
    )
    assert r.reasons[:2] == ["The document is valid.", "The document matches «Audit report»."]
    assert r.extraction.subjects[0].name == "Ana Ruiz"
    assert r.extraction.fields["opinion"].value == "limpia"
    data = r.model_dump(mode="json", by_alias=True)
    assert data["extraction"]["addresses"][0]["text"] == "Calle Sol 12"


def test_unknown_detected_type_is_reported_as_other():
    a = AgentAssessment(
        is_document=True,
        detected_type="INVOICE",
        other_type_description="factura",
        type_confidence=0.9,
    )
    r = _validate(text_pdf(LETTER_LINES), FakeAssessor(CATALOG, a))
    assert (r.status, r.detected_type) == (ValidationStatus.INVALID_WRONG_TYPE, "OTHER:factura")


def test_validate_request_and_cli(tmp_path, capsys):
    (tmp_path / "statement.pdf").write_bytes(text_pdf(LETTER_LINES))
    (tmp_path / "blank.pdf").write_bytes(blank_pdf(1))
    docs = [
        RequestDocument(
            "statement", "ACCOUNT_STATEMENT", (tmp_path / "statement.pdf").read_bytes()
        ),
        RequestDocument("blank", "ACCOUNT_STATEMENT", (tmp_path / "blank.pdf").read_bytes()),
    ]
    results = validate_request(
        "R1", docs, catalog=CATALOG, assessor=FakeAssessor(CATALOG), ocr=None
    )
    assert [r.status for r in results] == [
        ValidationStatus.VALID,
        ValidationStatus.INVALID_NO_CONTENT,
    ]

    types = tmp_path / "types.yaml"
    types.write_text(
        yaml.safe_dump(
            {"statement.pdf": "ACCOUNT_STATEMENT", "blank.pdf": "ACCOUNT_STATEMENT"},
            sort_keys=False,
        )
    )
    args = ["validate-request", str(tmp_path), "--types", str(types), "--catalog", str(SAMPLE)]
    assert cli.main([*args, "--fake-agent"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [o["status"] for o in out] == ["VALID", "INVALID_NO_CONTENT"]

    assert (
        cli.main(
            [
                "validate",
                str(tmp_path / "statement.pdf"),
                "--type",
                "AUDIT_REPORT",
                "--catalog",
                str(SAMPLE),
                "--fake-agent",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "INVALID_WRONG_TYPE"
