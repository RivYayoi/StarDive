"""Error text can echo the contents of a pasted value without its surrounding characters."""

import pytest

from freefall.providers.base import ProviderError
from freefall.redact import MARK, error_text, redact, redact_provider_text


@pytest.mark.parametrize(
    "left,right",
    [
        (" ", "\r\n"),
        ('"', '"'),
        ("\u200b", "\ufeff"),
        ("\u00a0“", "”\u2060"),
        ("\u2009", "\u2009"),
    ],
)
def test_configured_values_are_hidden_in_original_and_trimmed_form(monkeypatch, left, right):
    plain = "example value with spaces"
    pasted = left + plain + right
    monkeypatch.setenv("RAIXIS_ACCESS_TOKEN", pasted)
    for echo in (pasted, plain):
        text = f"HTTP 403 ({echo}) check settings"
        expected = f"HTTP 403 ({MARK}) check settings"
        assert redact(text) == expected
        assert redact_provider_text(text) == expected
        assert error_text(ProviderError(text)) == expected


def test_unknown_and_short_text_keeps_the_original_diagnostics(monkeypatch):
    text = "HTTP 429 retry later"
    monkeypatch.setenv("FIXTURE_LABEL", '"retry later"')
    monkeypatch.setenv("FIXTURE_TOKEN", '"retry"')
    assert redact(text) == text
