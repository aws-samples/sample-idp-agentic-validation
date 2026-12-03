# SPDX-License-Identifier: Apache-2.0
"""Umbrales de FastGate. Se calibran SOLO con el split `dev` del dataset sintético."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class FastGateSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Precheck
    max_file_mb: int = Field(default=20, ge=1, le=100)
    max_pages: int = Field(default=50, ge=1, le=500)  # se analizan como máximo estas páginas

    # Hard limits (T006): more pages than this is UNREADABLE; a page renders at most this many px
    max_pages_hard: int = Field(default=500, ge=1, le=5000)
    max_render_pixels: int = Field(default=40_000_000, ge=1_000_000)
    # L2: tinta real en páginas sin texto nativo
    render_dpi: int = Field(default=72, ge=36, le=200)
    margin_crop: float = Field(default=0.05, ge=0.0, lt=0.25)  # bordes de escáner, perforaciones
    ink_delta: int = Field(default=40, ge=10, le=200)  # oscuridad mínima frente al fondo local
    cell_px: int = Field(default=4, ge=2, le=16)  # celdas para filtrar ruido y contar manchas
    cell_min_ink_px: int = Field(default=3, ge=1)  # px de tinta para que una celda cuente
    blank_ink_ratio: float = Field(default=0.01, ge=0.0, lt=1.0)  # celdas con tinta / total
    blank_max_components: int = Field(default=6, ge=0)  # grapa, mancha, número de página
    blank_hard_ink_ratio: float = Field(default=0.0015, ge=0.0, lt=1.0)  # en blanco sin importar
    paper_min_luminance: int = Field(default=150, ge=0, le=255)  # p90 de la región
    paper_max_colorfulness: float = Field(default=18.0, ge=0.0)  # foto vs papel

    # L1 / L3: texto (nativo u OCR)
    min_words: int = Field(default=5, ge=1)  # menos palabras en TODO el doc = sin contenido
    template_min_tokens: int = Field(default=30, ge=1)
    template_min_precision: float = Field(
        default=0.85, gt=0.0, le=1.0
    )  # tokens del doc en plantilla
    # tokens únicos nuevos (datos llenados). Calibrado en dev: vacíos ≤2, llenos con pocos datos ≥8
    template_max_new_tokens: int = Field(default=4, ge=0)
    ocr_dpi: int = Field(default=150, ge=72, le=300)
    ocr_min_confidence: float = Field(default=60.0, ge=0.0, le=100.0)

    @model_validator(mode="after")
    def _check_limits(self) -> Self:
        if self.max_pages_hard < self.max_pages:
            raise ValueError("max_pages_hard must be >= max_pages")
        return self
