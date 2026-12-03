# SPDX-License-Identifier: Apache-2.0
"""Acceso del agente al documento: texto por página (reutiliza FastGate y hace OCR solo lo
que falte) e imágenes de página. pdfium no es thread-safe: todo acceso va con un lock."""

from __future__ import annotations

import io
import threading
from dataclasses import dataclass, field

import pypdfium2 as pdfium
from PIL import Image

from docval.fastgate import FastGateResult, OcrProvider
from docval.fastgate.gate import PageSource
from docval.fastgate.pdfio import render


@dataclass
class DocumentContext:
    data: bytes
    gate: FastGateResult
    ocr: OcrProvider | None = None
    ocr_dpi: int = 150
    image_max_side: int = 1100  # ~600–900 tokens de imagen por página en Claude
    max_chars_per_page: int = 6000
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _texts: dict[int, str] = field(default_factory=dict, repr=False)
    ocr_calls: int = 0
    images_sent: int = 0

    def __post_init__(self) -> None:
        for p in self.gate.pages:
            if not p.ocr_deferred:
                self._texts[p.number] = p.text

    @property
    def page_count(self) -> int:
        return self.gate.pages_total

    def is_image_page(self, number: int) -> bool:
        page = next((p for p in self.gate.pages if p.number == number), None)
        return page is not None and page.source is PageSource.IMAGE

    def page_text(self, number: int) -> str:
        """Texto de la página (base 1). Hace OCR bajo demanda si FastGate lo dejó pendiente."""
        if not 1 <= number <= self.page_count:
            return ""
        if number not in self._texts:
            text = ""
            if self.ocr is not None:
                with self._lock:
                    img = self._render(number, self.ocr_dpi)
                text = self.ocr.detect_text(img).text
                self.ocr_calls += 1
            self._texts[number] = text
        return self._texts[number][: self.max_chars_per_page]

    def page_image_jpeg(self, number: int) -> bytes:
        with self._lock:
            img = self._render(number, 110)
        img.thumbnail((self.image_max_side, self.image_max_side))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=80)
        self.images_sent += 1
        return buf.getvalue()

    def _render(self, number: int, dpi: int) -> Image.Image:
        doc = pdfium.PdfDocument(self.data)
        try:
            page = doc[number - 1]
            try:
                return render(page, dpi)
            finally:
                page.close()
        finally:
            doc.close()
