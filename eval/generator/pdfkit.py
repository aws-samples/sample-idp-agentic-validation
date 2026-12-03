# SPDX-License-Identifier: Apache-2.0
"""Utilidades PDF deterministas: canvas, marca de agua, firmas, escaneo simulado y overlays."""

from __future__ import annotations

import hashlib
import io
import random
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Literal

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFilter
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, ByteStringObject
from reportlab import rl_config
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from eval.generator.spec import VisualVariant

rl_config.invariant = 1  # PDFs reproducibles: fechas e /ID fijos en reportlab
PAGE_W, PAGE_H = letter
WATERMARK = "MUESTRA — DOCUMENTO FICTICIO"
PRODUCER = "doc-validator synthetic dataset generator"


def new_canvas(buf: io.BytesIO, pagesize: tuple[float, float] = letter) -> Canvas:
    c = Canvas(buf, pagesize=pagesize, invariant=1, pageCompression=1)
    c.setAuthor("doc-validator")
    c.setCreator(PRODUCER)
    c.setProducer(PRODUCER)
    return c


def watermark(c: Canvas, w: float = PAGE_W, h: float = PAGE_H) -> None:
    c.saveState()
    c.setFillColorRGB(0.5, 0.5, 0.5)
    c.setFillAlpha(0.15)
    c.translate(w / 2, h / 2)
    c.rotate(45)
    size = max(18, min(w, h) / 14)
    c.setFont("Helvetica-Bold", size)
    c.drawCentredString(0, 0, WATERMARK)
    c.restoreState()


def signature(c: Canvas, x: float, y: float, width: float, rng: random.Random) -> None:
    """Firma manuscrita simulada (trazos Bézier)."""
    c.saveState()
    c.setStrokeColorRGB(0.05, 0.1, 0.35)
    c.setLineWidth(rng.uniform(0.7, 1.2))
    p = c.beginPath()
    cx, cy = x, y
    p.moveTo(cx, cy)
    steps = rng.randint(4, 7)
    for _ in range(steps):
        nx = cx + width / steps
        p.curveTo(
            cx + rng.uniform(0, width / steps),
            cy + rng.uniform(4, 14),
            nx - rng.uniform(0, width / steps),
            cy - rng.uniform(2, 10),
            nx,
            y + rng.uniform(-3, 5),
        )
        cx = nx
    c.drawPath(p, stroke=1, fill=0)
    c.line(x + width * 0.1, y - 4, x + width * rng.uniform(0.6, 0.95), y - rng.uniform(2, 6))
    c.restoreState()


def finalize_writer(writer: PdfWriter, key: str) -> bytes:
    """Fija metadatos e /ID derivados de `key` para que el hash sea reproducible."""
    writer.add_metadata({"/Producer": PRODUCER, "/Creator": PRODUCER})
    digest = hashlib.md5(key.encode(), usedforsecurity=False).digest()
    writer._ID = ArrayObject([ByteStringObject(digest), ByteStringObject(digest)])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def page_count(pdf_bytes: bytes) -> int:
    return len(PdfReader(io.BytesIO(pdf_bytes)).pages)


def render_pages(pdf_bytes: bytes, dpi: int) -> list[Image.Image]:
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        return [doc[i].render(scale=dpi / 72).to_pil().convert("RGB") for i in range(len(doc))]
    finally:
        doc.close()


ImageLayout = Literal["letter_full", "fit_image", "letter_centered"]
# Formas en que un portal convierte una foto a PDF (el portal del cliente convierte todo a PDF antes de enviarlo):
#   letter_full     -> la imagen se estira a la página carta completa
#   fit_image       -> la página toma el tamaño de la imagen
#   letter_centered -> página carta, imagen centrada con proporción y márgenes blancos
IMAGE_LAYOUTS: tuple[ImageLayout, ...] = ("fit_image", "letter_centered", "letter_full")


def images_to_pdf(
    images: Iterable[Image.Image],
    *,
    quality: int = 80,
    layout: ImageLayout = "letter_full",
    margin: float = 36.0,
) -> bytes:
    """Mete imágenes en un PDF (una por página) como JPEG, sin capa de texto."""
    buf = io.BytesIO()
    c: Canvas | None = None
    for img in images:
        jpeg = io.BytesIO()
        img.convert("RGB").save(jpeg, "JPEG", quality=quality, optimize=False)
        jpeg.seek(0)
        if layout == "fit_image":
            size = (img.width * 72 / 96, img.height * 72 / 96)
            box = (0.0, 0.0, size[0], size[1])
        elif layout == "letter_centered":
            size = letter
            scale = min((size[0] - 2 * margin) / img.width, (size[1] - 2 * margin) / img.height)
            w, h = img.width * scale, img.height * scale
            box = ((size[0] - w) / 2, (size[1] - h) / 2, w, h)
        else:
            size = letter
            box = (0.0, 0.0, size[0], size[1])
        if c is None:
            c = new_canvas(buf, pagesize=size)
        else:
            c.setPageSize(size)
        c.drawImage(ImageReader(jpeg), box[0], box[1], width=box[2], height=box[3])
        c.showPage()
    assert c is not None, "images_to_pdf requiere al menos una imagen"
    c.save()
    return buf.getvalue()


def _shadow(img: Image.Image, rng: random.Random) -> Image.Image:
    w, h = img.size
    mask = np.ones((h, w), dtype=np.float32)
    edge = rng.choice(["left", "right", "top", "bottom"])
    band = int((w if edge in ("left", "right") else h) * rng.uniform(0.04, 0.1))
    ramp = np.linspace(0.55, 1.0, band, dtype=np.float32)
    if edge == "left":
        mask[:, :band] *= ramp[None, :]
    elif edge == "right":
        mask[:, -band:] *= ramp[::-1][None, :]
    elif edge == "top":
        mask[:band, :] *= ramp[:, None]
    else:
        mask[-band:, :] *= ramp[::-1][:, None]
    arr = np.asarray(img, dtype=np.float32) * mask[..., None]
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8))


def scan_page(
    img: Image.Image,
    rng: random.Random,
    variant: VisualVariant,
    *,
    light: bool = False,
    shadow: bool = True,
) -> Image.Image:
    """Efecto de escaneo: tinte de papel, rotación, ruido, sombra en un borde."""
    tint = rng.choice(variant.paper_tints)
    arr = np.asarray(img.convert("RGB"), dtype=np.float32)
    paper = np.array(tint, dtype=np.float32)
    # el blanco se convierte en el color del papel; la tinta se mantiene
    arr = arr / 255.0 * paper
    if light:
        arr = 255 - (255 - arr) * rng.uniform(0.25, 0.4)  # escaneo muy claro
    np_rng = np.random.default_rng(rng.randrange(2**32))
    arr += np_rng.normal(0, rng.uniform(*variant.noise_sigma), arr.shape)
    out = Image.fromarray(arr.clip(0, 255).astype(np.uint8))
    lo, hi = variant.rotation_deg
    angle = rng.uniform(lo, hi) * (rng.choice([-1, 1]) if lo < 0 and hi < 0 else 1)
    out = out.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=tint, expand=False)
    if shadow:
        out = _shadow(out, rng)
    return out


def scan_pdf(
    pdf_bytes: bytes,
    rng: random.Random,
    variant: VisualVariant,
    *,
    light: bool = False,
) -> bytes:
    pages = render_pages(pdf_bytes, variant.scan_dpi)
    scanned = [scan_page(p, rng, variant, light=light) for p in pages]
    return images_to_pdf(scanned, quality=rng.randint(*variant.jpeg_quality))


OverlayFn = Callable[[Canvas, int], None]  # (canvas, índice de página)


def overlay_template(
    template: Path,
    draw: OverlayFn,
    key: str,
    *,
    with_watermark: bool = True,
    pages: Iterable[int] | None = None,
) -> bytes:
    """Dibuja `draw` sobre cada página de una plantilla y combina con pypdf."""
    reader = PdfReader(str(template))
    selected = list(pages) if pages is not None else list(range(len(reader.pages)))
    buf = io.BytesIO()
    c = new_canvas(buf)
    for idx in selected:
        mb = reader.pages[idx].mediabox
        c.setPageSize((float(mb.width), float(mb.height)))
        draw(c, idx)
        if with_watermark:
            watermark(c, float(mb.width), float(mb.height))
        c.showPage()
    c.save()
    overlay = PdfReader(io.BytesIO(buf.getvalue()))
    writer = PdfWriter()
    for pos, idx in enumerate(selected):
        page = writer.add_page(reader.pages[idx])
        page.merge_page(overlay.pages[pos])
    return finalize_writer(writer, key)


def copy_template(template: Path, key: str) -> bytes:
    """Copia fiel de una plantilla (re-escrita con /ID fijo)."""
    writer = PdfWriter(clone_from=PdfReader(str(template)))
    return finalize_writer(writer, key)


def merge_pdfs(parts: list[bytes], key: str) -> bytes:
    writer = PdfWriter()
    for part in parts:
        for page in PdfReader(io.BytesIO(part)).pages:
            writer.add_page(page)
    return finalize_writer(writer, key)


def blank_page_image(dpi: int, color: tuple[int, int, int] = (255, 255, 255)) -> Image.Image:
    return Image.new("RGB", (int(8.5 * dpi), int(11 * dpi)), color)


def soften(img: Image.Image, radius: float) -> Image.Image:
    return img.filter(ImageFilter.GaussianBlur(radius))


def draw_text_block(draw: ImageDraw.ImageDraw, xy: tuple[int, int], lines: list[str], fill) -> None:
    x, y = xy
    for line in lines:
        draw.text((x, y), line, fill=fill)
        y += 14
