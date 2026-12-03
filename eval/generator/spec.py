# SPDX-License-Identifier: Apache-2.0
"""Dataset spec: splits, visual variants, the plan per subcategory and the manifest schema.

The dataset is generic (no client templates): it measures FastGate on blank pages, empty forms,
non-document images and unreadable files, plus CONTROL documents with content that must pass.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DATASET_VERSION = 1


class Category(StrEnum):
    NO_CONTENT = "NO_CONTENT"  # must be rejected (BLANK / EMPTY_FORM / NOT_DOCUMENT)
    CONTROL = "CONTROL"  # has content: must pass FastGate (0 false rejections)
    UNREADABLE = "UNREADABLE"  # not a readable PDF


@dataclass(frozen=True)
class VisualVariant:
    """Visual parameters of a split. `test` uses values that do NOT appear in `dev`."""

    rotation_deg: tuple[float, float]
    noise_sigma: tuple[float, float]
    jpeg_quality: tuple[int, int]
    paper_tints: tuple[tuple[int, int, int], ...]
    scan_dpi: int
    body_fonts: tuple[str, ...]
    photo_palettes: tuple[tuple[tuple[int, int, int], ...], ...]
    pet_kinds: tuple[str, ...]
    stain_kind: str


VARIANT_A = VisualVariant(
    rotation_deg=(-3.0, 3.0),
    noise_sigma=(3.0, 7.0),
    jpeg_quality=(70, 85),
    paper_tints=((246, 246, 244), (240, 240, 236), (235, 236, 238)),
    scan_dpi=110,
    body_fonts=("Helvetica", "Times-Roman"),
    photo_palettes=(
        ((70, 130, 180), (240, 200, 120), (34, 139, 34)),
        ((255, 160, 122), (60, 60, 90), (250, 240, 200)),
    ),
    pet_kinds=("cat", "cat", "dog"),
    stain_kind="coffee",
)

VARIANT_B = VisualVariant(
    rotation_deg=(-4.5, -3.2),  # outside the dev range (also mirrored with + sign)
    noise_sigma=(7.5, 11.0),
    jpeg_quality=(58, 69),
    paper_tints=((250, 247, 238), (228, 230, 233)),
    scan_dpi=96,
    body_fonts=("Courier", "Helvetica-Oblique"),
    photo_palettes=(
        ((128, 0, 128), (255, 215, 0), (0, 128, 128)),
        ((205, 92, 92), (176, 196, 222), (85, 107, 47)),
    ),
    pet_kinds=("dog", "rabbit", "cat"),
    stain_kind="ink",
)


@dataclass(frozen=True)
class SplitSpec:
    name: Literal["dev", "test", "adversarial"]
    seed: int
    variant: VisualVariant


SPLITS: dict[str, SplitSpec] = {
    "dev": SplitSpec("dev", 42, VARIANT_A),
    "test": SplitSpec("test", 1042, VARIANT_B),
    "adversarial": SplitSpec("adversarial", 2042, VARIANT_B),
}
# `--split all` generates only these: `adversarial` is informational and never part of the gate
DEFAULT_SPLITS = ("dev", "test")

# subcategory -> (expected no-content reason, count per split, FastGate can detect it)
# Images WITH text (memes, screenshots) pass FastGate by design: the agent's screening rejects
# them after the upload. They count in the end-to-end metric, not in the FastGate one.
NO_CONTENT_PLAN: dict[str, tuple[str, int, bool]] = {
    "blank_digital_1p": ("BLANK", 4, True),
    "blank_digital_multi": ("BLANK", 4, True),
    "blank_scan_noise": ("BLANK", 6, True),
    "blank_scan_borders": ("BLANK", 6, True),
    "blank_artifacts": ("BLANK", 6, True),
    "blank_phone_photo": ("BLANK", 6, True),
    "blank_header_only": ("BLANK", 4, True),
    "near_blank_words": ("BLANK", 4, True),
    "empty_form_digital": ("EMPTY_FORM", 6, True),
    "empty_form_scan": ("EMPTY_FORM", 6, True),
    "empty_form_signature_only": ("EMPTY_FORM", 4, True),
    "photo_pet": ("NOT_DOCUMENT", 4, True),
    "photo_landscape": ("NOT_DOCUMENT", 4, True),
    "photo_food": ("NOT_DOCUMENT", 3, True),
    "photo_object": ("NOT_DOCUMENT", 3, True),
    "photo_car": ("NOT_DOCUMENT", 3, True),
    "photo_floor_ceiling": ("NOT_DOCUMENT", 3, True),
    "image_black": ("NOT_DOCUMENT", 2, True),
    "image_blurred": ("NOT_DOCUMENT", 2, True),
    "photo_fullpage_wrapped": ("NOT_DOCUMENT", 4, True),
    "meme": ("NOT_DOCUMENT", 4, False),
    "screenshot_chat": ("NOT_DOCUMENT", 3, False),
    "screenshot_app": ("NOT_DOCUMENT", 3, False),
}

# Adversarial cases (informational): FastGate is expected to be weak on some of them
ADVERSARIAL_PLAN: dict[str, tuple[str, int, bool]] = {
    "near_white_text": ("BLANK", 4, True),
    "pixel_noise": ("BLANK", 4, True),
    "perturbed_template": ("EMPTY_FORM", 4, True),
    "doc_like_image": ("NOT_DOCUMENT", 4, True),
}
CONTROL_PLAN: dict[str, int] = {
    "ctrl_native": 6,
    "ctrl_scanned": 6,
    "ctrl_phone_photo": 6,
    "ctrl_blank_backside": 6,
    "ctrl_filled_form": 6,
    "ctrl_filled_form_scan": 4,
    "ctrl_signature_last_page": 4,
}

UNREADABLE_PLAN: dict[str, int] = {
    "unreadable_truncated": 3,
    "unreadable_encrypted": 3,
    "unreadable_not_pdf": 3,
    "unreadable_zero_bytes": 1,
}


@dataclass
class BuildCtx:
    rng: random.Random
    variant: VisualVariant
    key: str  # stable file identifier (fixes the PDF /ID)


@dataclass
class Built:
    data: bytes
    blank_pages: list[int]
    # Text of each page that FastGate will OCR (non-blank image pages, in order). The runner's
    # `oracle` OCR returns it, so the eval runs offline; `--ocr textract` measures real OCR.
    ocr_texts: list[str]
    scanned: bool = False


class ManifestEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    file: str
    sha256: str
    category: Category
    subcategory: str
    expected_reason: Literal["BLANK", "EMPTY_FORM", "NOT_DOCUMENT"] | None = None
    fastgate_detectable: bool = True
    blank_pages: list[int] = Field(default_factory=list)
    ocr_texts: list[str] = Field(default_factory=list)
