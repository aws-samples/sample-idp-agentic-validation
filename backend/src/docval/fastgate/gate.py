# SPDX-License-Identifier: Apache-2.0
"""FastGate: decide SIN IA si un PDF no tiene contenido. Corre al terminar cada subida.

Fase 1, por página (barata, sin servicios externos):
  L0  sin objetos → en blanco (no hace falta renderizar)
      texto nativo → se cuentan las palabras
      sin texto nativo → L2: ¿hay tinta real en la hoja? no → en blanco; sí → necesita OCR
Fase 2, OCR perezoso (Textract) solo de las páginas que lo necesitan, en orden. Se detiene en
cuanto el contenido queda demostrado; el resto lo procesa después la extracción del agente.

Por documento:
  todas las páginas en blanco            → INVALID_NO_CONTENT / BLANK
  menos de `min_words` en todo el doc    → BLANK, o NOT_DOCUMENT si es una foto/imagen
  el texto es solo el de una plantilla   → EMPTY_FORM (L1)
  si no                                  → PASS (sigue a la validación con IA)
Una página en blanco dentro de un documento con contenido NO lo invalida (`blank_pages`).
"""

from __future__ import annotations

import dataclasses
import time
from dataclasses import dataclass, field
from enum import StrEnum

from docval.fastgate import imaging, pdfio, text
from docval.fastgate.ocr import NoOcr, OcrProvider
from docval.fastgate.settings import FastGateSettings
from docval.models import DecisionLayer, NoContentReason


class Verdict(StrEnum):
    NO_CONTENT = "NO_CONTENT"
    UNREADABLE = "UNREADABLE"
    # Veredicto, no contraseña: tiene contenido → validación con IA
    PASS = "PASS"  # noqa: S105  # nosec B105
    PENDING_OCR = "PENDING_OCR"  # solo sin proveedor de OCR (pruebas locales)


class PageSource(StrEnum):
    EMPTY = "EMPTY"  # sin objetos
    NATIVE = "NATIVE"  # texto nativo
    IMAGE = "IMAGE"  # sin texto nativo: imagen o escaneo


@dataclass
class PageAnalysis:
    number: int  # base 1
    source: PageSource
    blank: bool
    words: int = 0
    text: str = ""
    needs_ocr: bool = False
    ocr_used: bool = False
    paper_like: bool | None = None
    ink_ratio: float | None = None
    components: int | None = None
    colorfulness: float | None = None

    @property
    def ocr_deferred(self) -> bool:
        """Necesitaba OCR, pero no hizo falta para decidir (lo hará la extracción)."""
        return self.needs_ocr and not self.ocr_used


@dataclass
class FastGateResult:
    verdict: Verdict
    layer: DecisionLayer | None
    reason: NoContentReason | None = None
    unreadable_code: str | None = None
    pages_total: int = 0
    pages: list[PageAnalysis] = field(default_factory=list)
    template_id: str | None = None
    latency_ms: float = 0.0
    truncated: bool = False

    @property
    def blank_pages(self) -> list[int]:
        return [p.number for p in self.pages if p.blank]

    @property
    def words(self) -> int:
        return sum(p.words for p in self.pages)

    @property
    def ocr_pages(self) -> int:
        return sum(p.ocr_used for p in self.pages)

    def to_dict(self) -> dict:
        """Serializable (JSON). Incluye el texto por página para reutilizarlo en el agente."""
        d = dataclasses.asdict(self)
        d["verdict"] = self.verdict.value
        d["layer"] = self.layer.value if self.layer else None
        d["reason"] = self.reason.value if self.reason else None
        for p in d["pages"]:
            p["source"] = p["source"].value if isinstance(p["source"], PageSource) else p["source"]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> FastGateResult:
        pages = [
            PageAnalysis(**{**p, "source": PageSource(p["source"])}) for p in d.get("pages", [])
        ]
        return cls(
            verdict=Verdict(d["verdict"]),
            layer=DecisionLayer(d["layer"]) if d.get("layer") else None,
            reason=NoContentReason(d["reason"]) if d.get("reason") else None,
            unreadable_code=d.get("unreadable_code"),
            pages_total=d.get("pages_total", 0),
            pages=pages,
            template_id=d.get("template_id"),
            latency_ms=d.get("latency_ms", 0.0),
            truncated=d.get("truncated", False),
        )


def fast_gate(
    data: bytes,
    settings: FastGateSettings | None = None,
    ocr: OcrProvider | None = None,
    fingerprints: tuple[text.TemplateFingerprint, ...] | None = None,
) -> FastGateResult:
    s = settings or FastGateSettings()
    started = time.perf_counter()
    try:
        # Sin huellas (aún no se subieron plantillas) la capa L1 no aplica; el resto sí
        result = _run(data, s, ocr or NoOcr(), tuple(fingerprints or ()))
    except pdfio.UnreadablePdf as exc:
        result = FastGateResult(
            Verdict.UNREADABLE, DecisionLayer.PRECHECK, unreadable_code=exc.code
        )
    except Exception as exc:  # pdfium falla al leer páginas de un PDF dañado
        result = FastGateResult(
            Verdict.UNREADABLE,
            DecisionLayer.PRECHECK,
            unreadable_code=f"CORRUPT:{type(exc).__name__}",
        )
    result.latency_ms = (time.perf_counter() - started) * 1000
    return result


def _template_match(pages: list[PageAnalysis], fps: tuple[text.TemplateFingerprint, ...]):
    tokens = [t for p in pages for t in text.tokenize(p.text)]
    return text.best_template_match(tokens, fps)


def _is_empty_form(match: text.TemplateMatch | None, s: FastGateSettings) -> bool:
    return (
        match is not None
        and match.doc_tokens >= s.template_min_tokens
        and match.precision >= s.template_min_precision
        and len(match.new_tokens) <= s.template_max_new_tokens
    )


def _content_proven(pages: list[PageAnalysis], s, fps) -> bool:
    """Suficientes palabras y demasiados datos nuevos para ser una plantilla vacía."""
    if sum(p.words for p in pages) < s.min_words:
        return False
    match = _template_match(pages, fps)
    return match is None or len(match.new_tokens) > s.template_max_new_tokens


def _run(data: bytes, s: FastGateSettings, ocr: OcrProvider, fps) -> FastGateResult:
    doc = pdfio.open_pdf(data, s.max_file_mb * 1024 * 1024, s.max_pages_hard)
    try:
        total = len(doc)
        pages = [_analyze_page(doc[i], i + 1, s) for i in range(min(total, s.max_pages))]
        res = FastGateResult(
            Verdict.PASS, None, pages_total=total, pages=pages, truncated=total > s.max_pages
        )

        if all(p.blank for p in pages):
            res.verdict, res.reason = Verdict.NO_CONTENT, NoContentReason.BLANK
            any_rendered = any(p.source is PageSource.IMAGE for p in pages)
            res.layer = DecisionLayer.L2_INK if any_rendered else DecisionLayer.L0_STRUCTURE
            return res

        # Fase 2: OCR perezoso
        for p in pages:
            if not p.needs_ocr:
                continue
            if _content_proven(pages, s, fps):
                break
            if isinstance(ocr, NoOcr):
                res.verdict = Verdict.PENDING_OCR
                return res
            page = doc[p.number - 1]
            try:
                result = ocr.detect_text(
                    pdfio.render(page, s.ocr_dpi, max_pixels=s.max_render_pixels)
                )
            finally:
                page.close()
            p.ocr_used, p.words, p.text = True, result.words, result.text
    finally:
        doc.close()

    if res.words < s.min_words:
        photo = any(
            p.source is PageSource.IMAGE and not p.blank and not p.paper_like for p in pages
        )
        res.verdict = Verdict.NO_CONTENT
        res.reason = NoContentReason.NOT_DOCUMENT if photo else NoContentReason.BLANK
        res.layer = DecisionLayer.L3_OCR if res.ocr_pages else DecisionLayer.L0_STRUCTURE
        return res

    match = _template_match(pages, fps)
    if match is not None and _is_empty_form(match, s):
        res.verdict, res.reason = Verdict.NO_CONTENT, NoContentReason.EMPTY_FORM
        res.layer, res.template_id = DecisionLayer.L1_TEMPLATE, match.template_id
    return res


def _analyze_page(page, number: int, s: FastGateSettings) -> PageAnalysis:
    try:
        objects = pdfio.page_objects(page)
        if objects.total == 0:
            return PageAnalysis(number, PageSource.EMPTY, blank=True)
        native = pdfio.native_text(page)
        words = text.word_count(native)
        if words > 0:
            return PageAnalysis(number, PageSource.NATIVE, blank=False, words=words, text=native)
        ink = imaging.ink_stats(pdfio.render(page, s.render_dpi, max_pixels=s.max_render_pixels), s)
    finally:
        page.close()
    blank = ink.is_blank(s)
    return PageAnalysis(
        number,
        PageSource.IMAGE,
        blank=blank,
        needs_ocr=not blank,
        paper_like=ink.paper_like,
        ink_ratio=ink.ink_ratio,
        components=ink.components,
        colorfulness=ink.colorfulness,
    )
