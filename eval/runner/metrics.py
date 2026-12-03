# SPDX-License-Identifier: Apache-2.0
"""FastGate metrics: no-content detection (with a 95% Wilson interval) and false rejections."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from eval.generator.spec import Category, ManifestEntry


@dataclass(frozen=True)
class Prediction:
    id: str
    verdict: str  # NO_CONTENT | UNREADABLE | PASS | PENDING_OCR
    reason: str | None = None
    blank_pages: tuple[int, ...] = ()


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = successes / n
    denom = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class Report:
    detected: int = 0
    no_content: int = 0
    reason_ok: int = 0
    false_rejects: list[str] = field(default_factory=list)
    controls: int = 0
    blank_pages_ok: int = 0
    unreadable_ok: int = 0
    unreadable: int = 0
    misses: list[str] = field(default_factory=list)
    by_subcategory: dict[str, list[int]] = field(
        default_factory=lambda: defaultdict(lambda: [0, 0])
    )

    @property
    def detection(self) -> float:
        return self.detected / self.no_content if self.no_content else 0.0

    @property
    def detection_ci(self) -> tuple[float, float]:
        return wilson(self.detected, self.no_content)

    def passes(self, threshold: float) -> bool:
        """Gate: detection ≥ threshold, 0 false rejections and every unreadable file caught."""
        return (
            self.detection >= threshold
            and not self.false_rejects
            and self.unreadable_ok == self.unreadable
        )

    def to_dict(self, threshold: float) -> dict:
        lo, hi = self.detection_ci
        return {
            "detection": round(self.detection, 4),
            "detectionCi95": [round(lo, 4), round(hi, 4)],
            "detected": self.detected,
            "noContent": self.no_content,
            "reasonAccuracy": round(self.reason_ok / self.detected, 4) if self.detected else None,
            "controls": self.controls,
            "falseRejects": self.false_rejects,
            "blankPagesExact": self.blank_pages_ok,
            "unreadable": f"{self.unreadable_ok}/{self.unreadable}",
            "misses": self.misses,
            "bySubcategory": {
                k: {"ok": v[0], "total": v[1]} for k, v in self.by_subcategory.items()
            },
            "threshold": threshold,
            "pass": self.passes(threshold),
        }


def evaluate(entries: list[ManifestEntry], preds: dict[str, Prediction]) -> Report:
    """FastGate stage: images with text (memes, screenshots) are excluded by design."""
    r = Report()
    for e in entries:
        p = preds[e.id]
        stats = r.by_subcategory[e.subcategory]
        if e.category is Category.NO_CONTENT:
            if not e.fastgate_detectable:
                continue
            r.no_content += 1
            ok = p.verdict == "NO_CONTENT"
            r.detected += ok
            r.reason_ok += ok and p.reason == e.expected_reason
            if not ok:
                r.misses.append(e.id)
        elif e.category is Category.CONTROL:
            r.controls += 1
            ok = p.verdict == "PASS"
            if not ok:
                r.false_rejects.append(e.id)
            r.blank_pages_ok += ok and list(p.blank_pages) == e.blank_pages
        else:
            r.unreadable += 1
            ok = p.verdict == "UNREADABLE"
            r.unreadable_ok += ok
        stats[0] += ok
        stats[1] += 1
    return r
