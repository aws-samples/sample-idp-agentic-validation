# SPDX-License-Identifier: Apache-2.0
"""Builders WITHOUT content (BLANK / EMPTY_FORM / NOT_DOCUMENT), controls and unreadable files.

No-content cases carry no watermark: a blank page has to stay truly blank.
"""

from __future__ import annotations

import io
from collections.abc import Callable

from PIL import Image
from pypdf import PdfReader, PdfWriter

from eval.generator import documents, images, pdfkit
from eval.generator.spec import BuildCtx, Built

NEAR_WHITE_LINES = ("Texto casi invisible", "Contenido oculto", "Nota", "Lorem ipsum dolor sit")
MEME_TEXTS = {"meme", "screenshot_chat", "screenshot_app"}


def _empty_pages(n: int, draw: Callable | None = None) -> bytes:
    buf = io.BytesIO()
    c = pdfkit.new_canvas(buf)
    for i in range(n):
        if draw:
            draw(c, i)
        c.showPage()
    c.save()
    return buf.getvalue()


def _to_portrait(img: Image.Image) -> Image.Image:
    """Centre crop with letter proportions (a photo "disguised" as a document)."""
    target = 8.5 / 11
    w, h = img.size
    if w / h > target:
        nw = int(h * target)
        img = img.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    else:
        nh = int(w / target)
        img = img.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    return img.resize((850, 1100))


def _quality(ctx: BuildCtx) -> int:
    return ctx.rng.randint(*ctx.variant.jpeg_quality)


def build_no_content(ctx: BuildCtx, subcategory: str, index: int = 0) -> Built:
    rng, variant = ctx.rng, ctx.variant
    q = _quality(ctx)
    layout = pdfkit.IMAGE_LAYOUTS[index % len(pdfkit.IMAGE_LAYOUTS)]
    form = documents.FORMS[index % len(documents.FORMS)]
    match subcategory:
        case "blank_digital_1p":
            return Built(_empty_pages(1), [1], [])
        case "blank_digital_multi":
            n = rng.randint(2, 5)
            return Built(_empty_pages(n), list(range(1, n + 1)), [])
        case "blank_scan_noise":
            n = rng.randint(1, 3)
            pages = [images.blank_scan(rng, variant, borders=False) for _ in range(n)]
            return Built(pdfkit.images_to_pdf(pages, quality=q), list(range(1, n + 1)), [], True)
        case "blank_scan_borders":
            img = images.blank_scan(rng, variant, borders=True)
            return Built(pdfkit.images_to_pdf([img], quality=q), [1], [], True)
        case "blank_artifacts":
            img = images.blank_artifacts(rng, variant)
            return Built(pdfkit.images_to_pdf([img], quality=q), [1], [], True)
        case "blank_phone_photo":
            img = images.blank_phone_photo(rng, variant)
            return Built(pdfkit.images_to_pdf([img], quality=q, layout=layout), [1], [], True)
        case "blank_header_only":

            def header(c, _):
                c.setFillColorRGB(0.3, 0.35, 0.5)
                c.circle(80, 740, 14, fill=1, stroke=0)
                c.setFont("Helvetica-Bold", 10)
                c.drawString(102, 736, rng.choice(["Documento", "Anexo", "Expediente"]))
                c.line(72, 722, 540, 722)

            return Built(_empty_pages(rng.randint(1, 3), header), [], [])
        case "near_blank_words":
            words = rng.choice([["Página 1"], ["Anexo"], ["Documento", "adjunto"], ["1"]])

            def few(c, _):
                c.setFont("Helvetica", 11)
                c.drawString(rng.randint(72, 400), rng.randint(100, 700), " ".join(words))

            return Built(_empty_pages(1, few), [], [])
        case "empty_form_digital":
            return Built(documents.form_pdf(form, rng)[0], [], [])
        case "empty_form_scan":
            data, text = documents.form_pdf(form, rng)
            return Built(pdfkit.scan_pdf(data, rng, variant), [], [text], True)
        case "empty_form_signature_only":
            return Built(documents.form_pdf(form, rng, signature=True)[0], [], [])
        case "near_white_text":
            shade = rng.randint(250, 254) / 255

            def faint(c, _):
                c.setFillColorRGB(shade, shade, shade)
                c.setFont("Helvetica", 12)
                for i in range(rng.randint(6, 12)):
                    c.drawString(72, 700 - i * 28, rng.choice(NEAR_WHITE_LINES))

            return Built(_empty_pages(1, faint), [], [])
        case "pixel_noise":
            n = rng.randint(1, 2)
            pages = [images.pixel_noise(rng, variant) for _ in range(n)]
            return Built(pdfkit.images_to_pdf(pages, quality=q), list(range(1, n + 1)), [], True)
        case "perturbed_template":
            data, text = documents.form_pdf(form, rng)
            pages = [
                images.perturbed_page(p, rng, variant)
                for p in pdfkit.render_pages(data, variant.scan_dpi)
            ]
            return Built(pdfkit.images_to_pdf(pages, quality=q), [], [f"{text} . , ;"], True)
        case "doc_like_image":
            img = _to_portrait(images.doc_like_image(rng, variant))
            return Built(pdfkit.images_to_pdf([img], quality=q), [], [""])
        case "photo_fullpage_wrapped":
            src = rng.choice([images.photo_pet, images.photo_landscape, images.photo_food])
            img = _to_portrait(src(rng, variant))
            return Built(pdfkit.images_to_pdf([img], quality=q), [], [""])
    if subcategory in images.PHOTO_BUILDERS:
        img = images.PHOTO_BUILDERS[subcategory](rng, variant)
        text = "texto visible en la imagen de una red social" if subcategory in MEME_TEXTS else ""
        return Built(pdfkit.images_to_pdf([img], quality=q, layout=layout), [], [text])
    raise ValueError(f"subcategory without a builder: {subcategory}")


def build_control(ctx: BuildCtx, subcategory: str, index: int = 0) -> Built:
    """Documents WITH content: FastGate must let them pass."""
    rng, variant = ctx.rng, ctx.variant
    form = documents.FORMS[index % len(documents.FORMS)]
    match subcategory:
        case "ctrl_native":
            return Built(documents.content_pdf(rng, ctx.key)[0], [], [])
        case "ctrl_scanned":
            data, texts = documents.content_pdf(rng, ctx.key)
            return Built(pdfkit.scan_pdf(data, rng, variant), [], texts, True)
        case "ctrl_phone_photo":
            data, texts = documents.content_pdf(rng, ctx.key)
            pages = pdfkit.render_pages(data, 110)
            photos = [images.phone_photo_of(p, rng, variant) for p in pages]
            layout = pdfkit.IMAGE_LAYOUTS[index % len(pdfkit.IMAGE_LAYOUTS)]
            return Built(
                pdfkit.images_to_pdf(photos, quality=_quality(ctx), layout=layout), [], texts, True
            )
        case "ctrl_blank_backside":
            data, texts = documents.content_pdf(rng, ctx.key)
            scanned = index % 2 == 1
            if scanned:
                data = pdfkit.scan_pdf(data, rng, variant)
            return _insert_blank_pages(data, texts if scanned else [], ctx, scanned)
        case "ctrl_filled_form":
            return Built(documents.form_pdf(form, rng, filled=True)[0], [], [])
        case "ctrl_filled_form_scan":
            data, text = documents.form_pdf(form, rng, filled=True)
            return Built(pdfkit.scan_pdf(data, rng, variant), [], [text], True)
        case "ctrl_signature_last_page":
            data, _ = documents.content_pdf(rng, ctx.key)

            def sig(c, _):
                c.setFont("Helvetica", 9)
                c.drawString(72, 210, "Firma:")
                pdfkit.signature(c, 110, 210, 140, rng)

            merged = pdfkit.merge_pdfs([data, _empty_pages(1, sig)], ctx.key)
            return Built(merged, [], [])
    raise ValueError(f"subcategory without a builder: {subcategory}")


def _insert_blank_pages(data: bytes, texts: list[str], ctx: BuildCtx, scanned: bool) -> Built:
    """Interleaves blank backsides in a document with content (they are only reported)."""
    reader = PdfReader(io.BytesIO(data))
    if scanned:
        blank_img = images.blank_scan(ctx.rng, ctx.variant, borders=False)
        blank = pdfkit.images_to_pdf([blank_img], quality=75)
    else:
        blank = _empty_pages(1)
    blank_page = PdfReader(io.BytesIO(blank)).pages[0]
    writer = PdfWriter()
    positions: list[int] = []
    for page in reader.pages:
        writer.add_page(page)
        writer.add_page(blank_page)
        positions.append(len(writer.pages))
    return Built(pdfkit.finalize_writer(writer, ctx.key), positions, texts, scanned)


def build_unreadable(ctx: BuildCtx, subcategory: str) -> Built:
    sample, _ = documents.content_pdf(ctx.rng, ctx.key)
    match subcategory:
        case "unreadable_truncated":
            return Built(sample[: int(len(sample) * 0.35)], [], [])
        case "unreadable_encrypted":
            writer = PdfWriter(clone_from=PdfReader(io.BytesIO(sample)))
            pdfkit.finalize_writer(writer, ctx.key)  # fixes /ID before encrypting
            # dummy public passwords: they only make the test PDF "unreadable"
            dummy_user, dummy_owner = "test-user", "test-owner"  # pragma: allowlist secret
            writer.encrypt(
                user_password=dummy_user, owner_password=dummy_owner, algorithm="RC4-128"
            )
            out = io.BytesIO()
            writer.write(out)
            return Built(out.getvalue(), [], [])
        case "unreadable_not_pdf":
            buf = io.BytesIO()
            images.photo_object(ctx.rng, ctx.variant).resize((400, 300)).save(buf, "PNG")
            return Built(buf.getvalue(), [], [])  # a PNG named .pdf
        case "unreadable_zero_bytes":
            return Built(b"", [], [])
    raise ValueError(f"subcategory without a builder: {subcategory}")
