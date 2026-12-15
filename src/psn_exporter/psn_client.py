"""Rate-limit-safe PlayStation Network (PSNAWP) collector."""

from __future__ import annotations

import logging
import socket
import time
from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from psnawp_api import PSNAWP

from .config import redact_secrets
from .models import (
    AccountSnapshot,
    DeviceRecord,
    GamePlaytimeRecord,
    GameTrophyRecord,
)

logger = logging.getLogger(__name__)

API_SLEEP_LIGHT = 0.3
SOCKET_TIMEOUT_SECONDS = 30
TOKEN_EXPIRED_MARKERS = ("unauthorized", "expired", "401", "npsso", "invalid_grant")


def sanitize_label(value: object, max_length: int = 128) -> str:
    """Normalize a metric or metadata label for Prometheus compatibility."""
    if value is None:
        return "unknown"
    val_str = str(value).replace('"', "'").replace("\n", " ").strip()
    return val_str[:max_length] if len(val_str) > max_length else val_str


def datetime_to_ms(dt: object) -> int:
    """Convert a datetime, epoch number, or ISO timestamp into epoch milliseconds."""
    if not dt:
        return 0
    if isinstance(dt, (int, float)):
        return int(dt * 1000) if dt < 1e11 else int(dt)
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except ValueError:
            return 0
    if hasattr(dt, "timestamp"):
        return int(dt.timestamp() * 1000)
    return 0


def is_token_expired_error(exc: Exception) -> bool:
    """Heuristically identify expired or invalid Sony NPSSO token errors."""
    cls_name = type(exc).__name__.lower()
    if "authentication" in cls_name:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in TOKEN_EXPIRED_MARKERS)


def _normalize_title_platform(raw_platform: object) -> str:
    if not raw_platform:
        return "unknown"
    try:
        items = list(raw_platform)  # type: ignore[arg-type]
        return sanitize_label(str(items[0]) if items else "unknown")
    except TypeError:
        return sanitize_label(str(raw_platform))


def _normalize_category_platform(category: object) -> str:
    cat_str = str(category or "").lower()
    if "ps5" in cat_str:
        return "PS5"
    if "ps4" in cat_str:
        return "PS4"
    return "OTHER"


def _pause(sleep_fn: Callable[[float], None], sleep_seconds: float) -> None:
    if sleep_seconds > 0:
        sleep_fn(sleep_seconds)


def fetch_snapshot(
    token: str,
    *,
    timezone_name: str = "Asia/Kolkata",
    client_factory: Callable[[str], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    sleep_seconds: float = API_SLEEP_LIGHT,
    now_provider: Callable[[], datetime] | None = None,
) -> AccountSnapshot:
    """Fetch a normalized PSN account and library snapshot using ~8 API calls."""
    socket.setdefaulttimeout(SOCKET_TIMEOUT_SECONDS)

    now_utc = now_provider() if now_provider else datetime.now(UTC)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)
    local_tz = ZoneInfo(timezone_name)
    local_now = now_utc.astimezone(local_tz)

    ts_ms = int(now_utc.timestamp() * 1000)
    synced_at_iso = now_utc.isoformat()
    snapshot_date = local_now.date().isoformat()

    start_mono = time.monotonic()
    api_calls = 0
    sync_errors: dict[str, int] = {}

    snapshot = AccountSnapshot(
        snapshot_date=snapshot_date,
        timestamp_ms=ts_ms,
        synced_at_iso=synced_at_iso,
    )

    try:
        psn = client_factory(token) if client_factory else PSNAWP(token)
        client = psn.me()  # type: ignore[attr-defined]
        api_calls += 1
        logger.info("Connected to PSN API successfully.")

        # 1. Account & trophy summary
        summary = client.trophy_summary()
        api_calls += 1
        _pause(sleep_fn, sleep_seconds)

        snapshot.trophy_level = int(getattr(summary, "trophy_level", 0) or 0)
        snapshot.trophy_progress_pct = int(getattr(summary, "progress", 0) or 0)
        snapshot.trophy_tier = int(getattr(summary, "tier", 0) or 0)

        earned = getattr(summary, "earned_trophies", None)
        if earned:
            b_cnt = int(getattr(earned, "bronze", 0) or 0)
            s_cnt = int(getattr(earned, "silver", 0) or 0)
            g_cnt = int(getattr(earned, "gold", 0) or 0)
            p_cnt = int(getattr(earned, "platinum", 0) or 0)
            snapshot.has_trophies = True
            snapshot.bronze = b_cnt
            snapshot.silver = s_cnt
            snapshot.gold = g_cnt
            snapshot.platinum = p_cnt
            snapshot.total_trophies = b_cnt + s_cnt + g_cnt + p_cnt
            snapshot.trophy_points_total = (
                (b_cnt * 15) + (s_cnt * 30) + (g_cnt * 90) + (p_cnt * 300)
            )

        # 2. Profile, hardware & pending friend requests
        try:
            prof_data = client.get_profile_legacy()
            api_calls += 1
            _pause(sleep_fn, sleep_seconds)
            profile_obj = prof_data.get("profile", {}) if isinstance(prof_data, dict) else {}
            snapshot.is_plus = profile_obj.get("plus", 0) == 1
        except Exception as exc:
            logger.warning("Failed to fetch profile info: %s", redact_secrets(str(exc)))
            sync_errors["profile"] = 1

        try:
            devices_raw = list(client.get_account_devices())
            api_calls += 1
            _pause(sleep_fn, sleep_seconds)
            snapshot.devices_fetched = True
            for dev in devices_raw:
                act_ms = datetime_to_ms(dev.get("activationDate")) if isinstance(dev, dict) else 0
                dev_type = dev.get("deviceType", "unknown") if isinstance(dev, dict) else "unknown"
                snapshot.devices.append(
                    DeviceRecord(
                        model=sanitize_label(dev_type),
                        activation_timestamp_ms=act_ms if act_ms > 0 else None,
                    )
                )
        except Exception as exc:
            logger.warning("Failed to fetch devices: %s", redact_secrets(str(exc)))
            sync_errors["devices"] = 1

        try:
            reqs = list(client.friend_requests())
            api_calls += 1
            _pause(sleep_fn, sleep_seconds)
            snapshot.friend_requests_pending = len(reqs)
        except Exception as exc:
            logger.warning("Failed to fetch friend requests: %s", redact_secrets(str(exc)))

        # 3. Social (friends count & online presences)
        try:
            friends = list(client.friends_list())
            api_calls += 1
            _pause(sleep_fn, sleep_seconds)
            snapshot.friends_count = len(friends)

            online_count = 0
            friend_ids = [f.account_id for f in friends if hasattr(f, "account_id")]
            if friend_ids:
                get_pres = getattr(client, "get_presences", None) or getattr(client, "presence", None)
                if callable(get_pres):
                    try:
                        presences = get_pres(friend_ids)
                        api_calls += 1
                        _pause(sleep_fn, sleep_seconds)
                        for pres in presences:
                            try:
                                status = pres.basic_presence.primary_platform_info.online_status
                                if status == "online":
                                    online_count += 1
                            except (AttributeError, TypeError):
                                pass
                    except Exception:
                        pass
            snapshot.friends_online_count = online_count
        except Exception as exc:
            logger.warning("Failed to fetch friends list: %s", redact_secrets(str(exc)))
            sync_errors["friends"] = 1

        # 4. Game trophy library & backlog breakdown
        logger.info("Fetching trophy titles...")
        trophy_titles = list(client.trophy_titles())
        api_calls += 1
        _pause(sleep_fn, sleep_seconds)

        progress_sum = 0.0
        for tt in trophy_titles:
            title_name = sanitize_label(getattr(tt, "title_name", None))
            np_id = sanitize_label(getattr(tt, "np_communication_id", None))
            platform = _normalize_title_platform(getattr(tt, "title_platform", None))
            prog = float(getattr(tt, "progress", 0) or 0)
            progress_sum += prog

            if prog >= 100.0:
                snapshot.games_completed += 1
            elif prog > 0.0:
                snapshot.games_in_progress += 1
            else:
                snapshot.games_unplayed += 1

            earned_t = getattr(tt, "earned_trophies", None)
            defined_t = getattr(tt, "defined_trophies", None)
            last_upd = getattr(tt, "last_updated_datetime", None) or getattr(
                tt, "last_updated_date_time", None
            )
            last_upd_ms = datetime_to_ms(last_upd)

            snapshot.trophy_games.append(
                GameTrophyRecord(
                    title_name=title_name,
                    np_communication_id=np_id,
                    platform=platform,
                    progress_pct=prog,
                    earned_bronze=int(getattr(earned_t, "bronze", 0) or 0) if earned_t else 0,
                    earned_silver=int(getattr(earned_t, "silver", 0) or 0) if earned_t else 0,
                    earned_gold=int(getattr(earned_t, "gold", 0) or 0) if earned_t else 0,
                    earned_platinum=int(getattr(earned_t, "platinum", 0) or 0) if earned_t else 0,
                    defined_bronze=int(getattr(defined_t, "bronze", 0) or 0) if defined_t else 0,
                    defined_silver=int(getattr(defined_t, "silver", 0) or 0) if defined_t else 0,
                    defined_gold=int(getattr(defined_t, "gold", 0) or 0) if defined_t else 0,
                    defined_platinum=int(getattr(defined_t, "platinum", 0) or 0)
                    if defined_t
                    else 0,
                    last_updated_ms=last_upd_ms if last_upd_ms > 0 else None,
                )
            )

        if trophy_titles:
            snapshot.library_completion_rate_pct = round(progress_sum / len(trophy_titles), 2)

        # 5. Playtime & session velocity
        logger.info("Fetching title play statistics...")
        try:
            titles = list(client.title_stats())
            api_calls += 1
            _pause(sleep_fn, sleep_seconds)

            total_play_minutes = 0.0
            platform_play_minutes: dict[str, float] = {}
            recent_30d = 0

            for title in titles:
                title_name = sanitize_label(getattr(title, "name", None))
                title_id = (
                    sanitize_label(title.title_id) if hasattr(title, "title_id") else "unknown"
                )
                plat_label = _normalize_category_platform(getattr(title, "category", ""))

                play_mins = 0.0
                play_dur = getattr(title, "play_duration", None)
                if play_dur:
                    play_mins = play_dur.total_seconds() / 60.0
                    total_play_minutes += play_mins
                    platform_play_minutes[plat_label] = (
                        platform_play_minutes.get(plat_label, 0.0) + play_mins
                    )

                p_count = int(title.play_count) if getattr(title, "play_count", None) is not None else 0
                avg_sess = round(play_mins / p_count, 1) if p_count > 0 and play_mins > 0 else None

                first_dt = getattr(title, "first_played_date_time", None)
                last_dt = getattr(title, "last_played_date_time", None)
                first_ms = datetime_to_ms(first_dt)
                last_ms = datetime_to_ms(last_dt)

                is_recent_30d = False
                if last_dt:
                    try:
                        last_aware = (
                            last_dt.replace(tzinfo=UTC)
                            if getattr(last_dt, "tzinfo", None) is None
                            else last_dt
                        )
                        if (now_utc - last_aware).days <= 30:
                            recent_30d += 1
                            is_recent_30d = True
                    except TypeError:
                        pass

                snapshot.playtime_games.append(
                    GamePlaytimeRecord(
                        title_name=title_name,
                        title_id=title_id,
                        platform=plat_label,
                        play_time_minutes=round(play_mins, 2),
                        play_count=p_count,
                        avg_session_minutes=avg_sess,
                        first_played_ms=first_ms if first_ms > 0 else None,
                        last_played_ms=last_ms if last_ms > 0 else None,
                        played_last_30d=is_recent_30d,
                    )
                )

            snapshot.total_playtime_hours = round(total_play_minutes / 60.0, 2)
            snapshot.platform_playtime_hours = {
                plat: round(mins / 60.0, 2) for plat, mins in platform_play_minutes.items()
            }
            snapshot.games_played_last_30d = recent_30d
        except Exception as exc:
            logger.warning("Failed to fetch title stats: %s", redact_secrets(str(exc)))
            sync_errors["title_stats"] = 1

        snapshot.api_calls_used = api_calls
        snapshot.sync_errors = sync_errors
        snapshot.sync_duration_seconds = round(time.monotonic() - start_mono, 2)
        logger.info(
            "PSN sync complete: %d trophy titles, %d played titles in %.2fs (%d API calls).",
            len(snapshot.trophy_games),
            len(snapshot.playtime_games),
            snapshot.sync_duration_seconds,
            api_calls,
        )
        return snapshot

    except Exception as exc:
        clean_err = redact_secrets(str(exc))
        logger.error("PSN sync error: %s", clean_err)
        snapshot.api_calls_used = api_calls
        snapshot.sync_errors = {**sync_errors, "general": 1}
        snapshot.sync_duration_seconds = round(time.monotonic() - start_mono, 2)
        snapshot.token_expired = is_token_expired_error(exc)
        snapshot.error_message = clean_err
        return snapshot
