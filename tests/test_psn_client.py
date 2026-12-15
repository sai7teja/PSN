"""Tests for rate-limited PSNAWP collector with mocked Sony API objects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from psn_exporter.psn_client import datetime_to_ms, fetch_snapshot, sanitize_label


class _FakePSNAWPAuthenticationError(Exception):
    pass


def _make_fake_psn_factory(
    *,
    auth_error: Exception | None = None,
    friends_error: Exception | None = None,
    use_legacy_presence: bool = False,
):
    now = datetime(2026, 12, 15, 0, 30, 0, tzinfo=UTC)

    class FakeClient:
        def trophy_summary(self):
            return SimpleNamespace(
                trophy_level=240,
                progress=45,
                tier=3,
                earned_trophies=SimpleNamespace(bronze=100, silver=20, gold=10, platinum=2),
            )

        def get_profile_legacy(self):
            return {"profile": {"plus": 1}}

        def get_account_devices(self):
            return [{"deviceType": "PS5", "activationDate": "2024-01-10T12:00:00Z"}]

        def friend_requests(self):
            return [SimpleNamespace(account_id="1")]

        def friends_list(self):
            if friends_error:
                raise friends_error
            return [SimpleNamespace(account_id="111"), SimpleNamespace(account_id="222")]

        def get_presences(self, account_ids):
            if use_legacy_presence:
                raise AttributeError("not here")
            return [
                SimpleNamespace(
                    basic_presence=SimpleNamespace(
                        primary_platform_info=SimpleNamespace(online_status="online")
                    )
                ),
                SimpleNamespace(
                    basic_presence=SimpleNamespace(
                        primary_platform_info=SimpleNamespace(online_status="offline")
                    )
                ),
            ]

        def trophy_titles(self):
            return [
                SimpleNamespace(
                    title_name='God of War "Ragnarok"',
                    np_communication_id="NPWR12345_00",
                    title_platform={"PS5"},
                    progress=100,
                    earned_trophies=SimpleNamespace(bronze=20, silver=10, gold=5, platinum=1),
                    defined_trophies=SimpleNamespace(bronze=20, silver=10, gold=5, platinum=1),
                    last_updated_datetime=now - timedelta(days=2),
                ),
                SimpleNamespace(
                    title_name="Unplayed Indie",
                    np_communication_id="NPWR99999_00",
                    title_platform={"PS4"},
                    progress=0,
                    earned_trophies=SimpleNamespace(bronze=0, silver=0, gold=0, platinum=0),
                    defined_trophies=SimpleNamespace(bronze=10, silver=5, gold=2, platinum=1),
                    last_updated_date_time=now - timedelta(days=100),
                ),
            ]

        def title_stats(self):
            return [
                SimpleNamespace(
                    name='God of War "Ragnarok"',
                    title_id="PPSA08329_00",
                    category="ps5_native_game",
                    play_duration=timedelta(hours=40, minutes=30),
                    play_count=20,
                    first_played_date_time=now - timedelta(days=20),
                    last_played_date_time=now - timedelta(days=1),
                )
            ]

    if use_legacy_presence:
        FakeClient.presence = FakeClient.get_presences  # type: ignore[attr-defined]
        delattr(FakeClient, "get_presences")

    class FakePSN:
        def __init__(self, _token: str) -> None:
            if auth_error:
                raise auth_error

        def me(self):
            return FakeClient()

    return FakePSN


def test_fetch_snapshot_collects_all_sections_within_call_budget() -> None:
    snap = fetch_snapshot(
        "dummy_token",
        client_factory=_make_fake_psn_factory(),
        sleep_seconds=0,
        now_provider=lambda: datetime(2026, 12, 15, 0, 30, 0, tzinfo=UTC),
    )

    assert snap.success is True
    assert snap.snapshot_date == "2026-12-15"
    assert snap.trophy_level == 240
    # 100*15 + 20*30 + 10*90 + 2*300 = 1500 + 600 + 900 + 600 = 3600
    assert snap.trophy_points_total == 3600
    assert snap.total_trophies == 132
    assert snap.is_plus is True
    assert snap.friends_count == 2
    assert snap.friends_online_count == 1
    assert snap.games_completed == 1
    assert snap.games_unplayed == 1
    assert snap.total_playtime_hours == 40.5
    assert snap.games_played_last_30d == 1
    assert snap.api_calls_used == 9


def test_fetch_snapshot_tolerates_partial_friends_error() -> None:
    snap = fetch_snapshot(
        "dummy_token",
        client_factory=_make_fake_psn_factory(friends_error=RuntimeError("rate limit")),
        sleep_seconds=0,
    )
    assert snap.success is True
    assert snap.sync_errors == {"friends": 1}
    assert snap.friends_count is None
    assert len(snap.trophy_games) == 2


def test_fetch_snapshot_flags_expired_token_without_crashing() -> None:
    snap = fetch_snapshot(
        "secret_npsso_token_123456",
        client_factory=_make_fake_psn_factory(
            auth_error=_FakePSNAWPAuthenticationError("401 Unauthorized NPSSO secret_npsso_token_123456")
        ),
        sleep_seconds=0,
    )
    assert snap.success is False
    assert snap.token_expired is True
    assert "401" in (snap.error_message or "")


def test_helpers_sanitize_and_convert_timestamps() -> None:
    assert sanitize_label('Title "One"\nLine') == "Title 'One' Line"
    assert len(sanitize_label("x" * 200)) == 128
    assert datetime_to_ms("2026-12-15T00:00:00Z") == 1797292800000
    assert datetime_to_ms(None) == 0
