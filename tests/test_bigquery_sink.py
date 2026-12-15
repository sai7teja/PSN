"""Tests for BigQuery schema evolution, trophy/DLC serialization, and MERGE."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from psn_exporter.config import Settings
from psn_exporter.models import (
    AccountSnapshot,
    GamePlaytimeRecord,
    GameTrophyRecord,
    TrophyDetailRecord,
    TrophyGroupRecord,
    TrophySyncStateRecord,
)
from psn_exporter.sinks.bigquery import (
    ACCOUNT_COLUMNS,
    build_merge_sql,
    build_trophy_rows,
    load_sync_state,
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
            defined_bronze=10,
        ),
        GameTrophyRecord(
            title_name="Spider-Man",
            np_communication_id="NPWR30002_00",
            platform="PS5",
            progress_pct=90.0,
            earned_gold=2,
            defined_gold=2,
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
    assert ghost["game_rank_grade"] == "S"

    spidey_ps5 = by_pair[("Spider-Man", "NPWR30002_00")]
    assert spidey_ps5["product_title_id"] == "PPSA01416_00"
    assert spidey_ps5["game_rank_grade"] == "A"

    spidey_ps4 = by_pair[("Spider-Man", "NPWR30001_00")]
    assert spidey_ps4["unearned_trophies"] == 10
    assert spidey_ps4["game_rank_grade"] == "C"
    assert len({r["game_key"] for r in rows}) == 3


def test_build_trophy_rows_deduplicates_and_preserves_timeline_fields() -> None:
    d = TrophyDetailRecord(
        np_communication_id="NPWR1_00",
        title_name="Astro Bot",
        platform="PS5",
        trophy_id=1,
        trophy_group_id="default",
        trophy_name="First Jump",
        trophy_detail="Jump once",
        trophy_type="bronze",
        trophy_points=15,
        trophy_hidden=False,
        earned=True,
        earned_at_ms=1797292800000,
        earned_date_local="2026-12-15",
        earned_month_local="2026-12",
        earned_year_local=2026,
        earned_hour_local=5,
        earned_weekday_local="Tue",
        trophy_rarity="COMMON",
        trophy_earn_rate=82.5,
        rarity_bucket="Common",
    )
    rows = build_trophy_rows([d, d], synced_at_iso="2026-12-15T00:30:00+00:00")
    assert len(rows) == 1
    assert rows[0]["earned_hour_local"] == 5
    assert rows[0]["earned_weekday_local"] == "Tue"
    assert rows[0]["trophy_points"] == 15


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


def test_sync_to_bigquery_evolves_schema_and_merges_all_5_tables() -> None:
    deleted: list[str] = []
    queries: list[str] = []
    schema_updated: list[str] = []

    class FakeJob:
        def result(self):
            return None

    class FakeBQClient:
        def create_table(self, table, exists_ok=False):
            return table

        def get_table(self, table_id):
            # Simulate pre-existing account table missing online_id column
            cols = (
                [SimpleNamespace(name="snapshot_date"), SimpleNamespace(name="synced_at")]
                if table_id.endswith("psn_account_daily")
                else []
            )
            return SimpleNamespace(schema=cols)

        def update_table(self, table, fields):
            schema_updated.append(",".join(fields))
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
            GameTrophyRecord("Astro Bot", "NPWR0001_00", "PS5", 100.0)
        ],
        trophy_details=[
            TrophyDetailRecord(
                "NPWR0001_00", "Astro Bot", "PS5", 0, "default", "Plat", None, "platinum", 300, False, True
            )
        ],
        trophy_groups=[
            TrophyGroupRecord("NPWR0001_00", "Astro Bot", "PS5", "001", "DLC", None, None, 50.0)
        ],
        synced_game_states=[
            TrophySyncStateRecord("NPWR0001_00", "PS5", "Astro Bot", "01.00", None, 1, 1, True, 1, True, "2026-12-15T00:30:00+00:00")
        ],
    )
    settings = Settings(
        psn_token="t",
        bigquery_enabled=True,
        bigquery_project="example-proj",
        bigquery_dataset="oracle_vm_logs",
    )
    res = sync_to_bigquery(snap, settings, client=FakeBQClient())
    assert res == {
        "account_rows": 1,
        "game_rows": 1,
        "trophy_rows": 1,
        "group_rows": 1,
        "state_rows": 1,
    }
    assert len(queries) == 5
    assert len(deleted) == 5
    assert len(schema_updated) >= 1

    bad_settings = Settings(
        psn_token="t",
        bigquery_enabled=True,
        bigquery_project="bad; DROP TABLE",
        bigquery_dataset="oracle_vm_logs",
    )
    with pytest.raises(ValueError, match="Invalid BigQuery project"):
        sync_to_bigquery(snap, bad_settings, client=FakeBQClient())


def test_load_sync_state_handles_missing_table_and_reads_rows() -> None:
    settings = Settings(
        psn_token="t",
        bigquery_enabled=True,
        bigquery_project="example-proj",
        bigquery_dataset="oracle_vm_logs",
    )

    class MissingClient:
        def query(self, sql, location=None):
            raise RuntimeError("404 Not found: Table psn_trophy_sync_state")

    assert load_sync_state(settings, client=MissingClient()) == {}

    class ValidClient:
        def query(self, sql, location=None):
            return SimpleNamespace(
                result=lambda: [
                    {
                        "np_communication_id": "NPWR1",
                        "platform": "PS5",
                        "title_name": "Game 1",
                        "trophy_set_version": "01.00",
                        "last_updated_ms": 1700000000000,
                        "earned_total": 5,
                        "defined_total": 10,
                        "has_trophy_groups": False,
                        "trophy_count_synced": 10,
                        "groups_synced": True,
                        "detail_synced_at": "2026-12-15T00:30:00+00:00",
                    }
                ]
            )

    loaded = load_sync_state(settings, client=ValidClient())
    assert ("NPWR1", "PS5") in loaded
    assert loaded[("NPWR1", "PS5")].earned_total == 5
