# SPDX-License-Identifier: Apache-2.0
import pytest

from docval import messages
from docval.models import NoContentReason, Outcome, ValidationStatus


def test_languages_have_the_same_keys():
    es, en = messages._bundle("es"), messages._bundle("en")
    assert set(es) == set(en)


@pytest.mark.parametrize("lang", messages.LANGUAGES)
def test_every_state_reason_and_outcome_has_a_text(lang):
    for status in ValidationStatus:
        assert messages.status_message(status, lang=lang)
    for reason in NoContentReason:
        text = messages.status_message(ValidationStatus.INVALID_NO_CONTENT, reason, lang)
        assert text != messages.t("status.INVALID_NO_CONTENT", lang)
    for outcome in Outcome:
        assert messages.outcome_label(outcome, lang)


def test_params_and_languages():
    assert messages.t("reason.wrongType", "es", expected="A", found="B") == (
        "Se esperaba «A», pero el documento parece ser «B»."
    )
    assert messages.t("reason.lowTypeConfidence", "en", confidence=0.42).endswith("(42%).")


def test_language_from_environment(monkeypatch):
    monkeypatch.setenv("DOCVAL_LANGUAGE", "en")
    assert messages.outcome_label(Outcome.APPROVED) == "Approved"
    monkeypatch.setenv("DOCVAL_LANGUAGE", "fr")  # unsupported → default
    assert messages.outcome_label(Outcome.APPROVED) == "Aprobado"


def test_unknown_key_fails():
    with pytest.raises(KeyError):
        messages.t("does.not.exist")
