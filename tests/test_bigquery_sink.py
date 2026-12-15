"""Tests for BigQuery schema mapping, title merging, and idempotent MERGE."""

from __future__ import annotations

import pytest

from psn_exporter.config import Settings
from psn_exporter.models import AccountSnapshot, GamePlaytimeRecord, GameTrophyRecord
from psn_exporter.sinks.bigquery import (
    ACCOUNT_COLUMNS,
    build_merge_sql,
    merge_game_records,
    sync_to_bigquery,
)


def test_merge_game_records_joins_cross_platform_unique_titles_and_keeps_stacks() -> None:
    trophy_games = [
        GameTrophyRecord(
            title_name="Ghost of Tsushima",
            np_communication_id="NPWR20001_00",
            platform="PS4",
            progress_pct=100.0,
            earned_platinum=1,
            defined_platinum=1,
        ),
        GameTrophyRecord(
            title_name="Spider-Man",
            np_communication_id="NPWR30001_00",
            platform="PS4",
            progress_pct=50.0,
        ),
        GameTrophyRecord(
            title_name="Spider-Man",
            np_communication_id="NPWR30002_00",
            platform="PS5",
            progress_pct=90.0,
        ),
    ]
    play_games = [
        GamePlaytimeRecord(
            title_name="Ghost of Tsushima",
            title_id="CUSA11456_00",
            platform="PS5",
            play_time_minutes=3200.0,
            play_count=40,
            avg_session_minutes=80.0,
            played_last_30d=True,
        ),
        GamePlaytimeRecord(
            title_name="Spider-Man",
            title_id="PPSA01416_00",
            platform="PS5",
            play_time_minutes=1500.0,
            play_count=15,
        ),
    ]

    rows = merge_game_records(
        trophy_games,
        play_games,
        snapshot_date="2026-12-15",
        synced_at_iso="2026-12-15T00:30:00+00:00",
    )

    assert len(rows) == 3
    by_pair = {(r["title_name"], r["np_communication_id"]): r for r in rows}

    ghost = by_pair[("Ghost of Tsushima", "NPWR20001_00")]
    assert ghost["product_title_id"] == "CUSA11456_00"
    assert ghost["play_time_minutes"] == 3200.0
    assert ghost["trophy_progress_pct"] == 100.0

    spidey_ps5 = by_pair[("Spider-Man", "NPWR30002_00")]
    assert spidey_ps5["product_title_id"] == "PPSA01416_00"
    assert spidey_ps5["trophy_progress_pct"] == 90.0

    spidey_ps4 = by_pair[("Spider-Man", "NPWR30001_00")]
    assert spidey_ps4["product_title_id"] is None
    assert len({r["game_key"] for r in rows}) == 3


def test_build_merge_sql_formats_idempotent_upsert() -> None:
    sql = build_merge_sql(
        "proj.ds.psn_account_daily",
        "proj.ds._stage_acct",
        ACCOUNT_COLUMNS,
        ("snapshot_date",),
    )
    assert "MERGE `proj.ds.psn_account_daily` T USING `proj.ds._stage_acct` S" in sql
    assert "ON T.snapshot_date = S.snapshot_date" in sql
    assert "WHEN MATCHED THEN UPDATE SET" in sql
    assert "WHEN NOT MATCHED THEN INSERT" in sql


def test_sync_to_bigquery_cleans_stage_tables_and_rejects_bad_identifiers() -> None:
    deleted: list[str] = []
    queries: list[str] = []

    class FakeJob:
        def result(self):
            return None

    class FakeBQClient:
        def create_table(self, table, exists_ok=False):
            return table

        def load_table_from_json(self, rows, destination, job_config=None, location=None):
            assert len(rows) >= 1
            return FakeJob()

        def query(self, sql, location=None):
            queries.append(sql)
            return FakeJob()

        def delete_table(self, table_id, not_found_ok=False):
            deleted.append(table_id)

    snap = AccountSnapshot(
        snapshot_date="2026-12-15",
        timestamp_ms=1797292800000,
        synced_at_iso="2026-12-15T00:30:00+00:00",
        trophy_games=[
            GameTrophyRecord(
                title_name="Astro Bot",
                np_communication_id="NPWR0001_00",
                platform="PS5",
                progress_pct=100.0,
            )
        ],
    )
    settings = Settings(
        psn_token="t",
        bigquery_enabled=True,
        bigquery_project="example-proj",
        bigquery_dataset="oracle_vm_logs",
    )
    res = sync_to_bigquery(snap, settings, client=FakeBQClient())
    assert res == {"account_rows": 1, "game_rows": 1}
    assert len(queries) == 2
    assert len(deleted) == 2

    bad_settings = Settings(
        psn_token="t",
        bigquery_enabled=True,
        bigquery_project="bad; DROP TABLE",
        bigquery_dataset="oracle_vm_logs",
    )
    with pytest.raises(ValueError, match="Invalid BigQuery project"):
        sync_to_bigquery(snap, bad_settings, client=FakeBQClient())
