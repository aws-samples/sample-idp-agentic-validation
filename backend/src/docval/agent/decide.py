# SPDX-License-Identifier: Apache-2.0
"""Deterministic decision on what the agent observed. The AI observes; the code decides.

1. not a document                 → INVALID_NO_CONTENT / NOT_DOCUMENT
2. type not accepted by the slot  → INVALID_WRONG_TYPE (confident) or NEEDS_REVIEW
3. low type confidence            → NEEDS_REVIEW
4. suspected instructions         → NEEDS_REVIEW (only when it would be VALID)
5. otherwise                      → VALID
There is no name comparison: the extraction is reported, the consumer compares.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from docval.agent.schema import AgentAssessment
from docval.catalog import Catalog
from docval.messages import t
from docval.models import NoContentReason, ValidationStatus


@dataclass(frozen=True)
class DecisionSettings:
    min_type_confidence: float = 0.6


@dataclass
class Decision:
    status: ValidationStatus
    no_content_reason: NoContentReason | None
    reasons: list[str]
    flags: list[str] = field(default_factory=list)


def decide(
    a: AgentAssessment,
    expected_type: str,
    catalog: Catalog,
    settings: DecisionSettings | None = None,
    lang: str | None = None,
) -> Decision:
    s = settings or DecisionSettings()
    label = catalog.get(expected_type).labels.get(lang or "es")

    if not a.is_document:  # validate.py adds the main message (messages.status_message)
        no_content = ValidationStatus.INVALID_NO_CONTENT
        return Decision(no_content, NoContentReason.NOT_DOCUMENT, a.notes[:2])

    if a.detected_type not in catalog.slot_accepts(expected_type):
        found = (
            catalog.get(a.detected_type).labels.get(lang or "es")
            if a.detected_type in catalog.ids
            else (a.other_type_description or t("reason.otherType", lang))
        )
        reasons = [t("reason.wrongType", lang, expected=label, found=found), *a.type_evidence]
        if a.type_confidence >= s.min_type_confidence:
            return Decision(ValidationStatus.INVALID_WRONG_TYPE, None, reasons)
        return Decision(ValidationStatus.NEEDS_REVIEW, None, reasons, ["low_type_confidence"])

    reasons = [t("reason.matchesType", lang, expected=label), *a.type_evidence[:2]]
    if a.type_confidence < s.min_type_confidence:
        reasons.append(t("reason.lowTypeConfidence", lang, confidence=a.type_confidence))
        return Decision(ValidationStatus.NEEDS_REVIEW, None, reasons, ["low_type_confidence"])
    if a.suspected_instructions:
        reasons.append(t("reason.suspectedInstructions", lang))
        return Decision(ValidationStatus.NEEDS_REVIEW, None, reasons, ["suspected_instructions"])
    return Decision(ValidationStatus.VALID, None, reasons)
