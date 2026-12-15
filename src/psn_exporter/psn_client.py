"""Rate-limit-safe, chunked PlayStation Network (PSNAWP) collector."""

from __future__ import annotations

import logging
import socket
import time
from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from psnawp_api import PSNAWP
from psnawp_api.models.trophies.trophy_constants import PlatformType

from .config import redact_secrets
from .models import (
    AccountSnapshot,
    DeviceRecord,
    GamePlaytimeRecord,
    GameTrophyRecord,
    TrophyDetailRecord,
    TrophyGroupRecord,
    TrophySyncStateRecord,
)

logger = logging.getLogger(__name__)

API_SLEEP_LIGHT = 0.5
API_SLEEP_DETAIL = 2.0
SOCKET_TIMEOUT_SECONDS = 30
TOKEN_EXPIRED_MARKERS = ("unauthorized", "expired", "401", "npsso", "invalid_grant")
RATE_LIMIT_MARKERS = ("too many requests", "429", "rate limit", "manyrequests")
TROPHY_POINTS_BY_TYPE = {"bronze": 15, "silver": 30, "gold": 90, "platinum": 300}
WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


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
    """Identify expired or invalid Sony NPSSO token errors."""
    cls_name = type(exc).__name__.lower()
    if "authentication" in cls_name:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in TOKEN_EXPIRED_MARKERS)


def is_rate_limit_error(exc: Exception) -> bool:
    """Identify Sony 429 / rate-limit errors."""
    cls_name = type(exc).__name__.lower()
    if "manyrequests" in cls_name:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in RATE_LIMIT_MARKERS)


def classify_rarity_bucket(earn_rate: float | None, rarity_name: str | None) -> str:
    """Map Sony earn rate (%) to PSNProfiles-equivalent rarity buckets."""
    if earn_rate is not None:
        if earn_rate < 5.0:
            return "Ultra Rare"
        if earn_rate < 10.0:
            return "Very Rare"
        if earn_rate < 20.0:
            return "Rare"
        if earn_rate < 50.0:
            return "Uncommon"
        return "Common"
    mapping = {
        "ULTRA_RARE": "Ultra Rare",
        "VERY_RARE": "Very Rare",
        "RARE": "Rare",
        "COMMON": "Common",
    }
    return mapping.get(rarity_name or "", "Common")


def _enum_name(val: object, default: str = "") -> str:
    if val is None:
        return default
    if hasattr(val, "name"):
        return str(val.name)
    if hasattr(val, "value"):
        return str(val.value)
    return str(val)


def _enum_value(val: object, default: str = "") -> str:
    if val is None:
        return default
    if hasattr(val, "value"):
        return str(val.value)
    return str(val)


def _normalize_title_platform(raw_platform: object) -> tuple[str, object, str]:
    """Return (primary_platform_str, raw_enum_for_api, library_bucket_platform)."""
    if not raw_platform:
        return "unknown", PlatformType.UNKNOWN, "OTHER"
    try:
        items = list(raw_platform)  # type: ignore[arg-type]
    except TypeError:
        text = sanitize_label(str(raw_platform))
        return text, raw_platform, _bucket_platform(text, multi=False)

    if not items:
        return "unknown", PlatformType.UNKNOWN, "OTHER"

    ordered = sorted(items, key=lambda p: _enum_value(p, str(p)))
    # Prefer PS5 API endpoint when a multiplatform title includes PS5
    primary = next((p for p in ordered if "PS5" in _enum_value(p, str(p)).upper()), ordered[0])
    primary_str = sanitize_label(_enum_value(primary, str(primary)))
    bucket = _bucket_platform(primary_str, multi=len(ordered) > 1)
    return primary_str, primary, bucket


def _bucket_platform(primary_str: str, *, multi: bool) -> str:
    if multi:
        return "MULTI"
    up = primary_str.upper()
    for plat in ("PS5", "PS4", "PS3"):
        if plat in up:
            return plat
    if "VITA" in up:
        return "PS_VITA"
    return "OTHER"


def _normalize_category_platform(category: object) -> str:
    cat_str = str(category or "").lower()
    if "ps5" in cat_str:
        return "PS5"
    if "ps4" in cat_str:
        return "PS4"
    return "OTHER"


def _completion_bucket(progress_pct: float) -> str:
    if progress_pct >= 80.0:
        return "80_100"
    if progress_pct >= 60.0:
        return "60_80"
    if progress_pct >= 40.0:
        return "40_60"
    if progress_pct >= 20.0:
        return "20_40"
    return "0_20"


def _pause(sleep_fn: Callable[[float], None], sleep_seconds: float) -> None:
    if sleep_seconds > 0:
        sleep_fn(sleep_seconds)


def estimate_game_detail_calls(game: GameTrophyRecord) -> int:
    """Estimate Sony HTTP calls required to fetch trophies + DLC groups for a title."""
    pages = max(1, (game.defined_total + 199) // 200)
    trophy_calls = 2 * pages
    group_calls = 2 if game.has_trophy_groups else 0
    return trophy_calls + group_calls


def select_games_for_detail_sync(
    trophy_games: list[GameTrophyRecord],
    existing_states: dict[tuple[str, str], TrophySyncStateRecord] | None,
    *,
    now_utc: datetime,
    stale_refresh_days: int = 90,
) -> tuple[list[GameTrophyRecord], int]:
    """Prioritize dirty/new games first, then unearned backfill, then stale refreshes.

    Returns (ordered_candidates, priority_queue_count_before_chunk_limit).
    """
    states = existing_states or {}
    dirty_or_earned: list[GameTrophyRecord] = []
    unearned_backfill: list[GameTrophyRecord] = []
    stale_candidates: list[tuple[str, GameTrophyRecord]] = []

    for game in trophy_games:
        if not game.np_communication_id or game.np_communication_id == "unknown":
            continue

        key = (game.np_communication_id, game.platform)
        prev = states.get(key)
        if prev is None:
            if game.earned_total > 0:
                dirty_or_earned.append(game)
            else:
                unearned_backfill.append(game)
            continue

        changed = (
            game.earned_total != prev.earned_total
            or game.defined_total != prev.defined_total
            or game.last_updated_ms != prev.last_updated_ms
            or (game.trophy_set_version or "") != (prev.trophy_set_version or "")
            or (game.has_trophy_groups and not prev.groups_synced)
        )
        if changed:
            dirty_or_earned.append(game)
            continue

        if stale_refresh_days > 0 and prev.detail_synced_at_iso:
            try:
                synced_dt = datetime.fromisoformat(prev.detail_synced_at_iso.replace("Z", "+00:00"))
                if (now_utc - synced_dt).days >= stale_refresh_days:
                    stale_candidates.append((prev.detail_synced_at_iso, game))
            except ValueError:
                pass

    dirty_or_earned.sort(key=lambda g: g.last_updated_ms or 0, reverse=True)
    backlog_count = len(dirty_or_earned) + len(unearned_backfill)
    ordered = dirty_or_earned + unearned_backfill

    if not ordered and stale_candidates:
        stale_candidates.sort(key=lambda item: item[0])
        ordered.append(stale_candidates[0][1])

    return ordered, backlog_count


def _build_trophy_detail(
    trophy: object,
    *,
    game: GameTrophyRecord,
    local_tz: ZoneInfo,
) -> TrophyDetailRecord:
    raw_type = _enum_value(getattr(trophy, "trophy_type", None), "bronze").lower()
    if raw_type not in TROPHY_POINTS_BY_TYPE:
        raw_type = "bronze"

    earned = bool(getattr(trophy, "earned", False))
    earned_dt = getattr(trophy, "earned_date_time", None)
    earned_at_ms = datetime_to_ms(earned_dt)

    earned_date_local = None
    earned_month_local = None
    earned_year_local = None
    earned_hour_local = None
    earned_weekday_local = None

    if earned and earned_at_ms > 0:
        dt_utc = datetime.fromtimestamp(earned_at_ms / 1000.0, tz=UTC)
        dt_local = dt_utc.astimezone(local_tz)
        earned_date_local = dt_local.date().isoformat()
        earned_month_local = dt_local.strftime("%Y-%m")
        earned_year_local = dt_local.year
        earned_hour_local = dt_local.hour
        earned_weekday_local = WEEKDAY_NAMES[dt_local.weekday()]

    progressed_ms = datetime_to_ms(getattr(trophy, "progressed_date_time", None))
    rarity_name = _enum_name(getattr(trophy, "trophy_rarity", None), "") or None
    earn_rate_raw = getattr(trophy, "trophy_earn_rate", None)
    try:
        earn_rate = float(earn_rate_raw) if earn_rate_raw is not None else None
    except (TypeError, ValueError):
        earn_rate = None

    return TrophyDetailRecord(
        np_communication_id=game.np_communication_id,
        title_name=game.title_name,
        platform=game.platform,
        trophy_id=int(getattr(trophy, "trophy_id", 0) or 0),
        trophy_group_id=str(getattr(trophy, "trophy_group_id", "default") or "default"),
        trophy_name=sanitize_label(getattr(trophy, "trophy_name", "Unknown Trophy"), max_length=256),
        trophy_detail=getattr(trophy, "trophy_detail", None),
        trophy_type=raw_type,
        trophy_points=TROPHY_POINTS_BY_TYPE[raw_type],
        trophy_hidden=bool(getattr(trophy, "trophy_hidden", False)),
        earned=earned,
        earned_at_ms=earned_at_ms if earned_at_ms > 0 else None,
        earned_date_local=earned_date_local,
        earned_month_local=earned_month_local,
        earned_year_local=earned_year_local,
        earned_hour_local=earned_hour_local,
        earned_weekday_local=earned_weekday_local,
        progressed_at_ms=progressed_ms if progressed_ms > 0 else None,
        progress=getattr(trophy, "progress", None),
        progress_rate=getattr(trophy, "progress_rate", None),
        progress_target_value=getattr(trophy, "trophy_progress_target_value", None),
        trophy_rarity=rarity_name,
        trophy_earn_rate=earn_rate,
        rarity_bucket=classify_rarity_bucket(earn_rate, rarity_name),
        trophy_icon_url=getattr(trophy, "trophy_icon_url", None),
        trophy_reward_name=getattr(trophy, "trophy_reward_name", None),
        trophy_reward_img_url=getattr(trophy, "trophy_reward_img_url", None),
        trophy_set_version=getattr(trophy, "trophy_set_version", None) or game.trophy_set_version,
    )


def _fetch_game_details_chunk(
    client: object,
    candidates: list[GameTrophyRecord],
    *,
    backlog_count: int,
    chunk_games_limit: int,
    max_http_calls_per_run: int,
    api_calls_so_far: int,
    sleep_fn: Callable[[float], None],
    sleep_detail: float,
    local_tz: ZoneInfo,
    synced_at_iso: str,
    snapshot: AccountSnapshot,
) -> int:
    """Fetch individual trophies & DLC groups up to safe chunk & HTTP call budgets."""
    fetched_count = 0
    calls = api_calls_so_far

    for game in candidates:
        if fetched_count >= chunk_games_limit:
            break
        est_cost = estimate_game_detail_calls(game)
        if calls + est_cost > max_http_calls_per_run:
            logger.info(
                "HTTP budget ceiling reached (%d + %d > %d); deferring remaining titles to next chunk.",
                calls,
                est_cost,
                max_http_calls_per_run,
            )
            break

        try:
            platform_arg = game.raw_platform if game.raw_platform is not None else game.platform
            trophies_iter = client.trophies(  # type: ignore[attr-defined]
                game.np_communication_id,
                platform_arg,
                include_progress=True,
                trophy_group_id="all",
                page_size=200,
            )
            raw_trophies = list(trophies_iter)
            calls += 2 * max(1, (len(raw_trophies) + 199) // 200)
            _pause(sleep_fn, sleep_detail)

            for tr in raw_trophies:
                snapshot.trophy_details.append(
                    _build_trophy_detail(tr, game=game, local_tz=local_tz)
                )

            groups_synced = not game.has_trophy_groups
            if game.has_trophy_groups:
                summary_groups = client.trophy_groups_summary(  # type: ignore[attr-defined]
                    game.np_communication_id,
                    platform_arg,
                    include_progress=True,
                )
                calls += 2
                _pause(sleep_fn, sleep_detail)

                for grp in getattr(summary_groups, "trophy_groups", []) or []:
                    earned_g = getattr(grp, "earned_trophies", None)
                    defined_g = getattr(grp, "defined_trophies", None)
                    grp_upd = getattr(grp, "last_updated_datetime", None) or getattr(
                        grp, "last_updated_date_time", None
                    )
                    grp_upd_ms = datetime_to_ms(grp_upd)
                    snapshot.trophy_groups.append(
                        TrophyGroupRecord(
                            np_communication_id=game.np_communication_id,
                            title_name=game.title_name,
                            platform=game.platform,
                            trophy_group_id=str(
                                getattr(grp, "trophy_group_id", "default") or "default"
                            ),
                            trophy_group_name=getattr(grp, "trophy_group_name", None),
                            trophy_group_detail=getattr(grp, "trophy_group_detail", None),
                            trophy_group_icon_url=getattr(grp, "trophy_group_icon_url", None),
                            progress_pct=float(getattr(grp, "progress", 0) or 0),
                            earned_bronze=int(getattr(earned_g, "bronze", 0) or 0)
                            if earned_g
                            else 0,
                            earned_silver=int(getattr(earned_g, "silver", 0) or 0)
                            if earned_g
                            else 0,
                            earned_gold=int(getattr(earned_g, "gold", 0) or 0) if earned_g else 0,
                            earned_platinum=int(getattr(earned_g, "platinum", 0) or 0)
                            if earned_g
                            else 0,
                            defined_bronze=int(getattr(defined_g, "bronze", 0) or 0)
                            if defined_g
                            else 0,
                            defined_silver=int(getattr(defined_g, "silver", 0) or 0)
                            if defined_g
                            else 0,
                            defined_gold=int(getattr(defined_g, "gold", 0) or 0)
                            if defined_g
                            else 0,
                            defined_platinum=int(getattr(defined_g, "platinum", 0) or 0)
                            if defined_g
                            else 0,
                            last_updated_ms=grp_upd_ms if grp_upd_ms > 0 else None,
                        )
                    )
                groups_synced = True

            snapshot.synced_game_states.append(
                TrophySyncStateRecord(
                    np_communication_id=game.np_communication_id,
                    platform=game.platform,
                    title_name=game.title_name,
                    trophy_set_version=game.trophy_set_version,
                    last_updated_ms=game.last_updated_ms,
                    earned_total=game.earned_total,
                    defined_total=game.defined_total,
                    has_trophy_groups=game.has_trophy_groups,
                    trophy_count_synced=len(raw_trophies),
                    groups_synced=groups_synced,
                    detail_synced_at_iso=synced_at_iso,
                )
            )
            fetched_count += 1
        except Exception as exc:
            if is_rate_limit_error(exc):
                logger.warning("Sony rate limit hit during detail sync; halting further chunks safely.")
                snapshot.rate_limited = True
                snapshot.sync_errors["rate_limit"] = 1
                break
            logger.warning(
                "Skipping detailed trophies for %s (%s): %s",
                game.title_name,
                game.np_communication_id,
                redact_secrets(str(exc)),
            )
            snapshot.sync_errors["trophy_details"] = (
                snapshot.sync_errors.get("trophy_details", 0) + 1
            )

    snapshot.detail_games_fetched = fetched_count
    snapshot.detail_games_pending = max(0, backlog_count - fetched_count)
    return calls


def fetch_snapshot(
    token: str,
    *,
    timezone_name: str = "Asia/Kolkata",
    existing_states: dict[tuple[str, str], TrophySyncStateRecord] | None = None,
    fetch_details: bool = True,
    chunk_games_limit: int = 8,
    max_http_calls_per_run: int = 35,
    stale_refresh_days: int = 90,
    client_factory: Callable[[str], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    sleep_seconds: float = API_SLEEP_LIGHT,
    sleep_detail_seconds: float = API_SLEEP_DETAIL,
    now_provider: Callable[[], datetime] | None = None,
) -> AccountSnapshot:
    """Fetch a normalized PSN snapshot plus a budget-capped chunk of trophy timelines."""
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
            snapshot.online_id = profile_obj.get("onlineId") or None
            snapshot.about_me = profile_obj.get("aboutMe") or None
            avatars = profile_obj.get("avatarUrls") or []
            if isinstance(avatars, list) and avatars and isinstance(avatars[0], dict):
                snapshot.avatar_url = avatars[0].get("avatarUrl")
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

        # 4. Game trophy library & completion/platform/unearned breakdowns
        logger.info("Fetching trophy titles...")
        trophy_titles = list(client.trophy_titles(page_size=50))
        api_calls += max(1, (len(trophy_titles) + 49) // 50)
        _pause(sleep_fn, sleep_seconds)

        progress_sum = 0.0
        unearned_sum = 0
        plat_counts: dict[str, int] = {}
        comp_buckets = {"80_100": 0, "60_80": 0, "40_60": 0, "20_40": 0, "0_20": 0}

        for tt in trophy_titles:
            title_name = sanitize_label(getattr(tt, "title_name", None))
            np_id = sanitize_label(getattr(tt, "np_communication_id", None))
            platform, raw_plat, plat_bucket = _normalize_title_platform(
                getattr(tt, "title_platform", None)
            )
            prog = float(getattr(tt, "progress", 0) or 0)
            progress_sum += prog
            plat_counts[plat_bucket] = plat_counts.get(plat_bucket, 0) + 1
            comp_buckets[_completion_bucket(prog)] += 1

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

            rec = GameTrophyRecord(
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
                title_icon_url=getattr(tt, "title_icon_url", None),
                title_detail=getattr(tt, "title_detail", None),
                has_trophy_groups=bool(getattr(tt, "has_trophy_groups", False)),
                hidden_flag=bool(getattr(tt, "hidden_flag", False)),
                trophy_set_version=getattr(tt, "trophy_set_version", None),
                np_service_name=getattr(tt, "np_service_name", None),
                raw_platform=raw_plat,
            )
            unearned_sum += max(0, rec.defined_total - rec.earned_total)
            snapshot.trophy_games.append(rec)

        snapshot.unearned_trophies_total = unearned_sum
        snapshot.platform_game_counts = plat_counts
        snapshot.completion_buckets = comp_buckets
        if trophy_titles:
            snapshot.library_completion_rate_pct = round(progress_sum / len(trophy_titles), 2)

        # 5. Playtime & session velocity
        logger.info("Fetching title play statistics...")
        try:
            titles = list(client.title_stats(page_size=200))
            api_calls += max(1, (len(titles) + 199) // 200)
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
                        image_url=getattr(title, "image_url", None),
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

        snapshot.sync_errors = sync_errors

        # 6. Incremental chunked trophy timestamps, rarity, and DLC groups
        if fetch_details and chunk_games_limit > 0 and snapshot.trophy_games:
            candidates, backlog_count = select_games_for_detail_sync(
                snapshot.trophy_games,
                existing_states,
                now_utc=now_utc,
                stale_refresh_days=stale_refresh_days,
            )
            if candidates:
                api_calls = _fetch_game_details_chunk(
                    client,
                    candidates,
                    backlog_count=backlog_count,
                    chunk_games_limit=chunk_games_limit,
                    max_http_calls_per_run=max_http_calls_per_run,
                    api_calls_so_far=api_calls,
                    sleep_fn=sleep_fn,
                    sleep_detail=sleep_detail_seconds,
                    local_tz=local_tz,
                    synced_at_iso=synced_at_iso,
                    snapshot=snapshot,
                )

        snapshot.api_calls_used = api_calls
        snapshot.sync_duration_seconds = round(time.monotonic() - start_mono, 2)
        logger.info(
            "PSN sync complete: %d titles, %d detail trophies (%d games synced, %d pending) in %.2fs (~%d HTTP calls).",
            len(snapshot.trophy_games),
            len(snapshot.trophy_details),
            snapshot.detail_games_fetched,
            snapshot.detail_games_pending,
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
        snapshot.rate_limited = is_rate_limit_error(exc)
        snapshot.error_message = clean_err
        return snapshot
