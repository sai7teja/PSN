"""Tests for CLI flags (--check, --dry-run, --no-details, --chunk-limit) and alert dispatching."""

from __future__ import annotations

import pytest

from psn_exporter import main as main_mod
from psn_exporter.config import Settings
from psn_exporter.models import AccountSnapshot


def test_cli_check_mode_exits_zero_without_secrets() -> None:
    rc = main_mod.run(main_mod.parse_args(["--check"]), Settings())
    assert rc == 0


def test_cli_dry_run_skips_external_writes_and_caps_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    snap = AccountSnapshot(
        snapshot_date="2026-12-15",
        timestamp_ms=1797292800000,
        synced_at_iso="2026-12-15T00:30:00+00:00",
        trophy_level=150,
    )
    called = {"prom": False, "bq": False, "chunk_limit": None, "fetch_details": None}

    def fake_fetch(*_a, **kw):
        called["chunk_limit"] = kw["chunk_games_limit"]
        called["fetch_details"] = kw["fetch_details"]
        return snap

    monkeypatch.setattr(main_mod, "fetch_snapshot", fake_fetch)
    monkeypatch.setattr(
        main_mod, "push_prometheus", lambda *a, **kw: called.__setitem__("prom", True)
    )
    monkeypatch.setattr(
        main_mod, "sync_to_bigquery", lambda *a, **kw: called.__setitem__("bq", True)
    )

    rc = main_mod.run(
        main_mod.parse_args(["--dry-run", "--chunk-limit", "10", "--no-details"]),
        Settings(psn_token="dummy_tok"),
    )
    assert rc == 0
    assert called["prom"] is False
    assert called["bq"] is False
    assert called["chunk_limit"] == 2
    assert called["fetch_details"] is False


def test_cli_failure_sends_ntfy_alert_without_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    alerts: list[dict] = []
    snap = AccountSnapshot(
        snapshot_date="2026-12-15",
        timestamp_ms=1797292800000,
        synced_at_iso="2026-12-15T00:30:00+00:00",
        token_expired=True,
        error_message="401 invalid_grant",
    )
    monkeypatch.setattr(main_mod, "fetch_snapshot", lambda *a, **kw: snap)
    monkeypatch.setattr(
        main_mod,
        "push_prometheus",
        lambda *a, **kw: {"grafana_cloud": 4, "victoriametrics": 0},
    )
    monkeypatch.setattr(
        main_mod,
        "send_ntfy",
        lambda _s, **kw: alerts.append(kw) or True,
    )

    rc = main_mod.run(
        main_mod.parse_args([]),
        Settings(
            psn_token="secret_npsso_val",
            grafana_url="https://prom.example.com/push",
            grafana_user="123",
            grafana_api_key="glc_secret",
            ntfy_url="https://notify.example.com",
            ntfy_token="tk_secret",
        ),
    )
    assert rc == 1
    assert len(alerts) == 1
    assert "NPSSO" in alerts[0]["title"]
    assert "secret_npsso_val" not in alerts[0]["message"]
