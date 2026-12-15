"""Idempotent Google BigQuery warehouse sink for PSN daily, trophy, and DLC snapshots."""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from ..config import Settings
from ..models import (
    AccountSnapshot,
    GamePlaytimeRecord,
    GameTrophyRecord,
    TrophyDetailRecord,
    TrophyGroupRecord,
    TrophySyncStateRecord,
)

logger = logging.getLogger(__name__)

_IDENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")

ACCOUNT_COLUMNS = (
    ("snapshot_date", "DATE", "REQUIRED"),
    ("synced_at", "TIMESTAMP", "REQUIRED"),
    ("online_id", "STRING", "NULLABLE"),
    ("about_me", "STRING", "NULLABLE"),
    ("trophy_level", "INT64", "NULLABLE"),
    ("trophy_progress_pct", "INT64", "NULLABLE"),
    ("trophy_tier", "INT64", "NULLABLE"),
    ("bronze_trophies", "INT64", "NULLABLE"),
    ("silver_trophies", "INT64", "NULLABLE"),
    ("gold_trophies", "INT64", "NULLABLE"),
    ("platinum_trophies", "INT64", "NULLABLE"),
    ("total_trophies", "INT64", "NULLABLE"),
    ("unearned_trophies_total", "INT64", "NULLABLE"),
    ("trophy_points_total", "INT64", "NULLABLE"),
    ("is_plus", "BOOL", "NULLABLE"),
    ("registered_devices_count", "INT64", "NULLABLE"),
    ("devices_json", "STRING", "NULLABLE"),
    ("friends_count", "INT64", "NULLABLE"),
    ("friends_online_count", "INT64", "NULLABLE"),
    ("friend_requests_pending", "INT64", "NULLABLE"),
    ("games_total", "INT64", "NULLABLE"),
    ("games_completed", "INT64", "NULLABLE"),
    ("games_in_progress", "INT64", "NULLABLE"),
    ("games_unplayed", "INT64", "NULLABLE"),
    ("games_ps5", "INT64", "NULLABLE"),
    ("games_ps4", "INT64", "NULLABLE"),
    ("games_ps3", "INT64", "NULLABLE"),
    ("games_psvita", "INT64", "NULLABLE"),
    ("games_multiplatform", "INT64", "NULLABLE"),
    ("completion_bucket_0_20", "INT64", "NULLABLE"),
    ("completion_bucket_20_40", "INT64", "NULLABLE"),
    ("completion_bucket_40_60", "INT64", "NULLABLE"),
    ("completion_bucket_60_80", "INT64", "NULLABLE"),
    ("completion_bucket_80_100", "INT64", "NULLABLE"),
    ("library_completion_rate_pct", "FLOAT64", "NULLABLE"),
    ("total_playtime_hours", "FLOAT64", "NULLABLE"),
    ("ps5_playtime_hours", "FLOAT64", "NULLABLE"),
    ("ps4_playtime_hours", "FLOAT64", "NULLABLE"),
    ("other_playtime_hours", "FLOAT64", "NULLABLE"),
    ("games_played_last_30d", "INT64", "NULLABLE"),
    ("detail_games_fetched", "INT64", "NULLABLE"),
    ("detail_games_pending", "INT64", "NULLABLE"),
    ("rate_limited", "BOOL", "NULLABLE"),
    ("sync_duration_seconds", "FLOAT64", "NULLABLE"),
    ("api_calls_used", "INT64", "NULLABLE"),
    ("sync_errors_count", "INT64", "NULLABLE"),
)

GAME_COLUMNS = (
    ("snapshot_date", "DATE", "REQUIRED"),
    ("game_key", "STRING", "REQUIRED"),
    ("title_name", "STRING", "REQUIRED"),
    ("np_communication_id", "STRING", "NULLABLE"),
    ("product_title_id", "STRING", "NULLABLE"),
    ("platform", "STRING", "NULLABLE"),
    ("trophy_progress_pct", "FLOAT64", "NULLABLE"),
    ("game_rank_grade", "STRING", "NULLABLE"),
    ("earned_bronze", "INT64", "NULLABLE"),
    ("earned_silver", "INT64", "NULLABLE"),
    ("earned_gold", "INT64", "NULLABLE"),
    ("earned_platinum", "INT64", "NULLABLE"),
    ("defined_bronze", "INT64", "NULLABLE"),
    ("defined_silver", "INT64", "NULLABLE"),
    ("defined_gold", "INT64", "NULLABLE"),
    ("defined_platinum", "INT64", "NULLABLE"),
    ("unearned_trophies", "INT64", "NULLABLE"),
    ("has_trophy_groups", "BOOL", "NULLABLE"),
    ("hidden_flag", "BOOL", "NULLABLE"),
    ("trophy_set_version", "STRING", "NULLABLE"),
    ("title_icon_url", "STRING", "NULLABLE"),
    ("play_time_minutes", "FLOAT64", "NULLABLE"),
    ("play_count", "INT64", "NULLABLE"),
    ("avg_session_minutes", "FLOAT64", "NULLABLE"),
    ("first_played_at", "TIMESTAMP", "NULLABLE"),
    ("last_played_at", "TIMESTAMP", "NULLABLE"),
    ("trophy_last_updated_at", "TIMESTAMP", "NULLABLE"),
    ("played_last_30d", "BOOL", "NULLABLE"),
    ("synced_at", "TIMESTAMP", "REQUIRED"),
)

TROPHY_COLUMNS = (
    ("np_communication_id", "STRING", "REQUIRED"),
    ("platform", "STRING", "REQUIRED"),
    ("trophy_id", "INT64", "REQUIRED"),
    ("trophy_group_id", "STRING", "REQUIRED"),
    ("title_name", "STRING", "REQUIRED"),
    ("trophy_name", "STRING", "REQUIRED"),
    ("trophy_detail", "STRING", "NULLABLE"),
    ("trophy_type", "STRING", "REQUIRED"),
    ("trophy_points", "INT64", "REQUIRED"),
    ("trophy_hidden", "BOOL", "NULLABLE"),
    ("earned", "BOOL", "REQUIRED"),
    ("earned_at", "TIMESTAMP", "NULLABLE"),
    ("earned_date_local", "DATE", "NULLABLE"),
    ("earned_month_local", "STRING", "NULLABLE"),
    ("earned_year_local", "INT64", "NULLABLE"),
    ("earned_hour_local", "INT64", "NULLABLE"),
    ("earned_weekday_local", "STRING", "NULLABLE"),
    ("progressed_at", "TIMESTAMP", "NULLABLE"),
    ("progress", "INT64", "NULLABLE"),
    ("progress_rate", "INT64", "NULLABLE"),
    ("progress_target_value", "INT64", "NULLABLE"),
    ("trophy_rarity", "STRING", "NULLABLE"),
    ("trophy_earn_rate", "FLOAT64", "NULLABLE"),
    ("rarity_bucket", "STRING", "NULLABLE"),
    ("trophy_icon_url", "STRING", "NULLABLE"),
    ("trophy_reward_name", "STRING", "NULLABLE"),
    ("trophy_reward_img_url", "STRING", "NULLABLE"),
    ("trophy_set_version", "STRING", "NULLABLE"),
    ("synced_at", "TIMESTAMP", "REQUIRED"),
)

GROUP_COLUMNS = (
    ("np_communication_id", "STRING", "REQUIRED"),
    ("platform", "STRING", "REQUIRED"),
    ("trophy_group_id", "STRING", "REQUIRED"),
    ("title_name", "STRING", "REQUIRED"),
    ("trophy_group_name", "STRING", "NULLABLE"),
    ("trophy_group_detail", "STRING", "NULLABLE"),
    ("trophy_group_icon_url", "STRING", "NULLABLE"),
    ("progress_pct", "FLOAT64", "NULLABLE"),
    ("earned_bronze", "INT64", "NULLABLE"),
    ("earned_silver", "INT64", "NULLABLE"),
    ("earned_gold", "INT64", "NULLABLE"),
    ("earned_platinum", "INT64", "NULLABLE"),
    ("defined_bronze", "INT64", "NULLABLE"),
    ("defined_silver", "INT64", "NULLABLE"),
    ("defined_gold", "INT64", "NULLABLE"),
    ("defined_platinum", "INT64", "NULLABLE"),
    ("last_updated_at", "TIMESTAMP", "NULLABLE"),
    ("synced_at", "TIMESTAMP", "REQUIRED"),
)

STATE_COLUMNS = (
    ("np_communication_id", "STRING", "REQUIRED"),
    ("platform", "STRING", "REQUIRED"),
    ("title_name", "STRING", "REQUIRED"),
    ("trophy_set_version", "STRING", "NULLABLE"),
    ("last_updated_ms", "INT64", "NULLABLE"),
    ("earned_total", "INT64", "REQUIRED"),
    ("defined_total", "INT64", "REQUIRED"),
    ("has_trophy_groups", "BOOL", "REQUIRED"),
    ("trophy_count_synced", "INT64", "REQUIRED"),
    ("groups_synced", "BOOL", "REQUIRED"),
    ("detail_synced_at", "TIMESTAMP", "REQUIRED"),
)


def _validate_identifier(value: str, label: str) -> str:
    if not _IDENT_RE.match(value):
        raise ValueError(f"Invalid BigQuery {label}: {value!r}")
    return value


def _ms_to_iso(ms: int | None) -> str | None:
    if ms is None or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC).isoformat()


def _norm_title(name: str) -> str:
    slug = _SLUG_RE.sub("", name.lower())
    return slug or name.lower().strip()


def _slug_title(name: str) -> str:
    slug = _SLUG_RE.sub("-", name.lower()).strip("-")
    return slug[:64] if slug else "unknown"


def _compute_game_rank(progress_pct: float | None, earned_platinum: int) -> str | None:
    if progress_pct is None:
        return None
    if earned_platinum > 0 or progress_pct >= 100.0:
        return "S"
    if progress_pct >= 80.0:
        return "A"
    if progress_pct >= 60.0:
        return "B"
    if progress_pct >= 40.0:
        return "C"
    if progress_pct >= 20.0:
        return "D"
    if progress_pct > 0.0:
        return "E"
    return "F"


def build_account_row(snapshot: AccountSnapshot) -> dict[str, Any]:
    """Serialize account summary fields into a psn_account_daily row."""
    devices_payload = json.dumps(
        [
            {"model": d.model, "activated_at": _ms_to_iso(d.activation_timestamp_ms)}
            for d in snapshot.devices
        ]
    )
    return {
        "snapshot_date": snapshot.snapshot_date,
        "synced_at": snapshot.synced_at_iso,
        "online_id": snapshot.online_id,
        "about_me": snapshot.about_me,
        "trophy_level": snapshot.trophy_level,
        "trophy_progress_pct": snapshot.trophy_progress_pct,
        "trophy_tier": snapshot.trophy_tier,
        "bronze_trophies": snapshot.bronze if snapshot.has_trophies else None,
        "silver_trophies": snapshot.silver if snapshot.has_trophies else None,
        "gold_trophies": snapshot.gold if snapshot.has_trophies else None,
        "platinum_trophies": snapshot.platinum if snapshot.has_trophies else None,
        "total_trophies": snapshot.total_trophies if snapshot.has_trophies else None,
        "unearned_trophies_total": snapshot.unearned_trophies_total,
        "trophy_points_total": snapshot.trophy_points_total if snapshot.has_trophies else None,
        "is_plus": snapshot.is_plus,
        "registered_devices_count": len(snapshot.devices) if snapshot.devices_fetched else None,
        "devices_json": devices_payload if snapshot.devices_fetched else None,
        "friends_count": snapshot.friends_count,
        "friends_online_count": snapshot.friends_online_count
        if snapshot.friends_count is not None
        else None,
        "friend_requests_pending": snapshot.friend_requests_pending,
        "games_total": len(snapshot.trophy_games),
        "games_completed": snapshot.games_completed,
        "games_in_progress": snapshot.games_in_progress,
        "games_unplayed": snapshot.games_unplayed,
        "games_ps5": snapshot.platform_game_counts.get("PS5", 0),
        "games_ps4": snapshot.platform_game_counts.get("PS4", 0),
        "games_ps3": snapshot.platform_game_counts.get("PS3", 0),
        "games_psvita": snapshot.platform_game_counts.get("PS_VITA", 0),
        "games_multiplatform": snapshot.platform_game_counts.get("MULTI", 0),
        "completion_bucket_0_20": snapshot.completion_buckets.get("0_20", 0),
        "completion_bucket_20_40": snapshot.completion_buckets.get("20_40", 0),
        "completion_bucket_40_60": snapshot.completion_buckets.get("40_60", 0),
        "completion_bucket_60_80": snapshot.completion_buckets.get("60_80", 0),
        "completion_bucket_80_100": snapshot.completion_buckets.get("80_100", 0),
        "library_completion_rate_pct": snapshot.library_completion_rate_pct,
        "total_playtime_hours": snapshot.total_playtime_hours,
        "ps5_playtime_hours": snapshot.platform_playtime_hours.get("PS5", 0.0)
        if snapshot.total_playtime_hours is not None
        else None,
        "ps4_playtime_hours": snapshot.platform_playtime_hours.get("PS4", 0.0)
        if snapshot.total_playtime_hours is not None
        else None,
        "other_playtime_hours": snapshot.platform_playtime_hours.get("OTHER", 0.0)
        if snapshot.total_playtime_hours is not None
        else None,
        "games_played_last_30d": snapshot.games_played_last_30d
        if snapshot.total_playtime_hours is not None
        else None,
        "detail_games_fetched": snapshot.detail_games_fetched,
        "detail_games_pending": snapshot.detail_games_pending,
        "rate_limited": snapshot.rate_limited,
        "sync_duration_seconds": snapshot.sync_duration_seconds,
        "api_calls_used": snapshot.api_calls_used,
        "sync_errors_count": sum(snapshot.sync_errors.values()),
    }


def merge_game_records(
    trophy_games: list[GameTrophyRecord],
    playtime_games: list[GamePlaytimeRecord],
    *,
    snapshot_date: str,
    synced_at_iso: str,
) -> list[dict[str, Any]]:
    """Join trophy and playtime records by title into unique daily BigQuery rows."""
    trophy_counts = Counter(_norm_title(g.title_name) for g in trophy_games)
    playtime_counts = Counter(_norm_title(g.title_name) for g in playtime_games)

    trophy_by_pair: dict[tuple[str, str], GameTrophyRecord] = {}
    trophy_unique: dict[str, GameTrophyRecord] = {}
    for tg in trophy_games:
        norm = _norm_title(tg.title_name)
        trophy_by_pair[(norm, tg.platform.upper())] = tg
        if trophy_counts[norm] == 1:
            trophy_unique[norm] = tg

    matched_trophies: set[int] = set()
    used_keys: set[str] = set()
    rows: list[dict[str, Any]] = []

    def next_unique_key(base_key: str, suffix_id: str) -> str:
        candidate = base_key
        if candidate in used_keys and suffix_id and suffix_id != "unknown":
            candidate = f"{base_key}:{suffix_id}"
        idx = 2
        while candidate in used_keys:
            candidate = f"{base_key}:{idx}"
            idx += 1
        used_keys.add(candidate)
        return candidate

    def build_row(
        tg: GameTrophyRecord | None,
        pg: GamePlaytimeRecord | None,
    ) -> dict[str, Any]:
        title_name = (pg.title_name if pg else None) or (tg.title_name if tg else "unknown")
        platform = (
            pg.platform
            if pg and pg.platform not in {"", "unknown"}
            else (tg.platform if tg else "unknown")
        )
        suffix = (
            (pg.title_id if pg and pg.title_id != "unknown" else "")
            or (tg.np_communication_id if tg and tg.np_communication_id != "unknown" else "")
        )
        game_key = next_unique_key(f"{platform.lower()}:{_slug_title(title_name)}", suffix)

        unearned = max(0, tg.defined_total - tg.earned_total) if tg else None
        rank_grade = _compute_game_rank(tg.progress_pct, tg.earned_platinum) if tg else None
        icon_url = (tg.title_icon_url if tg else None) or (pg.image_url if pg else None)

        return {
            "snapshot_date": snapshot_date,
            "game_key": game_key,
            "title_name": title_name,
            "np_communication_id": tg.np_communication_id if tg else None,
            "product_title_id": pg.title_id if pg else None,
            "platform": platform,
            "trophy_progress_pct": tg.progress_pct if tg else None,
            "game_rank_grade": rank_grade,
            "earned_bronze": tg.earned_bronze if tg else None,
            "earned_silver": tg.earned_silver if tg else None,
            "earned_gold": tg.earned_gold if tg else None,
            "earned_platinum": tg.earned_platinum if tg else None,
            "defined_bronze": tg.defined_bronze if tg else None,
            "defined_silver": tg.defined_silver if tg else None,
            "defined_gold": tg.defined_gold if tg else None,
            "defined_platinum": tg.defined_platinum if tg else None,
            "unearned_trophies": unearned,
            "has_trophy_groups": tg.has_trophy_groups if tg else None,
            "hidden_flag": tg.hidden_flag if tg else None,
            "trophy_set_version": tg.trophy_set_version if tg else None,
            "title_icon_url": icon_url,
            "play_time_minutes": pg.play_time_minutes if pg else None,
            "play_count": pg.play_count if pg else None,
            "avg_session_minutes": pg.avg_session_minutes if pg else None,
            "first_played_at": _ms_to_iso(pg.first_played_ms) if pg else None,
            "last_played_at": _ms_to_iso(pg.last_played_ms) if pg else None,
            "trophy_last_updated_at": _ms_to_iso(tg.last_updated_ms) if tg else None,
            "played_last_30d": pg.played_last_30d if pg else None,
            "synced_at": synced_at_iso,
        }

    for pg in playtime_games:
        norm = _norm_title(pg.title_name)
        matched_tg = trophy_by_pair.get((norm, pg.platform.upper()))
        if matched_tg is None and trophy_counts[norm] == 1 and playtime_counts[norm] == 1:
            matched_tg = trophy_unique.get(norm)
        if matched_tg is not None and id(matched_tg) not in matched_trophies:
            matched_trophies.add(id(matched_tg))
        else:
            matched_tg = None
        rows.append(build_row(matched_tg, pg))

    for tg in trophy_games:
        if id(tg) not in matched_trophies:
            rows.append(build_row(tg, None))

    return rows


def build_trophy_rows(
    details: list[TrophyDetailRecord],
    *,
    synced_at_iso: str,
) -> list[dict[str, Any]]:
    """Serialize individual TrophyDetailRecords into BigQuery psn_trophies rows."""
    seen: set[tuple[str, str, int]] = set()
    rows: list[dict[str, Any]] = []
    for t in details:
        key = (t.np_communication_id, t.platform, t.trophy_id)
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "np_communication_id": t.np_communication_id,
                "platform": t.platform,
                "trophy_id": t.trophy_id,
                "trophy_group_id": t.trophy_group_id,
                "title_name": t.title_name,
                "trophy_name": t.trophy_name,
                "trophy_detail": t.trophy_detail,
                "trophy_type": t.trophy_type,
                "trophy_points": t.trophy_points,
                "trophy_hidden": t.trophy_hidden,
                "earned": t.earned,
                "earned_at": _ms_to_iso(t.earned_at_ms),
                "earned_date_local": t.earned_date_local,
                "earned_month_local": t.earned_month_local,
                "earned_year_local": t.earned_year_local,
                "earned_hour_local": t.earned_hour_local,
                "earned_weekday_local": t.earned_weekday_local,
                "progressed_at": _ms_to_iso(t.progressed_at_ms),
                "progress": t.progress,
                "progress_rate": t.progress_rate,
                "progress_target_value": t.progress_target_value,
                "trophy_rarity": t.trophy_rarity,
                "trophy_earn_rate": t.trophy_earn_rate,
                "rarity_bucket": t.rarity_bucket,
                "trophy_icon_url": t.trophy_icon_url,
                "trophy_reward_name": t.trophy_reward_name,
                "trophy_reward_img_url": t.trophy_reward_img_url,
                "trophy_set_version": t.trophy_set_version,
                "synced_at": synced_at_iso,
            }
        )
    return rows


def build_group_rows(
    groups: list[TrophyGroupRecord],
    *,
    synced_at_iso: str,
) -> list[dict[str, Any]]:
    """Serialize TrophyGroupRecords into BigQuery psn_trophy_groups rows."""
    seen: set[tuple[str, str, str]] = set()
    rows: list[dict[str, Any]] = []
    for g in groups:
        key = (g.np_communication_id, g.platform, g.trophy_group_id)
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "np_communication_id": g.np_communication_id,
                "platform": g.platform,
                "trophy_group_id": g.trophy_group_id,
                "title_name": g.title_name,
                "trophy_group_name": g.trophy_group_name,
                "trophy_group_detail": g.trophy_group_detail,
                "trophy_group_icon_url": g.trophy_group_icon_url,
                "progress_pct": g.progress_pct,
                "earned_bronze": g.earned_bronze,
                "earned_silver": g.earned_silver,
                "earned_gold": g.earned_gold,
                "earned_platinum": g.earned_platinum,
                "defined_bronze": g.defined_bronze,
                "defined_silver": g.defined_silver,
                "defined_gold": g.defined_gold,
                "defined_platinum": g.defined_platinum,
                "last_updated_at": _ms_to_iso(g.last_updated_ms),
                "synced_at": synced_at_iso,
            }
        )
    return rows


def build_state_rows(states: list[TrophySyncStateRecord]) -> list[dict[str, Any]]:
    """Serialize TrophySyncStateRecords into BigQuery psn_trophy_sync_state rows."""
    return [
        {
            "np_communication_id": s.np_communication_id,
            "platform": s.platform,
            "title_name": s.title_name,
            "trophy_set_version": s.trophy_set_version,
            "last_updated_ms": s.last_updated_ms,
            "earned_total": s.earned_total,
            "defined_total": s.defined_total,
            "has_trophy_groups": s.has_trophy_groups,
            "trophy_count_synced": s.trophy_count_synced,
            "groups_synced": s.groups_synced,
            "detail_synced_at": s.detail_synced_at_iso,
        }
        for s in states
    ]


def build_merge_sql(
    target_table_id: str,
    stage_table_id: str,
    columns: tuple[tuple[str, str, str], ...],
    key_columns: tuple[str, ...],
) -> str:
    """Build deterministic BigQuery MERGE DML across staging and target tables."""
    col_names = [name for name, _, _ in columns]
    non_keys = [name for name in col_names if name not in key_columns]
    on_clause = " AND ".join(f"T.{col} = S.{col}" for col in key_columns)
    update_clause = ", ".join(f"T.{col} = S.{col}" for col in non_keys)
    insert_cols = ", ".join(col_names)
    insert_vals = ", ".join(f"S.{col}" for col in col_names)
    return (
        f"MERGE `{target_table_id}` T "
        f"USING `{stage_table_id}` S "
        f"ON {on_clause} "
        f"WHEN MATCHED THEN UPDATE SET {update_clause} "
        f"WHEN NOT MATCHED THEN INSERT ({insert_cols}) VALUES ({insert_vals})"
    )


def _ensure_table_with_schema(
    client: Any,
    bigquery: Any,
    *,
    target_id: str,
    schema: list[Any],
    partition_field: str | None,
    clustering_fields: list[str] | None,
) -> None:
    """Create table if absent or safely append newly introduced nullable columns."""
    table = bigquery.Table(target_id, schema=schema)
    if partition_field:
        table.time_partitioning = bigquery.TimePartitioning(
            type_=bigquery.TimePartitioningType.DAY,
            field=partition_field,
        )
    if clustering_fields:
        table.clustering_fields = clustering_fields
    client.create_table(table, exists_ok=True)

    get_table = getattr(client, "get_table", None)
    update_table = getattr(client, "update_table", None)
    if callable(get_table) and callable(update_table):
        existing = get_table(target_id)
        existing_names = {f.name for f in existing.schema}
        missing = [f for f in schema if f.name not in existing_names]
        if missing:
            existing.schema = list(existing.schema) + missing
            update_table(existing, ["schema"])
            logger.info("Evolved BigQuery table %s with %d new columns.", target_id, len(missing))


def _merge_via_staging(
    client: Any,
    *,
    project: str,
    dataset: str,
    table_name: str,
    location: str,
    columns: tuple[tuple[str, str, str], ...],
    key_columns: tuple[str, ...],
    partition_field: str | None,
    clustering_fields: list[str] | None,
    rows: list[dict[str, Any]],
) -> int:
    from google.cloud import bigquery

    if not rows:
        return 0

    schema = [bigquery.SchemaField(name, dtype, mode=mode) for name, dtype, mode in columns]
    target_id = f"{project}.{dataset}.{table_name}"
    _ensure_table_with_schema(
        client,
        bigquery,
        target_id=target_id,
        schema=schema,
        partition_field=partition_field,
        clustering_fields=clustering_fields,
    )

    stage_id = f"{project}.{dataset}._stage_{table_name}_{uuid.uuid4().hex[:12]}"
    stage_table = bigquery.Table(stage_id, schema=schema)
    stage_table.expires = datetime.now(UTC) + timedelta(hours=1)
    client.create_table(stage_table)

    try:
        load_cfg = bigquery.LoadJobConfig(
            schema=schema,
            write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
        )
        load_job = client.load_table_from_json(rows, stage_id, job_config=load_cfg, location=location)
        load_job.result()

        merge_sql = build_merge_sql(target_id, stage_id, columns, key_columns)
        query_job = client.query(merge_sql, location=location)
        query_job.result()
        return len(rows)
    finally:
        client.delete_table(stage_id, not_found_ok=True)


def load_sync_state(
    settings: Settings,
    *,
    client: Any | None = None,
) -> dict[tuple[str, str], TrophySyncStateRecord]:
    """Load persisted incremental sync state from BigQuery, returning empty map if absent."""
    if not settings.bigquery_enabled:
        return {}

    project = _validate_identifier(settings.bigquery_project, "project")
    dataset = _validate_identifier(settings.bigquery_dataset, "dataset")
    state_table = _validate_identifier(settings.bigquery_state_table, "state table")
    table_id = f"{project}.{dataset}.{state_table}"

    if client is None:
        from google.cloud import bigquery

        client = bigquery.Client(project=project, location=settings.bigquery_location)

    try:
        sql = (
            "SELECT np_communication_id, platform, title_name, trophy_set_version, "
            "last_updated_ms, earned_total, defined_total, has_trophy_groups, "
            "trophy_count_synced, groups_synced, detail_synced_at "
            f"FROM `{table_id}`"
        )
        rows = client.query(sql, location=settings.bigquery_location).result()
    except Exception as exc:
        if "not found" in str(exc).lower() or "404" in str(exc):
            logger.info("No existing %s table yet; starting clean initial backfill.", state_table)
            return {}
        raise

    states: dict[tuple[str, str], TrophySyncStateRecord] = {}
    for row in rows:
        synced_dt = row["detail_synced_at"]
        synced_iso = synced_dt.isoformat() if hasattr(synced_dt, "isoformat") else str(synced_dt)
        rec = TrophySyncStateRecord(
            np_communication_id=str(row["np_communication_id"]),
            platform=str(row["platform"]),
            title_name=str(row["title_name"]),
            trophy_set_version=row["trophy_set_version"],
            last_updated_ms=row["last_updated_ms"],
            earned_total=int(row["earned_total"]),
            defined_total=int(row["defined_total"]),
            has_trophy_groups=bool(row["has_trophy_groups"]),
            trophy_count_synced=int(row["trophy_count_synced"]),
            groups_synced=bool(row["groups_synced"]),
            detail_synced_at_iso=synced_iso,
        )
        states[(rec.np_communication_id, rec.platform)] = rec
    logger.info("Loaded %d cached title states from BigQuery.", len(states))
    return states


def sync_to_bigquery(
    snapshot: AccountSnapshot,
    settings: Settings,
    *,
    client: Any | None = None,
) -> dict[str, int]:
    """Ensure BigQuery tables exist and idempotently MERGE daily, trophy, DLC, and state rows."""
    project = _validate_identifier(settings.bigquery_project, "project")
    dataset = _validate_identifier(settings.bigquery_dataset, "dataset")
    acct_table = _validate_identifier(settings.bigquery_account_table, "account table")
    game_table = _validate_identifier(settings.bigquery_game_table, "game table")
    trophy_table = _validate_identifier(settings.bigquery_trophy_table, "trophy table")
    group_table = _validate_identifier(settings.bigquery_group_table, "group table")
    state_table = _validate_identifier(settings.bigquery_state_table, "state table")

    if client is None:
        from google.cloud import bigquery

        client = bigquery.Client(project=project, location=settings.bigquery_location)

    account_row = build_account_row(snapshot)
    game_rows = merge_game_records(
        snapshot.trophy_games,
        snapshot.playtime_games,
        snapshot_date=snapshot.snapshot_date,
        synced_at_iso=snapshot.synced_at_iso,
    )
    trophy_rows = build_trophy_rows(snapshot.trophy_details, synced_at_iso=snapshot.synced_at_iso)
    group_rows = build_group_rows(snapshot.trophy_groups, synced_at_iso=snapshot.synced_at_iso)
    state_rows = build_state_rows(snapshot.synced_game_states)

    acct_written = _merge_via_staging(
        client,
        project=project,
        dataset=dataset,
        table_name=acct_table,
        location=settings.bigquery_location,
        columns=ACCOUNT_COLUMNS,
        key_columns=("snapshot_date",),
        partition_field="snapshot_date",
        clustering_fields=None,
        rows=[account_row],
    )
    game_written = _merge_via_staging(
        client,
        project=project,
        dataset=dataset,
        table_name=game_table,
        location=settings.bigquery_location,
        columns=GAME_COLUMNS,
        key_columns=("snapshot_date", "game_key"),
        partition_field="snapshot_date",
        clustering_fields=["platform", "title_name"],
        rows=game_rows,
    )
    trophy_written = _merge_via_staging(
        client,
        project=project,
        dataset=dataset,
        table_name=trophy_table,
        location=settings.bigquery_location,
        columns=TROPHY_COLUMNS,
        key_columns=("np_communication_id", "platform", "trophy_id"),
        partition_field=None,
        clustering_fields=["np_communication_id", "earned", "trophy_type"],
        rows=trophy_rows,
    )
    group_written = _merge_via_staging(
        client,
        project=project,
        dataset=dataset,
        table_name=group_table,
        location=settings.bigquery_location,
        columns=GROUP_COLUMNS,
        key_columns=("np_communication_id", "platform", "trophy_group_id"),
        partition_field=None,
        clustering_fields=["np_communication_id"],
        rows=group_rows,
    )
    state_written = _merge_via_staging(
        client,
        project=project,
        dataset=dataset,
        table_name=state_table,
        location=settings.bigquery_location,
        columns=STATE_COLUMNS,
        key_columns=("np_communication_id", "platform"),
        partition_field=None,
        clustering_fields=None,
        rows=state_rows,
    )

    logger.info(
        "BigQuery sync complete (%s.%s): %d acct, %d games, %d trophies, %d DLC groups, %d states.",
        project,
        dataset,
        acct_written,
        game_written,
        trophy_written,
        group_written,
        state_written,
    )
    return {
        "account_rows": acct_written,
        "game_rows": game_written,
        "trophy_rows": trophy_written,
        "group_rows": group_written,
        "state_rows": state_written,
    }
