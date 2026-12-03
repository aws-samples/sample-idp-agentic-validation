# SPDX-License-Identifier: Apache-2.0
"""Métricas de imagen para páginas sin texto nativo (capa L2). Solo numpy + Pillow.

- Región de papel: la hoja dentro de una foto (mesa de fondo) o la página completa en un escaneo.
- Tinta real: píxeles claramente más oscuros que el fondo LOCAL (ignora sombras, pliegues,
  papel gris y ruido), agrupados en celdas para descartar ruido aislado.
- Componentes: manchas de tinta conectadas (una grapa o un número de página = 1; un texto =
  cientos).
- Papel vs foto: luminancia alta y poco color → papel; si no, foto/imagen.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

from docval.fastgate.settings import FastGateSettings


@dataclass(frozen=True)
class InkStats:
    ink_ratio: float  # celdas con tinta / celdas de la región
    components: int  # manchas de tinta conectadas (8-vecinos, en la grilla de celdas)
    paper_like: bool
    luminance_p90: float
    colorfulness: float
    region_fraction: float  # área de la región de papel / área de la imagen

    def is_blank(self, s: FastGateSettings) -> bool:
        if not self.paper_like:
            return False
        if self.ink_ratio < s.blank_hard_ink_ratio:
            return True
        return self.ink_ratio < s.blank_ink_ratio and self.components <= s.blank_max_components


def colorfulness(rgb: np.ndarray) -> float:
    """Métrica de Hasler–Süsstrunk sobre una versión reducida (el ruido no infla el color)."""
    r, g, b = (rgb[..., i].astype(np.float32) for i in range(3))
    rg = r - g
    yb = 0.5 * (r + g) - b
    return float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))


def _components(mask: np.ndarray, min_size: int = 1) -> list[int]:
    """Tamaños de componentes conectados (8-vecinos) en una grilla booleana pequeña."""
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    sizes: list[int] = []
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys.tolist(), xs.tolist(), strict=True):
        if seen[y0, x0]:
            continue
        seen[y0, x0] = True
        queue = deque([(y0, x0)])
        size = 0
        while queue:
            y, x = queue.popleft()
            size += 1
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        queue.append((ny, nx))
        if size >= min_size:
            sizes.append(size)
    return sizes


def trim_conversion_margins(rgb: Image.Image, white: int = 250) -> Image.Image:
    """Quita los márgenes blancos puros que agrega un conversor imagen→PDF (foto centrada)."""
    gray = np.asarray(rgb.convert("L"))
    bright = gray >= white
    rows = np.nonzero(bright.mean(axis=1) < 0.995)[0]
    cols = np.nonzero(bright.mean(axis=0) < 0.995)[0]
    if rows.size == 0 or cols.size == 0:
        return rgb
    y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    if (y1 - y0) * (x1 - x0) > 0.97 * gray.size:  # no hay margen que quitar
        return rgb
    return rgb.crop((int(x0), int(y0), int(x1), int(y1)))


def _flood(mask: np.ndarray, seeds: list[tuple[int, int]]) -> np.ndarray:
    """Relleno 4-conexo desde `seeds` dentro de `mask`."""
    h, w = mask.shape
    out = np.zeros_like(mask, dtype=bool)
    queue = deque(p for p in seeds if mask[p])
    for p in queue:
        out[p] = True
    while queue:
        y, x = queue.popleft()
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not out[ny, nx]:
                out[ny, nx] = True
                queue.append((ny, nx))
    return out


def _largest_component(mask: np.ndarray) -> np.ndarray:
    """Componente 4-conexo más grande, en una sola pasada de etiquetado."""
    h, w = mask.shape
    labels = np.zeros(mask.shape, dtype=np.int32)
    flat_mask, flat_labels = mask.ravel(), labels.ravel()
    best_label, best_size, current = 0, 0, 0
    for start in np.flatnonzero(flat_mask).tolist():
        if flat_labels[start]:
            continue
        current += 1
        flat_labels[start] = current
        stack, size = [start], 0
        while stack:
            i = stack.pop()
            size += 1
            y, x = divmod(i, w)
            for j, ok in ((i - w, y > 0), (i + w, y < h - 1), (i - 1, x > 0), (i + 1, x < w - 1)):
                if ok and flat_mask[j] and not flat_labels[j]:
                    flat_labels[j] = current
                    stack.append(j)
        if size > best_size:
            best_label, best_size = current, size
    return labels == best_label


def _erode(mask: np.ndarray, steps: int) -> np.ndarray:
    """Erosión 4-conexa de `steps` celdas (numpy, sin filtros de imagen costosos)."""
    out = mask.copy()
    for _ in range(steps):
        shrunk = out.copy()
        shrunk[1:, :] &= out[:-1, :]
        shrunk[:-1, :] &= out[1:, :]
        shrunk[:, 1:] &= out[:, :-1]
        shrunk[:, :-1] &= out[:, 1:]
        shrunk[0, :] = shrunk[-1, :] = False
        shrunk[:, 0] = shrunk[:, -1] = False
        out = shrunk
    return out


def paper_mask(rgb: Image.Image, scale: int = 8) -> tuple[np.ndarray, float]:
    """Máscara (en la grilla reducida `scale`) de la hoja de papel, con los huecos del texto
    rellenos. Si no hay una hoja dominante (foto, captura), la máscara es toda la imagen."""
    small = rgb.resize(
        (max(1, rgb.width // scale), max(1, rgb.height // scale)), Image.Resampling.BOX
    )
    arr = np.asarray(small, dtype=np.int16)
    lum = arr.mean(axis=2)
    sat = arr.max(axis=2) - arr.min(axis=2)
    p95 = float(np.percentile(lum, 95))
    bright = (lum >= max(120.0, 0.82 * p95)) & (sat <= 40)
    full = np.ones(bright.shape, dtype=bool)
    if not bright.any():
        return full, 1.0
    best = _largest_component(bright)
    # huecos (texto, firmas) = lo que no se alcanza desde el borde sin cruzar la hoja
    h, w = best.shape
    border = [(0, x) for x in range(w)] + [(h - 1, x) for x in range(w)]
    border += [(y, 0) for y in range(h)] + [(y, w - 1) for y in range(h)]
    outside = _flood(~best, border)
    sheet = ~outside
    fraction = float(sheet.mean())
    if fraction < 0.25:
        return full, 1.0
    return sheet, fraction


def ink_stats(rgb: Image.Image, s: FastGateSettings, scale: int = 8) -> InkStats:
    rgb = trim_conversion_margins(rgb)
    sheet_small, fraction = paper_mask(rgb, scale)
    # erosión en la grilla reducida: fuera bordes de la hoja y márgenes de escáner
    steps = max(1, round(min(sheet_small.shape) * s.margin_crop))
    eroded = _erode(sheet_small, steps)
    if not eroded.any():
        eroded = np.ones_like(sheet_small)
    sheet = (
        np.asarray(
            Image.fromarray((eroded * 255).astype(np.uint8)).resize(
                rgb.size, Image.Resampling.NEAREST
            )
        )
        > 0
    )

    ys, xs = np.nonzero(sheet)
    box = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
    region = rgb.crop(box)
    inside = sheet[box[1] : box[3], box[0] : box[2]]

    small = np.asarray(
        region.resize((64, max(1, int(64 * region.height / region.width)))), np.uint8
    )
    color = colorfulness(small)
    gray_img = region.convert("L")
    gray = np.asarray(gray_img, dtype=np.int16)
    p90 = float(np.percentile(gray[inside], 90))
    paper = p90 >= s.paper_min_luminance and color <= s.paper_max_colorfulness

    # fondo local: desenfoque amplio (las letras desaparecen, quedan sombras y gradientes)
    radius = max(4, int(min(region.size) / 40))
    background = np.asarray(gray_img.filter(ImageFilter.GaussianBlur(radius)), dtype=np.int16)
    background = np.maximum(background, np.percentile(gray[inside], 60))
    ink = ((background - gray) > s.ink_delta) & inside

    c = s.cell_px
    hh, ww = (ink.shape[0] // c) * c, (ink.shape[1] // c) * c
    if hh == 0 or ww == 0:
        return InkStats(0.0, 0, paper, p90, color, fraction)
    cells = ink[:hh, :ww].reshape(hh // c, c, ww // c, c).sum(axis=(1, 3)) >= s.cell_min_ink_px
    valid = inside[:hh, :ww].reshape(hh // c, c, ww // c, c).mean(axis=(1, 3)) >= 0.5
    ratio = float(cells[valid].mean()) if valid.any() else 0.0
    comps = len(_components(cells)) if ratio < 0.05 else 10**6  # mucha tinta: no hace falta contar
    return InkStats(ratio, comps, paper, p90, color, fraction)
