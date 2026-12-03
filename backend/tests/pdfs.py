# SPDX-License-Identifier: Apache-2.0
"""Synthetic PDFs for the tests (reportlab for text, Pillow for image pages)."""

from __future__ import annotations

import io
import random

import numpy as np
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

PAGE_PX = (612, 792)  # letter at 72 dpi

LETTER_LINES = [
    "Extracto de la cuenta corriente de la Cooperativa Monte Verde",
    "Titular: Ana Rivera Torres  Cuenta TEST-****1234  Período: mayo 2026",
    "Saldo anterior $12,345.67  Depósitos $8,900.00  Saldo final $15,000.10",
]

# An empty form with enough vocabulary for the L1 layer (≥30 tokens)
TEMPLATE_LINES = [
    "Formulario de registro de proveedores",
    "Sección uno: datos generales de la empresa",
    "Nombre o razón social de la empresa",
    "Número de identificación tributaria",
    "Dirección física completa y código postal",
    "Teléfono de contacto y correo electrónico",
    "Sección dos: representante legal",
    "Nombre completo del representante legal",
    "Cargo que ocupa en la organización",
    "Firma del representante y fecha de presentación",
]

FILLED_VALUES = [
    "Panadería La Ceiba",
    "TAX-900-12-3456",
    "Calle Sol 12, Ponce 00730",
    "787-555-0123 contacto@ejemplo.test",
    "Juan Bermúdez Rivera",
    "Presidente",
    "15/03/2026",
]


def text_pdf(lines: list[str], pages: int = 1, extra: list[str] | None = None) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter, invariant=1)
    for _ in range(pages):
        y = 720
        for line in [*lines, *(extra or [])]:
            c.drawString(72, y, line)
            y -= 18
        c.showPage()
    c.save()
    return buf.getvalue()


def blank_pdf(pages: int = 2) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter, invariant=1)
    for _ in range(pages):
        c.showPage()
    c.save()
    return buf.getvalue()


def images_pdf(images: list[Image.Image]) -> bytes:
    buf = io.BytesIO()
    first, *rest = [img.convert("RGB") for img in images]
    first.save(buf, "PDF", save_all=True, append_images=rest, resolution=72)
    return buf.getvalue()


def blank_scan(seed: int = 0) -> Image.Image:
    """Grey-ish paper with sensor noise and no ink."""
    rng = np.random.default_rng(seed)
    w, h = PAGE_PX
    base = rng.normal(236, 3, (h, w)).clip(0, 255).astype("uint8")
    return Image.fromarray(base, "L").convert("RGB")


def scanned_text(seed: int = 0) -> Image.Image:
    """Paper with dark text-like bars (needs OCR to read)."""
    img = blank_scan(seed)
    d = ImageDraw.Draw(img)
    for k in range(14):
        d.rectangle([60, 80 + k * 32, 560, 92 + k * 32], fill=(25, 25, 25))
    return img


def photo(seed: int = 0) -> Image.Image:
    """A colourful 'photo' (not paper): gradients and shapes."""
    rnd = random.Random(seed)
    w, h = PAGE_PX
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        d.line([(0, y), (w, y)], fill=(40 + y * 120 // h, 120, 200 - y * 120 // h))
    for _ in range(12):
        x, y, r = rnd.randint(0, w), rnd.randint(0, h), rnd.randint(20, 120)
        color = (rnd.randint(0, 255), rnd.randint(0, 255), rnd.randint(0, 255))
        d.ellipse([x - r, y - r, x + r, y + r], fill=color)
    return img


def many_pages_pdf(n: int) -> bytes:
    return text_pdf(LETTER_LINES, pages=n)


def giant_page_pdf(width_pt: int, height_pt: int) -> bytes:
    """One page with a huge MediaBox and an object (so the gate must render it)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(width_pt, height_pt), invariant=1)
    c.rect(100, 100, 2000, 2000, fill=1)
    c.showPage()
    c.save()
    return buf.getvalue()
