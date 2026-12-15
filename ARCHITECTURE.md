# Production Architecture, Security & Data Reference

This document details the runtime architecture, security boundary controls, BigQuery warehouse schemas, Prometheus metric catalog, and operational SQL queries for **PSN Analytics Exporter**.

---

## 1. Runtime & Resource Architecture

Previously this exporter ran inside a single-node K3s + FluxCD cluster on a 1 vCPU / ~1 GB RAM VM, requiring a 15 GB swapfile and suffering CPU contention during reconciliation.

The current architecture replaces always-on orchestration with a **scheduled one-shot container**:

| Concern | Legacy (K3s + Flux v3) | Hotfix Stage (v4) | Current Production (v5) |
| :--- | :--- | :--- | :--- |
| **Orchestration** | K3s + FluxCD (`24/7`) | `systemd.timer` (`06:00 IST`) | `systemd.timer` (`06:00 IST`) |
| **Idle Memory** | `~600+ MiB` (incl. swap) | `0 MiB` | **`0 MiB`** |
| **Deployment Integrity** | Bot commits tag to `main` | Host `-v` `.py` mounts over stale SHA image | Code baked in container, pinned `:sha@sha256:digest` |
| **Daily Network Pulls** | ImagePullPolicy `Always` | Cached fixed SHA tag | **`--pull=missing`** (`0 B/day` when unchanged) |
| **Container Hardening** | Rootfs writable | Default caps | `--read-only`, `--cap-drop=ALL`, `--no-new-privileges`, UID `1001`, `--memory=192m` |
| **Data Sinks** | Grafana Cloud (`13m`) | Grafana Cloud (`13m`) | Grafana Cloud + **BigQuery (`unlimited`)** + optional **VictoriaMetrics** |
| **Failure Alerting** | PromQL alert only | Journal logs | `psn_token_expired=1` + instant **`ntfy`** push |

### How Immutable Cached Updates Work

1. `psn-exporter.service` loads `PSN_EXPORTER_IMAGE` from `/home/ubuntu/psn/deploy.env` and runs Docker with `--pull=missing`. During every normal daily run at `06:00 IST`, Docker starts the already-cached container locally in under a second with **zero outbound GHCR traffic**.
2. Whenever source code changes are pushed to `main`:
   - **Gate:** `gitleaks`, `ruff`, `pytest`, and `psn-exporter --check` must all succeed first.
   - **Build:** Docker Buildx compiles a `linux/amd64` image tagged `ghcr.io/sai7teja/psn-exporter:<40-char-sha>` and outputs its exact content digest `@sha256:<64-hex>`.
   - **Deploy:** `deploy/deploy.sh` checks `docker image inspect` locally, pulls the new digest **once**, validates `--check` inside `--read-only --cap-drop=ALL`, atomically updates `deploy.env`, and keeps 1 previous image for instant rollback while pruning older ones.

---

## 2. Public-Repository Security Model

Because `sai7teja/PSN` is hosted publicly, secret isolation operates in four independent layers:

1. **Repository Hygiene & Static Gate (`.gitignore` + `.gitleaks.toml`):**
   - `.gitignore` explicitly blocks `.env`, `.env.*`, `*psn.env*`, `*key*.json`, `*credentials*.json`, `*.pem`, `*.key`, and Terraform state.
   - `gitleaks` scans every commit and pull request for Sony `NPSSO` patterns, Grafana `glc_`/`glsa_` tokens, and `ntfy` `tk_` tokens.
2. **Container & Host Least Privilege (`UID 1001`, `:ro`, `--read-only`):**
   - `Dockerfile` creates `appuser` (`1001:1001`) matching typical Ubuntu cloud UIDs so read-only host keys mounted with `chmod 0600` work cleanly without loosening permissions to `0644`.
   - Runtime filesystem is mounted `--read-only` with a `16 MiB` `noexec,nosuid` `/tmp` tmpfs and `--cap-drop=ALL`.
3. **Runtime Redaction (`redact_secrets`):**
   - `src/psn_exporter/config.py` strips any configured secret or known token prefix from error logs and outgoing `ntfy` alerts before emitting them.
4. **Restricted SSH Deploy Key (No Shell Access to Host):**
   - The `VM1_DEPLOY_SSH_KEY` secret lives strictly in GitHub Actions **`production`** environment (never exposed to `pull_request` forks) and is restricted on the host via `authorized_keys`:
     ```text
     restrict,command="/home/ubuntu/psn/deploy.sh" ssh-ed25519 ...
     ```
   - `deploy/deploy.sh` enforces strict regex matching on `SSH_ORIGINAL_COMMAND`:
     `^ghcr\.io/sai7teja/psn-exporter:[0-9a-f]{40}@sha256:[0-9a-f]{64}$`
     Any arbitrary command, shell metacharacter, or alternate image registry is rejected immediately (`exit 2`).

---

## 3. Data Sink Specifications

### A. BigQuery Warehouse (`BQ_ENABLED=true`)

Both tables are auto-created if absent (`DAY`-partitioned on `snapshot_date`) and updated idempotently via temporary staging `load_table_from_json` + SQL `MERGE` (safe for BigQuery free-tier / Sandbox without streaming-buffer locks, and safe to re-run multiple times per day).

#### Table 1: `psn_account_daily` (`MERGE` key: `snapshot_date`)
- **Partitioning:** `DAY(snapshot_date)`
- **Columns:** `snapshot_date` (`DATE`), `synced_at` (`TIMESTAMP`), `trophy_level`, `trophy_progress_pct`, `trophy_tier`, `bronze_trophies`, `silver_trophies`, `gold_trophies`, `platinum_trophies`, `total_trophies`, `trophy_points_total`, `is_plus` (`BOOL`), `registered_devices_count`, `friends_count`, `friends_online_count`, `friend_requests_pending`, `games_total`, `games_completed`, `games_in_progress`, `games_unplayed`, `library_completion_rate_pct` (`FLOAT64`), `total_playtime_hours` (`FLOAT64`), `ps5_playtime_hours` (`FLOAT64`), `ps4_playtime_hours` (`FLOAT64`), `other_playtime_hours` (`FLOAT64`), `games_played_last_30d`, `sync_duration_seconds` (`FLOAT64`), `api_calls_used`, `sync_errors_count`.

#### Table 2: `psn_game_daily` (`MERGE` key: `(snapshot_date, game_key)`)
- **Partitioning & Clustering:** `DAY(snapshot_date)`, clustered on `(platform, title_name)`
- **Deterministic Game Join:** Merges PSNAWP `trophy_titles()` (`np_communication_id`) and `title_stats()` (`product_title_id`) on normalized title + platform (allowing cross-platform unique joins such as PS4 titles played on PS5 while preserving distinct multi-stack editions).
- **Columns:** `snapshot_date` (`DATE`), `game_key` (`STRING`), `title_name` (`STRING`), `np_communication_id` (`STRING`), `product_title_id` (`STRING`), `platform` (`STRING`), `trophy_progress_pct` (`FLOAT64`), `earned_{bronze,silver,gold,platinum}` (`INT64`), `defined_{bronze,silver,gold,platinum}` (`INT64`), `play_time_minutes` (`FLOAT64`), `play_count` (`INT64`), `avg_session_minutes` (`FLOAT64`), `first_played_at` (`TIMESTAMP`), `last_played_at` (`TIMESTAMP`), `trophy_last_updated_at` (`TIMESTAMP`), `played_last_30d` (`BOOL`), `synced_at` (`TIMESTAMP`).

### Table 3: `psn_trophies` (`MERGE` key: `(np_communication_id, platform, trophy_id)`)
- **Clustering:** `(np_communication_id, earned, trophy_type)`
- **Individual Trophy Timeline & Rarity:** Captured via `client.trophies(..., include_progress=True, trophy_group_id="all")` in safe incremental chunks (`<= 8` games / `<= 35` HTTP calls per run). Stores both earned and unearned trophies so nothing needs live scraping.
- **Columns:** `np_communication_id`, `platform`, `trophy_id`, `trophy_group_id` (`default`, `001`+ DLC), `title_name`, `trophy_name`, `trophy_detail`, `trophy_type`, `trophy_points` (`15/30/90/300`), `trophy_hidden`, `earned`, `earned_at` (`TIMESTAMP`), `earned_date_local` (`DATE`), `earned_month_local` (`YYYY-MM`), `earned_year_local`, `earned_hour_local` (`0..23`), `earned_weekday_local` (`Mon..Sun`), `progressed_at`, `progress`, `progress_rate`, `progress_target_value` (PS5 progress steps), `trophy_rarity`, `trophy_earn_rate` (`FLOAT64`), `rarity_bucket` (`Ultra Rare` `<5%` to `Common` `>=50%`), `trophy_icon_url`, `trophy_reward_name`, `trophy_reward_img_url`, `trophy_set_version`, `synced_at`.

### Table 4: `psn_trophy_groups` (`MERGE` key: `(np_communication_id, platform, trophy_group_id)`)
- Stores base-game and DLC expansion completion splits whenever `has_trophy_groups = true`.

### Table 5: `psn_trophy_sync_state` (`MERGE` key: `(np_communication_id, platform)`)
- Stores `last_updated_ms`, `earned_total`, `defined_total`, `trophy_set_version`, and `detail_synced_at`. Unchanged games cost **`0` API calls** on subsequent runs.

#### Useful BigQuery SQL Queries

**Trophies Earned by Time of Day & Day of Week (PSNProfiles Stats Parity):**
```sql
-- Hourly distribution (12AM..11PM local TZ)
SELECT earned_hour_local, COUNT(*) AS trophies, SUM(trophy_points) AS points
FROM `<PROJECT>.<DATASET>.psn_trophies`
WHERE earned = TRUE
GROUP BY 1
ORDER BY 1;

-- Day-of-week distribution (Mon..Sun)
SELECT earned_weekday_local, COUNT(*) AS trophies, SUM(trophy_points) AS points
FROM `<PROJECT>.<DATASET>.psn_trophies`
WHERE earned = TRUE
GROUP BY 1;
```

**Monthly Activity & Cumulative Trophy Progression:**
```sql
WITH monthly AS (
  SELECT earned_month_local AS month, COUNT(*) AS earned_count, SUM(trophy_points) AS points
  FROM `<PROJECT>.<DATASET>.psn_trophies`
  WHERE earned = TRUE
  GROUP BY 1
)
SELECT
  month,
  earned_count,
  SUM(earned_count) OVER (ORDER BY month) AS cumulative_trophies,
  SUM(points) OVER (ORDER BY month) AS cumulative_points
FROM monthly
ORDER BY month;
```

**Trophies by Rarity & Unearned Trophy Backlog:**
```sql
SELECT rarity_bucket, COUNT(*) AS earned_trophies, ROUND(AVG(trophy_earn_rate), 2) AS avg_earn_rate_pct
FROM `<PROJECT>.<DATASET>.psn_trophies`
WHERE earned = TRUE
GROUP BY 1
ORDER BY avg_earn_rate_pct ASC;
```

**Daily Hours Played (Derived via `LAG` window):**
```sql
SELECT
  snapshot_date,
  ROUND(total_playtime_hours - LAG(total_playtime_hours) OVER (ORDER BY snapshot_date), 2) AS hours_played_delta,
  total_trophies - LAG(total_trophies) OVER (ORDER BY snapshot_date) AS trophies_earned_delta,
  trophy_points_total
FROM `<PROJECT>.<DATASET>.psn_account_daily`
ORDER BY snapshot_date DESC
LIMIT 90;
```

**Most-Played Games Over Any Date Window:**
```sql
WITH deltas AS (
  SELECT
    snapshot_date,
    title_name,
    platform,
    play_time_minutes - LAG(play_time_minutes) OVER (PARTITION BY game_key ORDER BY snapshot_date) AS mins_delta
  FROM `<PROJECT>.<DATASET>.psn_game_daily`
  WHERE snapshot_date >= DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 31 DAY)
)
SELECT
  title_name,
  platform,
  ROUND(SUM(GREATEST(mins_delta, 0)) / 60.0, 2) AS hours_played_last_30d
FROM deltas
WHERE mins_delta IS NOT NULL
GROUP BY 1, 2
HAVING hours_played_last_30d > 0
ORDER BY hours_played_last_30d DESC;
```

### B. Prometheus Remote Write Catalog

Preserves 100% metric compatibility with [`dashboards/grafana-dashboard-v2.json`](dashboards/grafana-dashboard-v2.json) and [`dashboards/unified-dashboard.json`](dashboards/unified-dashboard.json):

- **Account & Trophies:** `psn_account_trophy_level`, `psn_account_trophy_progress`, `psn_account_trophy_tier`, `psn_account_trophies_earned{type}`, `psn_trophies_total{type}`, `psn_trophy_points_total`, `psn_account_is_plus`, `psn_account_registered_devices_total`, `psn_primary_console_device{model}`, `psn_console_activation_timestamp{model}`, `psn_friends_count`, `psn_friends_online_count`, `psn_friend_requests_pending_count`.
- **Library & Backlog:** `psn_games_total`, `psn_unearned_trophies_total`, `psn_games_platform_count{platform}`, `psn_games_completion_bucket{bucket}`, `psn_games_completed_total`, `psn_games_in_progress_total`, `psn_games_unplayed_total`, `psn_library_completion_rate_percent`, `psn_game_trophy_progress_percent`, `psn_title_progress_percent`, `psn_game_trophies_earned`, `psn_title_earned_trophies`, `psn_game_trophies_defined`, `psn_game_trophy_last_updated_timestamp`.
- **Playtime & Velocity:** `psn_playtime_total_hours`, `psn_playtime_platform_hours{platform}`, `psn_games_played_last_30d_count`, `psn_game_play_time_minutes`, `psn_play_time_minutes`, `psn_game_play_count`, `psn_play_count`, `psn_game_avg_session_minutes`, `psn_game_first_played_timestamp`, `psn_game_last_played_timestamp`, `psn_game_playtime_rank{title,platform}` (Top 25).
- **Sync Health & Quota:** `psn_data_last_sync_success`, `psn_token_expired`, `psn_rate_limited`, `psn_data_last_sync_timestamp`, `psn_data_last_sync`, `psn_sync_duration_seconds`, `psn_api_calls_per_sync`, `psn_detail_games_fetched`, `psn_detail_games_pending`, `psn_detail_trophies_synced_chunk`, `psn_sync_errors_total{error_type}`.
