# SPDX-License-Identifier: Apache-2.0
"""Tokenización y comparación contra las plantillas vacías (capa L1).

Las huellas (`TemplateFingerprint`) no vienen en el código: se generan a partir de las muestras
TEMPLATE que se suben en el portal (`docval.fastgate.fingerprints`).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_DATE = r"\d{1,2}/\d{1,2}/\d{2,4}"
# Fragmento ordinal que deja el OCR en escaneos agresivos («2da», «3re»): dígitos + 1–2 letras.
_ORDINAL_FRAGMENT_RE = re.compile(r"\d{1,2}[^\W\d_]{1,2}")
_TOKEN_RE = re.compile(rf"{_DATE}|[^\W_]{{2,}}|\d+", re.UNICODE)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def tokenize(text: str) -> list[str]:
    """Tokens normalizados (sin acentos, minúsculas). Una fecha cuenta como un solo token."""
    return _TOKEN_RE.findall(normalize(text))


def word_count(text: str) -> int:
    """Palabras "reales": tokens con al menos 2 caracteres alfanuméricos."""
    return sum(1 for t in tokenize(text) if len(t) >= 2)


def within_one_edit(a: str, b: str) -> bool:
    """¿Distancia de Levenshtein ≤ 1? (errores típicos de OCR: «tlempo» por «tiempo»)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = j = edits = 0
    while i < la and j < lb:
        if a[i] != b[j]:
            edits += 1
            if edits > 1:
                return False
            if la == lb:
                i += 1
            j += 1
        else:
            i += 1
            j += 1
    return edits + (lb - j) + (la - i) <= 1


@dataclass(frozen=True)
class TemplateFingerprint:
    template_id: str
    source: str  # muestra de la que sale (clave en S3 o nombre de archivo)
    vocabulary: frozenset[str]

    def to_dict(self) -> dict:
        return {
            "templateId": self.template_id,
            "source": self.source,
            "vocabulary": sorted(self.vocabulary),
        }

    @classmethod
    def from_dict(cls, d: dict) -> TemplateFingerprint:
        return cls(d["templateId"], d["source"], frozenset(d["vocabulary"]))


def fingerprint_from_text(template_id: str, source: str, raw: str) -> TemplateFingerprint:
    return TemplateFingerprint(template_id, source, frozenset(tokenize(raw)))


@dataclass(frozen=True)
class TemplateMatch:
    template_id: str
    precision: float  # fracción de tokens del documento que están en la plantilla
    new_tokens: tuple[str, ...]  # tokens únicos que NO están en la plantilla (datos llenados)
    doc_tokens: int


def is_meaningful_new(token: str, vocabulary: frozenset[str]) -> bool:
    """¿Este token fuera de la plantilla parece un dato llenado (y no ruido del OCR)?

    - Un dígito suelto («0») y los fragmentos ordinales («2da», «3re») no cuentan: son ruido de
      OCR en escaneos agresivos.
    - Los demás números y fechas siempre cuentan (exactos; un monto o un ID no es ruido).
    - Palabras de ≤3 letras: no cuentan (fragmentos de OCR: «coa», «shs»).
    - Palabras de ≥5 letras a una letra de distancia de la plantilla: no cuentan (typo de OCR).
    """
    if token in vocabulary:
        return False
    if len(token) == 1 or _ORDINAL_FRAGMENT_RE.fullmatch(token):
        return False
    if any(ch.isdigit() for ch in token):
        return True
    if len(token) <= 3:
        return False
    ocr_typo = len(token) >= 5 and any(
        abs(len(v) - len(token)) <= 1 and within_one_edit(token, v) for v in vocabulary
    )
    return not ocr_typo


def best_template_match(
    tokens: list[str], fingerprints: tuple[TemplateFingerprint, ...]
) -> TemplateMatch | None:
    """La plantilla que mejor explica el texto del documento (o None si no hay texto)."""
    if not tokens:
        return None
    best: TemplateMatch | None = None
    unique = set(tokens)
    for fp in fingerprints:
        inside = sum(1 for t in tokens if t in fp.vocabulary)
        new = tuple(sorted(t for t in unique if is_meaningful_new(t, fp.vocabulary)))
        match = TemplateMatch(fp.template_id, inside / len(tokens), new, len(tokens))
        if best is None or (match.precision, -len(match.new_tokens)) > (
            best.precision,
            -len(best.new_tokens),
        ):
            best = match
    return best
