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
    title_icon_url: str | None = None
    title_detail: str | None = None
    has_trophy_groups: bool = False
    hidden_flag: bool = False
    trophy_set_version: str | None = None
    np_service_name: str | None = None
    raw_platform: object | None = None

    @property
    def earned_total(self) -> int:
        """Total earned trophies for this title."""
        return (
            self.earned_bronze
            + self.earned_silver
            + self.earned_gold
            + self.earned_platinum
        )

    @property
    def defined_total(self) -> int:
        """Total defined trophies for this title."""
        return (
            self.defined_bronze
            + self.defined_silver
            + self.defined_gold
            + self.defined_platinum
        )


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
    image_url: str | None = None


@dataclass(frozen=True)
class TrophyDetailRecord:
    """Individual earned or unearned trophy with exact unlock timestamp and rarity."""

    np_communication_id: str
    title_name: str
    platform: str
    trophy_id: int
    trophy_group_id: str
    trophy_name: str
    trophy_detail: str | None
    trophy_type: str
    trophy_points: int
    trophy_hidden: bool
    earned: bool
    earned_at_ms: int | None = None
    earned_date_local: str | None = None
    earned_month_local: str | None = None
    earned_year_local: int | None = None
    earned_hour_local: int | None = None
    earned_weekday_local: str | None = None
    progressed_at_ms: int | None = None
    progress: int | None = None
    progress_rate: int | None = None
    progress_target_value: int | None = None
    trophy_rarity: str | None = None
    trophy_earn_rate: float | None = None
    rarity_bucket: str | None = None
    trophy_icon_url: str | None = None
    trophy_reward_name: str | None = None
    trophy_reward_img_url: str | None = None
    trophy_set_version: str | None = None


@dataclass(frozen=True)
class TrophyGroupRecord:
    """Per-DLC / trophy group completion summary."""

    np_communication_id: str
    title_name: str
    platform: str
    trophy_group_id: str
    trophy_group_name: str | None
    trophy_group_detail: str | None
    trophy_group_icon_url: str | None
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
class TrophySyncStateRecord:
    """Persistent cursor record for incremental/chunked per-game detail syncs."""

    np_communication_id: str
    platform: str
    title_name: str
    trophy_set_version: str | None
    last_updated_ms: int | None
    earned_total: int
    defined_total: int
    has_trophy_groups: bool
    trophy_count_synced: int
    groups_synced: bool
    detail_synced_at_iso: str


@dataclass
class AccountSnapshot:
    """Canonical daily PlayStation Network snapshot passed to all sinks."""

    snapshot_date: str
    timestamp_ms: int
    synced_at_iso: str
    online_id: str | None = None
    about_me: str | None = None
    avatar_url: str | None = None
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
    trophy_details: list[TrophyDetailRecord] = field(default_factory=list)
    trophy_groups: list[TrophyGroupRecord] = field(default_factory=list)
    synced_game_states: list[TrophySyncStateRecord] = field(default_factory=list)
    games_completed: int = 0
    games_in_progress: int = 0
    games_unplayed: int = 0
    unearned_trophies_total: int = 0
    library_completion_rate_pct: float | None = None
    platform_game_counts: dict[str, int] = field(default_factory=dict)
    completion_buckets: dict[str, int] = field(default_factory=dict)
    total_playtime_hours: float | None = None
    platform_playtime_hours: dict[str, float] = field(default_factory=dict)
    games_played_last_30d: int = 0
    detail_games_fetched: int = 0
    detail_games_pending: int = 0
    rate_limited: bool = False
    sync_duration_seconds: float = 0.0
    api_calls_used: int = 0
    sync_errors: dict[str, int] = field(default_factory=dict)
    token_expired: bool = False
    error_message: str | None = None

    @property
    def success(self) -> bool:
        """Return True when the core PSN account sync succeeded."""
        return self.error_message is None
