# SPDX-License-Identifier: Apache-2.0
"""User-facing texts (i18n). One JSON file per language with the same keys.

The deployment language comes from `DOCVAL_LANGUAGE` (es by default); callers may pass `lang`.
"""

from __future__ import annotations

import json
import os
from functools import cache
from importlib import resources

from docval.models import NoContentReason, Outcome, ValidationStatus

LANGUAGES = ("es", "en")
DEFAULT_LANGUAGE = "es"


@cache
def _bundle(lang: str) -> dict[str, str]:
    raw = resources.files(__package__).joinpath(f"{lang}.json").read_text("utf-8")
    return json.loads(raw)


def language(lang: str | None = None) -> str:
    chosen = lang or os.environ.get("DOCVAL_LANGUAGE") or DEFAULT_LANGUAGE
    return chosen if chosen in LANGUAGES else DEFAULT_LANGUAGE


def t(key: str, lang: str | None = None, **params: object) -> str:
    """Text for `key` in `lang`. Raises KeyError for unknown keys (caught by the tests)."""
    return _bundle(language(lang))[key].format(**params)


def status_message(
    status: ValidationStatus, reason: NoContentReason | None = None, lang: str | None = None
) -> str:
    """Main message of a state (and of its no-content reason, if any)."""
    if status is ValidationStatus.INVALID_NO_CONTENT and reason is not None:
        return t(f"noContent.{reason.value}", lang)
    return t(f"status.{status.value}", lang)


def outcome_label(outcome: Outcome, lang: str | None = None) -> str:
    return t(f"outcome.{outcome.value}", lang)
