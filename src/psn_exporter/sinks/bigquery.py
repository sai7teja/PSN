"""Idempotent Google BigQuery warehouse sink for daily PSN snapshots."""

from __future__ import annotations

import logging
import re
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from ..config import Settings
from ..models import AccountSnapshot, GamePlaytimeRecord, GameTrophyRecord

logger = logging.getLogger(__name__)

_IDENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")

ACCOUNT_COLUMNS = (
    ("snapshot_date", "DATE", "REQUIRED"),
    ("synced_at", "TIMESTAMP", "REQUIRED"),
    ("trophy_level", "INT64", "NULLABLE"),
    ("trophy_progress_pct", "INT64", "NULLABLE"),
    ("trophy_tier", "INT64", "NULLABLE"),
    ("bronze_trophies", "INT64", "NULLABLE"),
    ("silver_trophies", "INT64", "NULLABLE"),
    ("gold_trophies", "INT64", "NULLABLE"),
    ("platinum_trophies", "INT64", "NULLABLE"),
    ("total_trophies", "INT64", "NULLABLE"),
    ("trophy_points_total", "INT64", "NULLABLE"),
    ("is_plus", "BOOL", "NULLABLE"),
    ("registered_devices_count", "INT64", "NULLABLE"),
    ("friends_count", "INT64", "NULLABLE"),
    ("friends_online_count", "INT64", "NULLABLE"),
    ("friend_requests_pending", "INT64", "NULLABLE"),
    ("games_total", "INT64", "NULLABLE"),
    ("games_completed", "INT64", "NULLABLE"),
    ("games_in_progress", "INT64", "NULLABLE"),
    ("games_unplayed", "INT64", "NULLABLE"),
    ("library_completion_rate_pct", "FLOAT64", "NULLABLE"),
    ("total_playtime_hours", "FLOAT64", "NULLABLE"),
    ("ps5_playtime_hours", "FLOAT64", "NULLABLE"),
    ("ps4_playtime_hours", "FLOAT64", "NULLABLE"),
    ("other_playtime_hours", "FLOAT64", "NULLABLE"),
    ("games_played_last_30d", "INT64", "NULLABLE"),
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
    ("earned_bronze", "INT64", "NULLABLE"),
    ("earned_silver", "INT64", "NULLABLE"),
    ("earned_gold", "INT64", "NULLABLE"),
    ("earned_platinum", "INT64", "NULLABLE"),
    ("defined_bronze", "INT64", "NULLABLE"),
    ("defined_silver", "INT64", "NULLABLE"),
    ("defined_gold", "INT64", "NULLABLE"),
    ("defined_platinum", "INT64", "NULLABLE"),
    ("play_time_minutes", "FLOAT64", "NULLABLE"),
    ("play_count", "INT64", "NULLABLE"),
    ("avg_session_minutes", "FLOAT64", "NULLABLE"),
    ("first_played_at", "TIMESTAMP", "NULLABLE"),
    ("last_played_at", "TIMESTAMP", "NULLABLE"),
    ("trophy_last_updated_at", "TIMESTAMP", "NULLABLE"),
    ("played_last_30d", "BOOL", "NULLABLE"),
    ("synced_at", "TIMESTAMP", "REQUIRED"),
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


def build_account_row(snapshot: AccountSnapshot) -> dict[str, Any]:
    """Serialize account summary fields into a psn_account_daily row."""
    return {
        "snapshot_date": snapshot.snapshot_date,
        "synced_at": snapshot.synced_at_iso,
        "trophy_level": snapshot.trophy_level,
        "trophy_progress_pct": snapshot.trophy_progress_pct,
        "trophy_tier": snapshot.trophy_tier,
        "bronze_trophies": snapshot.bronze if snapshot.has_trophies else None,
        "silver_trophies": snapshot.silver if snapshot.has_trophies else None,
        "gold_trophies": snapshot.gold if snapshot.has_trophies else None,
        "platinum_trophies": snapshot.platinum if snapshot.has_trophies else None,
        "total_trophies": snapshot.total_trophies if snapshot.has_trophies else None,
        "trophy_points_total": snapshot.trophy_points_total if snapshot.has_trophies else None,
        "is_plus": snapshot.is_plus,
        "registered_devices_count": len(snapshot.devices) if snapshot.devices_fetched else None,
        "friends_count": snapshot.friends_count,
        "friends_online_count": snapshot.friends_online_count
        if snapshot.friends_count is not None
        else None,
        "friend_requests_pending": snapshot.friend_requests_pending,
        "games_total": len(snapshot.trophy_games),
        "games_completed": snapshot.games_completed,
        "games_in_progress": snapshot.games_in_progress,
        "games_unplayed": snapshot.games_unplayed,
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

        return {
            "snapshot_date": snapshot_date,
            "game_key": game_key,
            "title_name": title_name,
            "np_communication_id": tg.np_communication_id if tg else None,
            "product_title_id": pg.title_id if pg else None,
            "platform": platform,
            "trophy_progress_pct": tg.progress_pct if tg else None,
            "earned_bronze": tg.earned_bronze if tg else None,
            "earned_silver": tg.earned_silver if tg else None,
            "earned_gold": tg.earned_gold if tg else None,
            "earned_platinum": tg.earned_platinum if tg else None,
            "defined_bronze": tg.defined_bronze if tg else None,
            "defined_silver": tg.defined_silver if tg else None,
            "defined_gold": tg.defined_gold if tg else None,
            "defined_platinum": tg.defined_platinum if tg else None,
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


def _merge_via_staging(
    client: Any,
    *,
    project: str,
    dataset: str,
    table_name: str,
    location: str,
    columns: tuple[tuple[str, str, str], ...],
    key_columns: tuple[str, ...],
    clustering_fields: list[str] | None,
    rows: list[dict[str, Any]],
) -> int:
    from google.cloud import bigquery

    if not rows:
        return 0

    schema = [bigquery.SchemaField(name, dtype, mode=mode) for name, dtype, mode in columns]
    target_id = f"{project}.{dataset}.{table_name}"
    target_table = bigquery.Table(target_id, schema=schema)
    target_table.time_partitioning = bigquery.TimePartitioning(
        type_=bigquery.TimePartitioningType.DAY,
        field="snapshot_date",
    )
    if clustering_fields:
        target_table.clustering_fields = clustering_fields
    client.create_table(target_table, exists_ok=True)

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


def sync_to_bigquery(
    snapshot: AccountSnapshot,
    settings: Settings,
    *,
    client: Any | None = None,
) -> dict[str, int]:
    """Ensure BigQuery tables exist and idempotently MERGE daily PSN snapshots."""
    project = _validate_identifier(settings.bigquery_project, "project")
    dataset = _validate_identifier(settings.bigquery_dataset, "dataset")
    acct_table = _validate_identifier(settings.bigquery_account_table, "account table")
    game_table = _validate_identifier(settings.bigquery_game_table, "game table")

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

    acct_written = _merge_via_staging(
        client,
        project=project,
        dataset=dataset,
        table_name=acct_table,
        location=settings.bigquery_location,
        columns=ACCOUNT_COLUMNS,
        key_columns=("snapshot_date",),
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
        clustering_fields=["platform", "title_name"],
        rows=game_rows,
    )
    logger.info(
        "BigQuery sync complete: %d account row, %d game rows merged into %s.%s.",
        acct_written,
        game_written,
        project,
        dataset,
    )
    return {"account_rows": acct_written, "game_rows": game_written}
