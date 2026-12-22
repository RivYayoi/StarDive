"""Use repeated placeholder characters only. No configured keys or system proxies."""

import pytest

from freefall import redact as red


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(red, "configured_secrets", lambda: [])
    monkeypatch.setattr(red, "proxy_passwords", lambda: [])


def test_service_shapes_in_errors():
    samples = [
        *("gh" + kind + "_" + "Q" * 36 for kind in "pousr"),
        "github_pat_" + "Q" * 22 + "_" + "Q" * 59,
        *("glpat-" + "Q" * size for size in (20, 27)),
        *(prefix + "Q" * 16 for prefix in ("AKIA", "ASIA", "ABIA", "ACCA")),
        "hf_" + "Q" * 34,
        "npm_" + "Q" * 36,
        *(prefix + "Q" * 24 for prefix in ("sk_live_", "sk_test_", "rk_live_", "rk_test_")),
        "SG." + "Q" * 22 + "." + "Q" * 43,
        "SK" + "f" * 32,
    ]
    for sample in samples:
        text = f"HTTP 403 ({sample}) retry later"
        expected = f"HTTP 403 ({red.MARK}) retry later"
        assert red.redact(text) == expected
        assert red.redact_provider_text(text) == expected
        assert red.error_text(ValueError(text)) == "ValueError: " + expected


def test_service_names_and_diagnostics_are_readable():
    text = "HTTP 429 npm_config_registry hf_model glpat-docs SK-32 request id req_fixture 模型未就绪"
    assert red.redact(text) == text
    assert red.redact_provider_text(text) == text
