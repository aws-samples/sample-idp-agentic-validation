# SPDX-License-Identifier: Apache-2.0
"""FastGate: same logic and thresholds as the base project; fingerprints come from samples."""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws
from pdfs import (
    FILLED_VALUES,
    LETTER_LINES,
    TEMPLATE_LINES,
    blank_pdf,
    blank_scan,
    giant_page_pdf,
    images_pdf,
    many_pages_pdf,
    photo,
    scanned_text,
    text_pdf,
)

from docval import cli
from docval.fastgate import (
    EmptyTemplate,
    FastGateSettings,
    LocalFingerprintSource,
    OcrResult,
    S3FingerprintSource,
    Verdict,
    fast_gate,
    fingerprint_from_pdf,
)
from docval.fastgate import text as fg_text
from docval.fastgate.fingerprints import dump_type_fingerprints
from docval.models import DecisionLayer, NoContentReason


class FakeOcr:
    def __init__(self, text: str = ""):
        self.text, self.calls = text, 0

    def detect_text(self, image) -> OcrResult:
        self.calls += 1
        return OcrResult(self.text, fg_text.word_count(self.text), 99.0)


@pytest.fixture(scope="module")
def template_fp():
    return fingerprint_from_pdf(text_pdf(TEMPLATE_LINES), "SUPPLIER_FORM/1", "supplier.pdf")


# --- precheck ----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("data", "code"), [(b"", "EMPTY_FILE"), (b"\x89PNG\r\n\x1a\n" + b"0" * 100, "NOT_PDF")]
)
def test_unreadable_inputs(data, code):
    r = fast_gate(data)
    assert (r.verdict, r.unreadable_code, r.layer) == (
        Verdict.UNREADABLE,
        code,
        DecisionLayer.PRECHECK,
    )


def test_truncated_pdf_is_unreadable():
    data = text_pdf(LETTER_LINES)
    assert fast_gate(data[: len(data) // 3]).verdict is Verdict.UNREADABLE


def test_too_many_pages_is_unreadable():
    s = FastGateSettings(max_pages=2, max_pages_hard=3)
    r = fast_gate(many_pages_pdf(4), s)
    assert (r.verdict, r.unreadable_code) == (Verdict.UNREADABLE, "TOO_MANY_PAGES")
    assert fast_gate(many_pages_pdf(3), s).verdict is Verdict.PASS


def test_giant_page_render_is_capped():
    from docval.fastgate import pdfio

    data = giant_page_pdf(14400, 14400)
    doc = pdfio.open_pdf(data, 10**8)
    page = doc[0]
    try:
        img = pdfio.render(page, 72, max_pixels=1_000_000)
    finally:
        page.close()
        doc.close()
    assert img.width * img.height <= 1_000_000 * 1.01
    s = FastGateSettings(max_render_pixels=1_000_000)
    assert fast_gate(data, s).verdict is not Verdict.UNREADABLE


def test_hard_page_limit_cannot_be_below_max_pages():
    with pytest.raises(ValueError, match="max_pages_hard"):
        FastGateSettings(max_pages=50, max_pages_hard=10)


def test_too_large_is_unreadable():
    r = fast_gate(b"%PDF-1.4" + b"0" * (2 * 1024 * 1024), FastGateSettings(max_file_mb=1))
    assert r.unreadable_code == "TOO_LARGE"


# --- blank -------------------------------------------------------------------------------------
def test_digital_blank_is_decided_without_rendering():
    r = fast_gate(blank_pdf(3))
    assert (r.verdict, r.reason, r.layer) == (
        Verdict.NO_CONTENT,
        NoContentReason.BLANK,
        DecisionLayer.L0_STRUCTURE,
    )


def test_empty_scan_is_blank_by_ink():
    ocr = FakeOcr("should not be called")
    r = fast_gate(images_pdf([blank_scan(1), blank_scan(2)]), ocr=ocr)
    assert (r.verdict, r.reason, r.layer) == (
        Verdict.NO_CONTENT,
        NoContentReason.BLANK,
        DecisionLayer.L2_INK,
    )
    assert ocr.calls == 0


def test_near_blank_native_text_is_blank():
    r = fast_gate(text_pdf(["Página 1"]))
    assert (r.verdict, r.reason) == (Verdict.NO_CONTENT, NoContentReason.BLANK)


# --- not a document ----------------------------------------------------------------------------
def test_photo_without_text_is_not_document():
    ocr = FakeOcr("")
    r = fast_gate(images_pdf([photo(3)]), ocr=ocr)
    assert (r.verdict, r.reason, r.layer) == (
        Verdict.NO_CONTENT,
        NoContentReason.NOT_DOCUMENT,
        DecisionLayer.L3_OCR,
    )
    assert ocr.calls == 1


def test_without_ocr_image_documents_are_pending():
    assert fast_gate(images_pdf([photo(4)])).verdict is Verdict.PENDING_OCR


# --- empty form (L1) with a fingerprint generated from a sample ---------------------------------
def test_fingerprint_from_template(template_fp):
    assert template_fp.template_id == "SUPPLIER_FORM/1"
    assert {"razon", "social", "representante"} <= template_fp.vocabulary


def test_empty_template_is_empty_form(template_fp):
    r = fast_gate(text_pdf(TEMPLATE_LINES), fingerprints=(template_fp,))
    assert (r.verdict, r.reason, r.layer, r.template_id) == (
        Verdict.NO_CONTENT,
        NoContentReason.EMPTY_FORM,
        DecisionLayer.L1_TEMPLATE,
        "SUPPLIER_FORM/1",
    )


def test_filled_template_passes(template_fp):
    filled = text_pdf(TEMPLATE_LINES, extra=FILLED_VALUES)
    assert fast_gate(filled, fingerprints=(template_fp,)).verdict is Verdict.PASS


def test_without_fingerprints_an_empty_template_passes():
    """L1 needs fingerprints: until a TEMPLATE is uploaded, the agent handles empty forms."""
    assert fast_gate(text_pdf(TEMPLATE_LINES)).verdict is Verdict.PASS


def test_scanned_template_uses_ocr():
    ocr = FakeOcr(" ".join(TEMPLATE_LINES))
    fp = fingerprint_from_pdf(images_pdf([scanned_text(5)]), "T/1", "scan.pdf", ocr=ocr)
    assert ocr.calls == 1 and "representante" in fp.vocabulary


def test_template_without_text_is_rejected():
    with pytest.raises(EmptyTemplate):
        fingerprint_from_pdf(text_pdf(["Solo un título"]), "T/1", "short.pdf")
    with pytest.raises(EmptyTemplate):  # scanned and no OCR available
        fingerprint_from_pdf(images_pdf([scanned_text(6)]), "T/1", "scan.pdf")


# --- with content --------------------------------------------------------------------------------
def test_native_text_document_passes_without_ocr():
    ocr = FakeOcr("")
    r = fast_gate(text_pdf(LETTER_LINES), ocr=ocr)
    assert (r.verdict, r.layer, ocr.calls) == (Verdict.PASS, None, 0)


def test_blank_page_inside_a_document_is_only_reported():
    data = images_pdf([scanned_text(7), blank_scan(8), scanned_text(9)])
    r = fast_gate(data, ocr=FakeOcr(" ".join(LETTER_LINES)))
    assert r.verdict is Verdict.PASS
    assert r.blank_pages == [2]


def test_lazy_ocr_stops_once_content_is_proven():
    ocr = FakeOcr(" ".join(LETTER_LINES))
    r = fast_gate(images_pdf([scanned_text(i) for i in range(4)]), ocr=ocr)
    assert r.verdict is Verdict.PASS
    assert ocr.calls == 1
    assert sum(p.ocr_deferred for p in r.pages) == 3


def test_result_round_trip():
    r = fast_gate(text_pdf(LETTER_LINES))
    assert type(r).from_dict(json.loads(json.dumps(r.to_dict()))) == r


# --- text ----------------------------------------------------------------------------------------
def test_tokenize_normalizes_and_keeps_dates():
    assert fg_text.tokenize("Bermúdez 10/01/2026 Ñ a") == ["bermudez", "10/01/2026"]


@pytest.mark.parametrize(
    ("a", "b", "ok"),
    [("tiempo", "tlempo", True), ("tiempo", "tiempos", True), ("tiempo", "tempos", False)],
)
def test_within_one_edit(a, b, ok):
    assert fg_text.within_one_edit(a, b) is ok


def test_meaningful_new_tokens():
    vocab = frozenset({"tiempo", "nombre", "2do"})
    assert not fg_text.is_meaningful_new("tlempo", vocab)  # OCR typo
    assert not fg_text.is_meaningful_new("coa", vocab)  # fragment
    for noise in ("0", "2da", "3re"):
        assert not fg_text.is_meaningful_new(noise, vocab)
    for data in ("45", "2026", "12/05/2026", "rivera"):
        assert fg_text.is_meaningful_new(data, vocab)


# --- sources -------------------------------------------------------------------------------------
def test_local_source_from_files(tmp_path, template_fp):
    path = tmp_path / "SUPPLIER_FORM.json"
    path.write_text(dump_type_fingerprints("SUPPLIER_FORM", [template_fp]), "utf-8")
    assert LocalFingerprintSource.from_files([path]).load() == (template_fp,)


def test_s3_source_reads_every_type_and_caches(template_fp):
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="samples")
        body = dump_type_fingerprints("SUPPLIER_FORM", [template_fp])
        s3.put_object(Bucket="samples", Key="fingerprints/SUPPLIER_FORM.json", Body=body)
        s3.put_object(Bucket="samples", Key="fingerprints/README.txt", Body=b"ignored")
        source = S3FingerprintSource(s3, "samples", ttl_seconds=300)
        assert source.load() == (template_fp,)
        s3.delete_object(Bucket="samples", Key="fingerprints/SUPPLIER_FORM.json")
        assert source.load() == (template_fp,)  # cached


# --- CLI -----------------------------------------------------------------------------------------
def test_cli_fastgate(tmp_path, capsys):
    template = tmp_path / "template.pdf"
    template.write_bytes(text_pdf(TEMPLATE_LINES))
    filled = tmp_path / "filled.pdf"
    filled.write_bytes(text_pdf(TEMPLATE_LINES, extra=FILLED_VALUES))

    assert cli.main(["fastgate", str(template), "--template", str(template)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["verdict"], out["reason"]) == ("NO_CONTENT", "EMPTY_FORM")

    assert cli.main(["fastgate", str(filled), "--template", str(template)]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "PASS"
