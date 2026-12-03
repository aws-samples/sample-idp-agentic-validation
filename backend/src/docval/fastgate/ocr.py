# SPDX-License-Identifier: Apache-2.0
"""OCR para páginas sin texto nativo (capa L3). Textract DetectDocumentText (no es IA generativa).

El texto se devuelve por página y se reutiliza después en la validación con el agente, así que
el OCR se paga una sola vez por página.
"""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from PIL import Image


@dataclass(frozen=True)
class OcrResult:
    text: str
    words: int
    mean_confidence: float | None


class OcrProvider(Protocol):
    def detect_text(self, image: Image.Image) -> OcrResult: ...


def encode_jpeg(image: Image.Image, quality: int = 85) -> bytes:
    buf = io.BytesIO()
    image.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


class TextractOcr:
    """OCR con Amazon Textract. `cache_dir` (opcional) evita pagar dos veces la misma página."""

    MAX_BYTES = 10 * 1024 * 1024  # límite de bytes del API síncrono

    def __init__(self, client: Any, *, min_confidence: float = 60.0, cache_dir: Path | None = None):
        self._client = client
        self._min_conf = min_confidence
        self._cache = cache_dir
        self.calls = 0
        self.cache_hits = 0

    def detect_text(self, image: Image.Image) -> OcrResult:
        quality = 85
        data = encode_jpeg(image, quality)
        while len(data) > self.MAX_BYTES and quality > 40:
            quality -= 15
            data = encode_jpeg(image, quality)
        key = hashlib.sha256(data).hexdigest()
        blocks = self._read_cache(key)
        if blocks is None:
            self.calls += 1
            resp = self._client.detect_document_text(Document={"Bytes": data})
            blocks = [
                {"Text": b["Text"], "Confidence": b["Confidence"]}
                for b in resp.get("Blocks", [])
                if b.get("BlockType") == "WORD"
            ]
            self._write_cache(key, blocks)
        else:
            self.cache_hits += 1
        kept = [b for b in blocks if b["Confidence"] >= self._min_conf]
        conf = sum(b["Confidence"] for b in kept) / len(kept) if kept else None
        text = " ".join(b["Text"] for b in kept)
        return OcrResult(text=text, words=len(kept), mean_confidence=conf)

    def _read_cache(self, key: str) -> list[dict] | None:
        if self._cache is None:
            return None
        path = self._cache / f"{key}.json"
        return json.loads(path.read_text("utf-8")) if path.exists() else None

    def _write_cache(self, key: str, blocks: list[dict]) -> None:
        if self._cache is None:
            return
        self._cache.mkdir(parents=True, exist_ok=True)
        (self._cache / f"{key}.json").write_text(json.dumps(blocks), "utf-8")


class NoOcr:
    """Sin OCR: las páginas que lo necesiten quedan marcadas como pendientes (solo para pruebas)."""

    def detect_text(self, image: Image.Image) -> OcrResult:  # pragma: no cover - nunca se llama
        raise RuntimeError("OCR no disponible")
