"""Tests for configuration validation and secret redaction."""

from __future__ import annotations

import pytest

from psn_exporter.config import Settings, redact_secrets


def test_validate_requires_psn_token_and_sink(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "PSN_TOKEN",
        "GRAFANA_URL",
        "GRAFANA_USER",
        "GRAFANA_API_KEY",
        "VICTORIA_URL",
        "BQ_ENABLED",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = Settings.from_env()
    with pytest.raises(ValueError, match="PSN_TOKEN"):
        settings.validate()


def test_validate_rejects_partial_bigquery_config() -> None:
    settings = Settings(
        psn_token="dummy_npsso_token_value",
        bigquery_enabled=True,
        bigquery_project="",
        bigquery_dataset="oracle_vm_logs",
    )
    with pytest.raises(ValueError, match="BQ_PROJECT"):
        settings.validate()


def test_validate_accepts_prometheus_only() -> None:
    settings = Settings(
        psn_token="dummy_npsso_token_value",
        grafana_url="https://prometheus.example.com/api/prom/push",
        grafana_user="12345",
        grafana_api_key="glc_exampletoken123456",
    )
    settings.validate()


def test_redact_secrets_masks_tokens_and_configured_values() -> None:
    settings = Settings(
        psn_token="secret_npsso_999999",
        grafana_api_key="my_secret_graf_key",
        ntfy_token="tk_supersecrettoken123456",
    )
    raw = (
        "auth failed for secret_npsso_999999 and glc_AbCdEfGhIjKlMnOpQrSt "
        "plus tk_supersecrettoken123456"
    )
    redacted = redact_secrets(raw, settings)
    assert "secret_npsso_999999" not in redacted
    assert "glc_AbCdEfGhIjKlMnOpQrSt" not in redacted
    assert "tk_supersecrettoken123456" not in redacted
    assert redacted.count("[REDACTED]") >= 3
