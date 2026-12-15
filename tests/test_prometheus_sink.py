"""Tests for Prometheus Remote Write metric serialization and publishing."""

from __future__ import annotations

from psn_exporter.models import AccountSnapshot, GamePlaytimeRecord, GameTrophyRecord
from psn_exporter.sinks.prometheus import build_metrics, push_prometheus


def test_build_metrics_preserves_dashboard_series_and_top25_rank() -> None:
    play_games = [
        GamePlaytimeRecord(
            title_name=f"Game {idx}",
            title_id=f"PPSA000{idx:02d}",
            platform="PS5",
            play_time_minutes=float(idx * 10),
            play_count=idx,
            avg_session_minutes=10.0,
            first_played_ms=1700000000000,
            last_played_ms=1700001000000,
            played_last_30d=True,
        )
        for idx in range(1, 30)
    ]
    snap = AccountSnapshot(
        snapshot_date="2026-12-15",
        timestamp_ms=1797292800000,
        synced_at_iso="2026-12-15T00:00:00+00:00",
        trophy_level=200,
        has_trophies=True,
        bronze=10,
        silver=5,
        gold=2,
        platinum=1,
        total_trophies=18,
        trophy_points_total=780,
        trophy_games=[
            GameTrophyRecord(
                title_name="Game 1",
                np_communication_id="NPWR0001_00",
                platform="PS5",
                progress_pct=85.0,
            )
        ],
        playtime_games=play_games,
        total_playtime_hours=72.5,
        platform_playtime_hours={"PS5": 72.5},
        games_played_last_30d=29,
        sync_duration_seconds=9.5,
        api_calls_used=8,
    )

    metrics = build_metrics(snap)
    names = [m["metric"]["__name__"] for m in metrics]
    assert "psn_account_trophy_level" in names
    assert "psn_trophy_points_total" in names
    assert "psn_game_play_time_minutes" in names
    assert "psn_data_last_sync_success" in names
    assert "psn_api_calls_per_sync" in names
    ranks = [m for m in metrics if m["metric"]["__name__"] == "psn_game_playtime_rank"]
    assert len(ranks) == 25
    assert ranks[0]["metric"]["title"] == "Game 29"
    assert ranks[0]["values"] == [1]


def test_build_metrics_emits_token_expired_flag_on_failure() -> None:
    snap = AccountSnapshot(
        snapshot_date="2026-12-15",
        timestamp_ms=1797292800000,
        synced_at_iso="2026-12-15T00:00:00+00:00",
        token_expired=True,
        error_message="401 unauthorized",
    )
    metrics = build_metrics(snap)
    by_name = {m["metric"]["__name__"]: m["values"][0] for m in metrics}
    assert by_name["psn_data_last_sync_success"] == 0
    assert by_name["psn_token_expired"] == 1
    assert by_name["psn_sync_errors_total"] == 1


def test_push_prometheus_uses_dict_auth_and_optional_victoria() -> None:
    calls: list[tuple[str, dict | None, int]] = []

    class FakeWriter:
        def __init__(self, url: str, auth=None) -> None:
            self.url = url
            self.auth = auth

        def send(self, metrics) -> None:
            calls.append((self.url, self.auth, len(metrics)))

    res = push_prometheus(
        [{"metric": {"__name__": "psn_account_trophy_level"}, "values": [1], "timestamps": [1]}],
        grafana_url="https://prom.example.com/push",
        grafana_user="user1",
        grafana_api_key="glc_abc",
        victoria_url=None,
        writer_factory=FakeWriter,
    )
    assert res == {"grafana_cloud": 1, "victoriametrics": 0}
    assert calls == [("https://prom.example.com/push", {"username": "user1", "password": "glc_abc"}, 1)]
