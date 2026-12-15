"""Typed snapshot data models shared across PSN collector and export sinks."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DeviceRecord:
    """Registered console device summary."""

    model: str
    activation_timestamp_ms: int | None = None


@dataclass(frozen=True)
class GameTrophyRecord:
    """Per-title trophy completion record from PSNAWP trophy_titles()."""

    title_name: str
    np_communication_id: str
    platform: str
    progress_pct: float
    earned_bronze: int = 0
    earned_silver: int = 0
    earned_gold: int = 0
    earned_platinum: int = 0
    defined_bronze: int = 0
    defined_silver: int = 0
    defined_gold: int = 0
    defined_platinum: int = 0
    last_updated_ms: int | None = None


@dataclass(frozen=True)
class GamePlaytimeRecord:
    """Per-title play duration record from PSNAWP title_stats()."""

    title_name: str
    title_id: str
    platform: str
    play_time_minutes: float
    play_count: int
    avg_session_minutes: float | None = None
    first_played_ms: int | None = None
    last_played_ms: int | None = None
    played_last_30d: bool = False


@dataclass
class AccountSnapshot:
    """Canonical daily PlayStation Network snapshot passed to all sinks."""

    snapshot_date: str
    timestamp_ms: int
    synced_at_iso: str
    trophy_level: int = 0
    trophy_progress_pct: int = 0
    trophy_tier: int = 0
    bronze: int = 0
    silver: int = 0
    gold: int = 0
    platinum: int = 0
    total_trophies: int = 0
    trophy_points_total: int = 0
    has_trophies: bool = False
    is_plus: bool | None = None
    devices: list[DeviceRecord] = field(default_factory=list)
    devices_fetched: bool = False
    friend_requests_pending: int | None = None
    friends_count: int | None = None
    friends_online_count: int = 0
    trophy_games: list[GameTrophyRecord] = field(default_factory=list)
    playtime_games: list[GamePlaytimeRecord] = field(default_factory=list)
    games_completed: int = 0
    games_in_progress: int = 0
    games_unplayed: int = 0
    library_completion_rate_pct: float | None = None
    total_playtime_hours: float | None = None
    platform_playtime_hours: dict[str, float] = field(default_factory=dict)
    games_played_last_30d: int = 0
    sync_duration_seconds: float = 0.0
    api_calls_used: int = 0
    sync_errors: dict[str, int] = field(default_factory=dict)
    token_expired: bool = False
    error_message: str | None = None

    @property
    def success(self) -> bool:
        """Return True when the core PSN account sync succeeded."""
        return self.error_message is None
