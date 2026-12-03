# SPDX-License-Identifier: Apache-2.0
"""Enmascarado de datos sensibles en lo que se devuelve o se registra (aunque sean sintéticos)."""

from __future__ import annotations

import re

_SSN = re.compile(r"\b(\d{3})[- ]?(\d{2})[- ]?(\d{4})\b")
_ACCOUNT = re.compile(r"\b(?:TEST-)?\d{6,17}\b")
_EIN = re.compile(r"\b(\d{2})-(\d{7})\b")


def mask(text: str) -> str:
    """SSN → ***-**-1234 · números de cuenta/identificación largos → ****1234 · EIN → **-***1234."""
    text = _SSN.sub(lambda m: f"***-**-{m.group(3)}", text)
    text = _EIN.sub(lambda m: f"**-***{m.group(2)[-4:]}", text)
    return _ACCOUNT.sub(lambda m: f"****{m.group(0)[-4:]}", text)
