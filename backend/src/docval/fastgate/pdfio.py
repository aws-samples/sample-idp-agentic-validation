# SPDX-License-Identifier: Apache-2.0
"""Lectura de PDF con pdfium: precheck, objetos por página (L0), texto nativo y render."""

from __future__ import annotations

import math
from dataclasses import dataclass

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image

PDF_MAGIC = b"%PDF-"


class UnreadablePdf(Exception):
    """El archivo no es un PDF legible. `code` va a los logs (nunca el contenido)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass(frozen=True)
class PageObjects:
    text: int
    image: int
    path: int
    other: int

    @property
    def total(self) -> int:
        return self.text + self.image + self.path + self.other


def open_pdf(data: bytes, max_bytes: int, max_pages_hard: int | None = None) -> pdfium.PdfDocument:
    if not data:
        raise UnreadablePdf("EMPTY_FILE")
    if len(data) > max_bytes:
        raise UnreadablePdf("TOO_LARGE", f"{len(data)} bytes")
    if PDF_MAGIC not in data[:1024]:
        raise UnreadablePdf("NOT_PDF")
    try:
        doc = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:  # corrupto, truncado sin recuperación o cifrado
        msg = str(exc).lower()
        raise UnreadablePdf("ENCRYPTED" if "password" in msg else "CORRUPT", str(exc)) from exc
    if len(doc) == 0:
        doc.close()
        raise UnreadablePdf("NO_PAGES")
    if max_pages_hard is not None and len(doc) > max_pages_hard:
        pages = len(doc)
        doc.close()
        raise UnreadablePdf("TOO_MANY_PAGES", f"{pages} pages")
    return doc


def page_objects(page: pdfium.PdfPage) -> PageObjects:
    counts = {"text": 0, "image": 0, "path": 0, "other": 0}
    kinds = {
        pdfium_c.FPDF_PAGEOBJ_TEXT: "text",
        pdfium_c.FPDF_PAGEOBJ_IMAGE: "image",
        pdfium_c.FPDF_PAGEOBJ_PATH: "path",
    }
    for obj in page.get_objects(max_depth=4):
        counts[kinds.get(obj.type, "other")] += 1
    return PageObjects(**counts)


def native_text(page: pdfium.PdfPage) -> str:
    textpage = page.get_textpage()
    try:
        return textpage.get_text_bounded()
    finally:
        textpage.close()


def render(
    page: pdfium.PdfPage, dpi: int, *, gray: bool = False, max_pixels: int | None = None
) -> Image.Image:
    scale = dpi / 72
    if max_pixels:
        w, h = page.get_size()
        if w * h * scale * scale > max_pixels:
            scale = math.sqrt(max_pixels / (w * h))
    bitmap = page.render(scale=scale, grayscale=gray)
    img = bitmap.to_pil()
    return img.convert("L" if gray else "RGB")
