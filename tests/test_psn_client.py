"""Tests for rate-limited, chunked PSNAWP collector with mocked Sony API objects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from psnawp_api.models.trophies.trophy_constants import (
    PlatformType,
    TrophyRarity,
    TrophyType,
)

from psn_exporter.models import GameTrophyRecord, TrophySyncStateRecord
from psn_exporter.psn_client import (
    classify_rarity_bucket,
    datetime_to_ms,
    fetch_snapshot,
    sanitize_label,
    select_games_for_detail_sync,
)


class _FakePSNAWPAuthenticationError(Exception):
    pass


class _FakePSNAWPManyRequestsError(Exception):
    pass


def _make_fake_psn_factory(
    *,
    auth_error: Exception | None = None,
    friends_error: Exception | None = None,
    rate_limit_on_trophies_id: str | None = None,
    use_legacy_presence: bool = False,
):
    now = datetime(2026, 12, 15, 0, 30, 0, tzinfo=UTC)
    trophy_calls_seen: list[str] = []

    class FakeClient:
        def trophy_summary(self):
            return SimpleNamespace(
                trophy_level=240,
                progress=45,
                tier=3,
                earned_trophies=SimpleNamespace(bronze=100, silver=20, gold=10, platinum=2),
            )

        def get_profile_legacy(self):
            return {
                "profile": {
                    "onlineId": "Sai7Teja",
                    "aboutMe": "PS5 Gamer",
                    "plus": 1,
                    "avatarUrls": [{"avatarUrl": "https://img.example.com/a.png"}],
                }
            }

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

        def trophy_titles(self, page_size=50):
            return [
                SimpleNamespace(
                    title_name='God of War "Ragnarok"',
                    np_communication_id="NPWR12345_00",
                    title_platform=frozenset({PlatformType.PS5}),
                    has_trophy_groups=True,
                    hidden_flag=False,
                    trophy_set_version="01.02",
                    np_service_name="trophy2",
                    title_icon_url="https://img.example.com/gow.png",
                    progress=100,
                    earned_trophies=SimpleNamespace(bronze=20, silver=10, gold=5, platinum=1),
                    defined_trophies=SimpleNamespace(bronze=20, silver=10, gold=5, platinum=1),
                    last_updated_date_time=now - timedelta(days=2),
                ),
                SimpleNamespace(
                    title_name="Unplayed Indie",
                    np_communication_id="NPWR99999_00",
                    title_platform=frozenset({PlatformType.PS4}),
                    has_trophy_groups=False,
                    hidden_flag=False,
                    trophy_set_version="01.00",
                    np_service_name="trophy",
                    progress=0,
                    earned_trophies=SimpleNamespace(bronze=0, silver=0, gold=0, platinum=0),
                    defined_trophies=SimpleNamespace(bronze=10, silver=5, gold=2, platinum=1),
                    last_updated_date_time=now - timedelta(days=100),
                ),
            ]

        def trophies(self, np_comm_id, platform, include_progress=False, trophy_group_id="default", page_size=200):
            assert include_progress is True
            assert trophy_group_id == "all"
            trophy_calls_seen.append(np_comm_id)
            if rate_limit_on_trophies_id == np_comm_id:
                raise _FakePSNAWPManyRequestsError("429 Too Many Requests")
            return [
                SimpleNamespace(
                    trophy_id=0,
                    trophy_group_id="default",
                    trophy_name="The Bear and the Wolf",
                    trophy_detail="Collect all trophies",
                    trophy_type=TrophyType.PLATINUM,
                    trophy_hidden=False,
                    earned=True,
                    earned_date_time=datetime(2026, 12, 13, 13, 15, 0, tzinfo=UTC),  # 18:45 IST (Sun)
                    progressed_date_time=None,
                    progress=None,
                    progress_rate=None,
                    trophy_progress_target_value=None,
                    trophy_rarity=TrophyRarity.VERY_RARE,
                    trophy_earn_rate=6.5,
                    trophy_icon_url="https://img.example.com/t0.png",
                    trophy_reward_name=None,
                    trophy_reward_img_url=None,
                    trophy_set_version="01.02",
                )
            ]

        def trophy_groups_summary(self, np_comm_id, platform, include_progress=False):
            assert include_progress is True
            return SimpleNamespace(
                trophy_groups=[
                    SimpleNamespace(
                        trophy_group_id="001",
                        trophy_group_name="Valhalla",
                        trophy_group_detail="Free DLC",
                        trophy_group_icon_url="https://img.example.com/dlc.png",
                        progress=50,
                        earned_trophies=SimpleNamespace(bronze=3, silver=1, gold=0, platinum=0),
                        defined_trophies=SimpleNamespace(bronze=6, silver=2, gold=0, platinum=0),
                        last_updated_datetime=now - timedelta(days=2),
                    )
                ]
            )

        def title_stats(self, page_size=200):
            return [
                SimpleNamespace(
                    name='God of War "Ragnarok"',
                    title_id="PPSA08329_00",
                    category="ps5_native_game",
                    image_url="https://img.example.com/gow_store.png",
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
        calls_seen = trophy_calls_seen

        def __init__(self, _token: str) -> None:
            if auth_error:
                raise auth_error

        def me(self):
            return FakeClient()

    return FakePSN


def test_fetch_snapshot_collects_summary_chunked_trophies_and_dlc_groups() -> None:
    factory = _make_fake_psn_factory()
    snap = fetch_snapshot(
        "dummy_token",
        chunk_games_limit=1,
        max_http_calls_per_run=35,
        client_factory=factory,
        sleep_seconds=0,
        sleep_detail_seconds=0,
        now_provider=lambda: datetime(2026, 12, 15, 0, 30, 0, tzinfo=UTC),
    )

    assert snap.success is True
    assert snap.online_id == "Sai7Teja"
    assert snap.trophy_level == 240
    assert snap.trophy_points_total == 3600
    assert snap.unearned_trophies_total == 18
    assert snap.platform_game_counts == {"PS5": 1, "PS4": 1}
    assert snap.completion_buckets["80_100"] == 1
    assert snap.completion_buckets["0_20"] == 1

    # Chunk cap 1 -> synced GoW (earned>0 prioritized first), deferred Unplayed Indie
    assert snap.detail_games_fetched == 1
    assert snap.detail_games_pending == 1
    assert factory.calls_seen == ["NPWR12345_00"]
    assert len(snap.trophy_details) == 1
    tr = snap.trophy_details[0]
    assert tr.earned is True
    assert tr.earned_date_local == "2026-12-13"
    assert tr.earned_month_local == "2026-12"
    assert tr.earned_hour_local == 18
    assert tr.earned_weekday_local == "Sun"
    assert tr.trophy_points == 300
    assert tr.rarity_bucket == "Very Rare"
    assert len(snap.trophy_groups) == 1
    assert snap.trophy_groups[0].trophy_group_name == "Valhalla"


def test_incremental_sync_skips_unchanged_games_and_respects_http_budget() -> None:
    now = datetime(2026, 12, 15, 0, 30, 0, tzinfo=UTC)
    existing = {
        ("NPWR12345_00", "PS5"): TrophySyncStateRecord(
            np_communication_id="NPWR12345_00",
            platform="PS5",
            title_name='God of War "Ragnarok"',
            trophy_set_version="01.02",
            last_updated_ms=int((now - timedelta(days=2)).timestamp() * 1000),
            earned_total=36,
            defined_total=36,
            has_trophy_groups=True,
            trophy_count_synced=36,
            groups_synced=True,
            detail_synced_at_iso=(now - timedelta(days=1)).isoformat(),
        ),
        ("NPWR99999_00", "PS4"): TrophySyncStateRecord(
            np_communication_id="NPWR99999_00",
            platform="PS4",
            title_name="Unplayed Indie",
            trophy_set_version="01.00",
            last_updated_ms=int((now - timedelta(days=100)).timestamp() * 1000),
            earned_total=0,
            defined_total=18,
            has_trophy_groups=False,
            trophy_count_synced=18,
            groups_synced=True,
            detail_synced_at_iso=(now - timedelta(days=1)).isoformat(),
        ),
    }

    factory = _make_fake_psn_factory()
    snap = fetch_snapshot(
        "dummy_token",
        existing_states=existing,
        client_factory=factory,
        sleep_seconds=0,
        sleep_detail_seconds=0,
        now_provider=lambda: now,
    )
    assert snap.detail_games_fetched == 0
    assert snap.detail_games_pending == 0
    assert factory.calls_seen == []

    # Now test hard HTTP call ceiling preventing even 1 game if budget exhausted
    snap_capped = fetch_snapshot(
        "dummy_token",
        existing_states={},
        chunk_games_limit=5,
        max_http_calls_per_run=10,
        client_factory=_make_fake_psn_factory(),
        sleep_seconds=0,
        sleep_detail_seconds=0,
        now_provider=lambda: now,
    )
    assert snap_capped.detail_games_fetched == 0
    assert snap_capped.detail_games_pending == 2


def test_rate_limit_mid_chunk_halts_cleanly_preserving_prior_data() -> None:
    snap = fetch_snapshot(
        "dummy_token",
        chunk_games_limit=5,
        max_http_calls_per_run=40,
        client_factory=_make_fake_psn_factory(rate_limit_on_trophies_id="NPWR99999_00"),
        sleep_seconds=0,
        sleep_detail_seconds=0,
        now_provider=lambda: datetime(2026, 12, 15, 0, 30, 0, tzinfo=UTC),
    )
    assert snap.success is True
    assert snap.rate_limited is True
    assert snap.detail_games_fetched == 1
    assert snap.detail_games_pending == 1
    assert len(snap.trophy_details) == 1


def test_select_games_prioritizes_dirty_over_unearned_and_stale() -> None:
    now = datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC)
    games = [
        GameTrophyRecord("Stale Game", "NPWR1", "PS5", 50.0, earned_bronze=1, defined_bronze=2),
        GameTrophyRecord("New Backlog", "NPWR2", "PS4", 0.0, earned_bronze=0, defined_bronze=2),
        GameTrophyRecord("New Played", "NPWR3", "PS5", 20.0, earned_bronze=1, defined_bronze=5),
    ]
    states = {
        ("NPWR1", "PS5"): TrophySyncStateRecord(
            "NPWR1", "PS5", "Stale Game", None, None, 1, 2, False, 2, True, "2026-01-01T00:00:00+00:00"
        )
    }
    ordered, backlog = select_games_for_detail_sync(
        games, states, now_utc=now, stale_refresh_days=90
    )
    assert backlog == 2
    assert [g.np_communication_id for g in ordered] == ["NPWR3", "NPWR2"]

    # When backlog is empty, 1 oldest stale game refreshes
    states[("NPWR2", "PS4")] = TrophySyncStateRecord(
        "NPWR2", "PS4", "New Backlog", None, None, 0, 2, False, 2, True, now.isoformat()
    )
    states[("NPWR3", "PS5")] = TrophySyncStateRecord(
        "NPWR3", "PS5", "New Played", None, None, 1, 5, False, 5, True, now.isoformat()
    )
    ordered_stale, backlog2 = select_games_for_detail_sync(
        games, states, now_utc=now, stale_refresh_days=90
    )
    assert backlog2 == 0
    assert [g.np_communication_id for g in ordered_stale] == ["NPWR1"]


def test_fetch_snapshot_tolerates_partial_friends_error() -> None:
    snap = fetch_snapshot(
        "dummy_token",
        fetch_details=False,
        client_factory=_make_fake_psn_factory(friends_error=RuntimeError("rate limit")),
        sleep_seconds=0,
    )
    assert snap.success is True
    assert snap.sync_errors == {"friends": 1}
    assert snap.friends_count is None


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


def test_helpers_sanitize_rarity_and_convert_timestamps() -> None:
    assert sanitize_label('Title "One"\nLine') == "Title 'One' Line"
    assert len(sanitize_label("x" * 200)) == 128
    assert datetime_to_ms("2026-12-15T00:00:00Z") == 1797292800000
    assert datetime_to_ms(None) == 0
    assert classify_rarity_bucket(2.1, None) == "Ultra Rare"
    assert classify_rarity_bucket(7.5, None) == "Very Rare"
    assert classify_rarity_bucket(15.0, None) == "Rare"
    assert classify_rarity_bucket(32.0, None) == "Uncommon"
    assert classify_rarity_bucket(75.0, None) == "Common"
