# SPDX-License-Identifier: Apache-2.0
"""Imágenes 100% procedimentales (Pillow + numpy), sin modelos ni fotos de internet.

Fotos que no son documento (mascotas, paisajes, comida...), capturas de pantalla, memes y
hojas en blanco escaneadas o fotografiadas. Nunca hay personas ni caras.
"""

from __future__ import annotations

import random
from pathlib import Path

import numpy as np
import reportlab
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from eval.generator.spec import VisualVariant

PHOTO_SIZE = (1200, 900)


_FONT_DIR = Path(reportlab.__file__).parent / "fonts"


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """Vera (incluida en reportlab, versión fija): tiene acentos y ñ, y es igual en toda máquina."""
    return ImageFont.truetype(str(_FONT_DIR / ("VeraBd.ttf" if bold else "Vera.ttf")), size)


def _np_rng(rng: random.Random) -> np.random.Generator:
    return np.random.default_rng(rng.randrange(2**32))


def _gradient(size: tuple[int, int], top, bottom) -> Image.Image:
    w, h = size
    t = np.linspace(0, 1, h, dtype=np.float32)[:, None, None]
    arr = np.array(top, np.float32) * (1 - t) + np.array(bottom, np.float32) * t
    return Image.fromarray(np.repeat(arr, w, axis=1).astype(np.uint8))


def _photo_finish(img: Image.Image, rng: random.Random, blur: float = 1.2) -> Image.Image:
    """Textura de foto: ruido de sensor, viñeteado y un leve desenfoque."""
    arr = np.asarray(img, dtype=np.float32)
    h, w = arr.shape[:2]
    arr += _np_rng(rng).normal(0, rng.uniform(4, 9), arr.shape)
    yy, xx = np.mgrid[0:h, 0:w]
    d = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2)
    arr *= (1 - 0.35 * np.clip(d - 0.4, 0, 1))[..., None]
    out = Image.fromarray(arr.clip(0, 255).astype(np.uint8))
    return out.filter(ImageFilter.GaussianBlur(blur))


def _jitter(rng: random.Random, color, amount: int = 25):
    return tuple(max(0, min(255, c + rng.randint(-amount, amount))) for c in color)


def _texture(size, base, rng: random.Random, scale: int = 40) -> Image.Image:
    w, h = size
    small = _np_rng(rng).normal(0, 1, (h // scale + 2, w // scale + 2, 1))
    noise = np.asarray(
        Image.fromarray(((small[..., 0] + 3) * 40).clip(0, 255).astype(np.uint8)).resize(
            (w, h), Image.Resampling.BICUBIC
        ),
        dtype=np.float32,
    )
    arr = np.array(base, np.float32)[None, None, :] * (0.75 + noise[..., None] / 512)
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8))


# --- Fotos ---------------------------------------------------------------------------------
def photo_pet(rng: random.Random, variant: VisualVariant) -> Image.Image:
    kind = rng.choice(variant.pet_kinds)
    palette = rng.choice(variant.photo_palettes)
    img = _texture(PHOTO_SIZE, _jitter(rng, palette[0]), rng)  # sofá / alfombra
    d = ImageDraw.Draw(img)
    fur = _jitter(rng, rng.choice([(120, 90, 60), (230, 150, 70), (60, 60, 60), (220, 220, 210)]))
    cx, cy = rng.randint(450, 750), rng.randint(450, 600)
    d.ellipse([cx - 260, cy - 60, cx + 200, cy + 230], fill=fur)  # cuerpo
    hx, hy = cx + rng.choice([-230, 170]), cy - 90
    d.ellipse([hx - 120, hy - 110, hx + 120, hy + 100], fill=fur)  # cabeza
    if kind == "cat":
        d.polygon([(hx - 110, hy - 50), (hx - 80, hy - 190), (hx - 20, hy - 90)], fill=fur)
        d.polygon([(hx + 110, hy - 50), (hx + 80, hy - 190), (hx + 20, hy - 90)], fill=fur)
    elif kind == "dog":
        d.ellipse([hx - 150, hy - 60, hx - 90, hy + 90], fill=_jitter(rng, fur, 40))
        d.ellipse([hx + 90, hy - 60, hx + 150, hy + 90], fill=_jitter(rng, fur, 40))
    else:  # conejo
        d.ellipse([hx - 70, hy - 330, hx - 20, hy - 70], fill=fur)
        d.ellipse([hx + 20, hy - 330, hx + 70, hy - 70], fill=fur)
    eye = (25, 120, 40) if kind == "cat" else (30, 20, 10)
    for ex in (hx - 45, hx + 45):
        d.ellipse([ex - 18, hy - 30, ex + 18, hy + 6], fill=eye)
        d.ellipse([ex - 5, hy - 20, ex + 5, hy - 4], fill=(250, 250, 250))
    d.polygon([(hx - 12, hy + 25), (hx + 12, hy + 25), (hx, hy + 40)], fill=(200, 110, 120))
    d.line([(cx + 190, cy + 150), (cx + 320, cy + rng.randint(-40, 80))], fill=fur, width=35)
    return _photo_finish(img, rng, blur=1.5)


def photo_landscape(rng: random.Random, variant: VisualVariant) -> Image.Image:
    palette = rng.choice(variant.photo_palettes)
    img = _gradient(PHOTO_SIZE, _jitter(rng, (110, 170, 230)), _jitter(rng, (230, 220, 200)))
    d = ImageDraw.Draw(img)
    w, h = PHOTO_SIZE
    sx, sy = rng.randint(150, w - 150), rng.randint(80, 250)
    d.ellipse([sx - 60, sy - 60, sx + 60, sy + 60], fill=(255, 230, 150))
    horizon = rng.randint(450, 600)
    for layer in range(3):
        pts = [(0, h)]
        for x in range(0, w + 100, 100):
            pts.append((x, horizon - rng.randint(50, 250) + layer * 70))
        pts.append((w, h))
        d.polygon(pts, fill=_jitter(rng, palette[2], 20 + layer * 10))
    d.rectangle([0, horizon + 150, w, h], fill=_jitter(rng, (40, 110, 160)))  # mar / lago
    return _photo_finish(img, rng)


def photo_food(rng: random.Random, variant: VisualVariant) -> Image.Image:
    img = _texture(PHOTO_SIZE, _jitter(rng, (150, 100, 60)), rng, scale=25)  # mesa de madera
    d = ImageDraw.Draw(img)
    cx, cy = 600 + rng.randint(-80, 80), 450 + rng.randint(-50, 50)
    d.ellipse([cx - 380, cy - 300, cx + 380, cy + 300], fill=(245, 245, 240))
    d.ellipse([cx - 300, cy - 230, cx + 300, cy + 230], fill=(235, 235, 228))
    for _ in range(rng.randint(6, 14)):
        r = rng.randint(30, 90)
        x, y = cx + rng.randint(-220, 220), cy + rng.randint(-160, 160)
        color = rng.choice([(200, 60, 40), (240, 190, 60), (90, 160, 60), (130, 80, 40)])
        d.ellipse([x - r, y - r * 0.7, x + r, y + r * 0.7], fill=_jitter(rng, color))
    return _photo_finish(img, rng)


def photo_object(rng: random.Random, variant: VisualVariant) -> Image.Image:
    palette = rng.choice(variant.photo_palettes)
    img = _gradient(PHOTO_SIZE, _jitter(rng, palette[1]), _jitter(rng, (200, 200, 200)))
    d = ImageDraw.Draw(img)
    x, y = rng.randint(300, 600), rng.randint(250, 400)
    if rng.random() < 0.5:  # taza
        d.rectangle([x, y, x + 300, y + 380], fill=_jitter(rng, palette[0]))
        d.ellipse([x + 260, y + 90, x + 400, y + 260], outline=_jitter(rng, palette[0]), width=35)
    else:  # planta en maceta
        d.polygon(
            [(x, y + 300), (x + 300, y + 300), (x + 250, y + 520), (x + 50, y + 520)],
            fill=(170, 90, 50),
        )
        for _ in range(9):
            lx, ly = x + 150 + rng.randint(-160, 160), y + rng.randint(-150, 280)
            d.ellipse([lx - 60, ly - 25, lx + 60, ly + 25], fill=_jitter(rng, (50, 140, 60)))
    return _photo_finish(img, rng)


def photo_car(rng: random.Random, variant: VisualVariant) -> Image.Image:
    img = _gradient(PHOTO_SIZE, _jitter(rng, (150, 190, 230)), (120, 120, 120))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 620, 1200, 900], fill=(70, 70, 75))  # calle
    body = _jitter(rng, rng.choice([(180, 20, 30), (20, 60, 150), (230, 230, 230), (30, 30, 30)]))
    x = rng.randint(150, 300)
    d.rounded_rectangle([x, 420, x + 760, 620], radius=40, fill=body)
    d.polygon([(x + 160, 420), (x + 260, 300), (x + 540, 300), (x + 640, 420)], fill=body)
    d.polygon(
        [(x + 190, 415), (x + 275, 320), (x + 525, 320), (x + 610, 415)], fill=(160, 200, 230)
    )
    for wx in (x + 160, x + 600):
        d.ellipse([wx - 70, 560, wx + 70, 700], fill=(20, 20, 20))
        d.ellipse([wx - 30, 600, wx + 30, 660], fill=(160, 160, 160))
    return _photo_finish(img, rng)


def photo_floor_ceiling(rng: random.Random, variant: VisualVariant) -> Image.Image:
    base = rng.choice([(190, 170, 140), (225, 225, 220), (120, 110, 100)])
    img = _texture(PHOTO_SIZE, base, rng, scale=12)
    d = ImageDraw.Draw(img)
    step = rng.randint(150, 260)
    for x in range(0, PHOTO_SIZE[0], step):  # juntas de losas
        d.line(
            [(x + rng.randint(-10, 10), 0), (x, PHOTO_SIZE[1])],
            fill=_jitter(rng, base, 40),
            width=4,
        )
    for y in range(0, PHOTO_SIZE[1], step):
        d.line(
            [(0, y), (PHOTO_SIZE[0], y + rng.randint(-10, 10))],
            fill=_jitter(rng, base, 40),
            width=4,
        )
    return _photo_finish(img, rng, blur=2.5)  # movida, subida accidental


def image_black(rng: random.Random, variant: VisualVariant) -> Image.Image:
    arr = _np_rng(rng).normal(rng.uniform(2, 12), 3, (PHOTO_SIZE[1], PHOTO_SIZE[0], 3))
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8))


def image_blurred(rng: random.Random, variant: VisualVariant) -> Image.Image:
    src = rng.choice([photo_landscape, photo_object, photo_food])(rng, variant)
    return src.filter(ImageFilter.GaussianBlur(rng.uniform(18, 30)))


# --- Capturas y memes (texto inventado e inofensivo) --------------------------------------
CHAT_LINES = (
    "¿Ya llegaste?",
    "Sí, estoy afuera",
    "Trae pan de agua 🙂",
    "Ok, voy saliendo",
    "¿A qué hora es el juego?",
    "A las 7",
    "No te olvides de la reunión",
    "Mañana te llamo",
    "Jajaja",
    "Perfecto",
    "¿Comemos en casa?",
    "Dale",
)


def screenshot_chat(rng: random.Random, variant: VisualVariant) -> Image.Image:
    w, h = 750, 1334
    img = Image.new("RGB", (w, h), _jitter(rng, (236, 229, 221), 8))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 140], fill=(18, 140, 126))
    d.text((40, 70), rng.choice(["Mamá", "Grupo Familia", "Carlos"]), fill="white", font=_font(40))
    y = 180
    font = _font(30)
    while y < h - 150:
        mine = rng.random() < 0.5
        text = rng.choice(CHAT_LINES).replace("🙂", ":)")
        tw = int(d.textlength(text, font=font)) + 40
        x0 = w - tw - 30 if mine else 30
        d.rounded_rectangle(
            [x0, y, x0 + tw, y + 70], radius=18, fill=(220, 248, 198) if mine else "white"
        )
        d.text((x0 + 20, y + 18), text, fill=(20, 20, 20), font=font)
        y += rng.randint(95, 130)
    return img


def screenshot_app(rng: random.Random, variant: VisualVariant) -> Image.Image:
    w, h = 750, 1334
    palette = rng.choice(variant.photo_palettes)
    img = _gradient((w, h), _jitter(rng, palette[0]), _jitter(rng, palette[1]))
    d = ImageDraw.Draw(img)
    d.text((310, 30), f"{rng.randint(7, 11)}:{rng.randint(10, 59)}", fill="white", font=_font(30))
    for row in range(6):
        for col in range(4):
            x, y = 50 + col * 175, 160 + row * 190
            d.rounded_rectangle(
                [x, y, x + 120, y + 120], radius=28, fill=_jitter(rng, palette[2], 90)
            )
    return img


MEME_TEXT = (
    ("CUANDO ES LUNES", "Y EL CAFÉ NO LLEGA"),
    ("YO ESPERANDO", "EL VIERNES"),
    ("NADIE:", "YO A LAS 3 AM"),
    ("CUANDO SALE", "EL SOL EN LA PLAYA"),
)


def meme(rng: random.Random, variant: VisualVariant) -> Image.Image:
    img = rng.choice([photo_pet, photo_landscape, photo_food])(rng, variant).resize((900, 900))
    d = ImageDraw.Draw(img)
    top, bottom = rng.choice(MEME_TEXT)
    font = _font(60, bold=True)
    for text, y in ((top, 30), (bottom, 790)):
        tw = d.textlength(text, font=font)
        d.text(
            ((900 - tw) / 2, y), text, fill="white", font=font, stroke_width=4, stroke_fill="black"
        )
    return img


PHOTO_BUILDERS = {
    "photo_pet": photo_pet,
    "photo_landscape": photo_landscape,
    "photo_food": photo_food,
    "photo_object": photo_object,
    "photo_car": photo_car,
    "photo_floor_ceiling": photo_floor_ceiling,
    "image_black": image_black,
    "image_blurred": image_blurred,
    "screenshot_chat": screenshot_chat,
    "screenshot_app": screenshot_app,
    "meme": meme,
}


# --- Hojas en blanco escaneadas / fotografiadas ----------------------------------------------
def blank_scan(rng: random.Random, variant: VisualVariant, *, borders: bool) -> Image.Image:
    dpi = variant.scan_dpi
    w, h = int(8.5 * dpi), int(11 * dpi)
    tint = rng.choice(variant.paper_tints)
    arr = np.full((h, w, 3), tint, np.float32)
    arr += _np_rng(rng).normal(0, rng.uniform(*variant.noise_sigma), arr.shape)
    img = Image.fromarray(arr.clip(0, 255).astype(np.uint8))
    d = ImageDraw.Draw(img)
    if borders:
        bw = rng.randint(4, 14)
        dark = (rng.randint(5, 40),) * 3
        side = rng.choice(["lr", "tb", "all"])
        if side in ("lr", "all"):
            d.rectangle([0, 0, bw, h], fill=dark)
            d.rectangle([w - bw, 0, w, h], fill=dark)
        if side in ("tb", "all"):
            d.rectangle([0, 0, w, bw], fill=dark)
            d.rectangle([0, h - bw, w, h], fill=dark)
        if rng.random() < 0.6:  # sombra de pliegue
            fy = h // rng.choice([2, 3])
            for i in range(10):
                g = int(tint[0] - 25 + i * 2.5)
                d.line([(0, fy + i), (w, fy + i)], fill=(g, g, g))
    return img


def blank_artifacts(rng: random.Random, variant: VisualVariant) -> Image.Image:
    img = blank_scan(rng, variant, borders=False)
    d = ImageDraw.Draw(img)
    w, h = img.size
    kind = rng.choice(["staple", "punch", "stain", "page_number"])
    if kind == "staple":
        x, y = rng.randint(20, 60), rng.randint(20, 60)
        d.line([(x, y), (x + 40, y + 8)], fill=(90, 90, 95), width=3)
    elif kind == "punch":
        for py in (h * 0.2, h * 0.5, h * 0.8):
            d.ellipse([25, py - 12, 49, py + 12], fill=(40, 40, 40))
    elif kind == "stain":
        color = (196, 164, 120) if variant.stain_kind == "coffee" else (120, 130, 190)
        x, y, r = rng.randint(200, w - 200), rng.randint(200, h - 200), rng.randint(30, 70)
        d.ellipse([x - r, y - r, x + r, y + r], outline=color, width=rng.randint(4, 8))
    else:
        d.text((w // 2 - 10, h - 50), str(rng.randint(1, 9)), fill=(60, 60, 60), font=_font(16))
    return img.filter(ImageFilter.GaussianBlur(0.6))


def blank_phone_photo(rng: random.Random, variant: VisualVariant) -> Image.Image:
    """Foto con celular de una hoja en blanco sobre una mesa (luz desigual, borde de mesa)."""
    w, h = 1080, 1440
    table = _texture((w, h), _jitter(rng, (130, 90, 55)), rng, scale=30)
    paper = Image.new("L", (w, h), 0)
    pd = ImageDraw.Draw(paper)
    m = rng.randint(40, 110)
    pd.polygon(
        [
            (m + rng.randint(-30, 30), m + rng.randint(-20, 40)),
            (w - m + rng.randint(-30, 30), m + rng.randint(-20, 40)),
            (w - m + rng.randint(-40, 10), h - m + rng.randint(-40, 10)),
            (m + rng.randint(-10, 40), h - m + rng.randint(-40, 10)),
        ],
        fill=255,
    )
    light = _gradient((w, h), (250, 250, 248), (200, 198, 192)).rotate(
        rng.choice([0, 30, -30, 90]), fillcolor=(225, 224, 220)
    )
    img = Image.composite(light, table, paper)
    return _photo_finish(img, rng, blur=1.0)


def phone_photo_of(page: Image.Image, rng: random.Random, variant: VisualVariant) -> Image.Image:
    """Foto con celular de una página CON contenido sobre una mesa (control: debe ser VÁLIDO).

    Simula lo que llega cuando el solicitante fotografía su documento y el portal lo convierte a
    PDF: fondo de mesa, leve perspectiva y rotación, luz desigual, ruido de sensor y JPEG.
    """
    w, h = 1080, 1440
    table = _texture(
        (w, h),
        _jitter(rng, rng.choice([(130, 90, 55), (90, 90, 95), (180, 175, 165)])),
        rng,
        scale=30,
    )
    m = rng.randint(50, 120)
    doc = page.convert("RGB").resize((w - 2 * m, h - 2 * m), Image.Resampling.LANCZOS)
    # perspectiva leve: las esquinas se desplazan unos píxeles (cuadrilátero de origen)
    dw, dh = doc.size
    j = lambda: rng.randint(-int(dw * 0.04), int(dw * 0.04))
    quad = (j(), j(), j(), dh + j(), dw + j(), dh + j(), dw + j(), j())
    # RGBA: el alfa marca el papel; así la tinta negra no se confunde con "transparente"
    doc = doc.convert("RGBA").transform(
        doc.size, Image.Transform.QUAD, quad, Image.Resampling.BILINEAR, fillcolor=(0, 0, 0, 0)
    )
    canvas = table.copy()
    canvas.paste(doc.convert("RGB"), (m, m), doc.getchannel("A"))
    angle = rng.uniform(-6, 6)
    canvas = canvas.rotate(
        angle, resample=Image.Resampling.BILINEAR, fillcolor=table.getpixel((5, 5))
    )
    light = np.asarray(
        _gradient((w, h), (255, 255, 252), (195, 192, 185)).rotate(
            rng.choice([0, 25, -25, 90]), fillcolor=(225, 224, 220)
        ),
        dtype=np.float32,
    )
    arr = np.asarray(canvas, dtype=np.float32) * (light / 255.0)
    out = Image.fromarray(arr.clip(0, 255).astype(np.uint8))
    return _photo_finish(out, rng, blur=0.8)


# --- Casos adversariales (informativos, no son parte del gate) --------------------------------
def pixel_noise(rng: random.Random, variant: VisualVariant) -> Image.Image:
    """Hoja en blanco escaneada con mucho ruido de sal y pimienta sobre `blank_scan`."""
    img = blank_scan(rng, variant, borders=False)
    arr = np.asarray(img, dtype=np.uint8).copy()
    np_rng = _np_rng(rng)
    h, w = arr.shape[:2]
    density = rng.uniform(0.01, 0.03)
    mask = np_rng.random((h, w))
    arr[mask < density / 2] = 0
    arr[(mask >= density / 2) & (mask < density)] = 255
    return Image.fromarray(arr)


def perturbed_page(page: Image.Image, rng: random.Random, variant: VisualVariant) -> Image.Image:
    """Plantilla vacía desplazada, rotada y con signos de puntuación sueltos (como escaneo)."""
    page = page.convert("RGB")
    w, h = page.size
    d = ImageDraw.Draw(page)
    for _ in range(rng.randint(3, 6)):
        d.text(
            (rng.randint(20, w - 20), rng.randint(20, h - 20)),
            rng.choice(".,;:'-"),
            fill=(40, 40, 40),
            font=_font(14),
        )
    shifted = Image.new("RGB", (w, h), (255, 255, 255))
    shifted.paste(page, (rng.randint(-18, 18), rng.randint(-18, 18)))
    shifted = shifted.rotate(
        rng.uniform(-2.0, 2.0), resample=Image.Resampling.BILINEAR, fillcolor=(255, 255, 255)
    )
    arr = np.asarray(shifted, dtype=np.float32)
    arr += _np_rng(rng).normal(0, rng.uniform(*variant.noise_sigma), arr.shape)
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8))


def doc_like_image(rng: random.Random, variant: VisualVariant) -> Image.Image:
    """Foto con aspecto de documento (líneas de renglón y cajas impresas) pero sin palabras."""
    w, h = 850, 1100
    img = _texture(
        (w, h), _jitter(rng, rng.choice([(236, 232, 220), (225, 228, 232)])), rng, scale=60
    )
    d = ImageDraw.Draw(img)
    ink = (rng.randint(50, 90),) * 3
    for y in range(120, h - 80, rng.randint(34, 48)):
        d.line([(70, y), (w - 70, y)], fill=ink, width=2)
    for _ in range(rng.randint(3, 6)):
        x, y = rng.randint(70, w - 330), rng.randint(100, h - 250)
        d.rectangle(
            [x, y, x + rng.randint(120, 260), y + rng.randint(40, 120)], outline=ink, width=3
        )
    return _photo_finish(img, rng, blur=0.9)
