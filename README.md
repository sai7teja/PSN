# PlayStation Network (PSN) Analytics Exporter

A modular, test-gated, production-hardened PlayStation Network analytics pipeline designed for **zero idle memory/CPU overhead** (`systemd` one-shot container), **zero wasted daily bandwidth** (immutable digest-pinned local image caching), and **dual-write persistence** to **Grafana Cloud Prometheus** and **Google BigQuery**.

> **Deep Dives:**
> - [**Architecture, Security & Data Schemas (`ARCHITECTURE.md`)**](ARCHITECTURE.md)
> - [**Engineering Journey & Postmortems (`JOURNEY.md`)**](JOURNEY.md)

---

## Core Design Principles

1. **Zero Idle Footprint (`0 MiB` RAM between runs):** Runs once per day at `06:00 IST` (`systemd.timer` + `Type=oneshot`) using a locked-down rootless container (`--memory=192m --cpus=0.5 --read-only --cap-drop=ALL`), exiting cleanly after ~10 seconds.
2. **Zero Daily Pull Bandwidth (`--pull=missing`):** CI pushes immutable `:<git-sha>` tags to GHCR and pins `<sha>@sha256:<digest>` on the host. Daily scheduled runs execute purely from local Docker cache (`0` registry calls, `0` bytes downloaded).
3. **Rate-Limit-Safe Chunked Sony Collection (`< 12%` of Sony's 300 req / 15 min quota):**
   - Always fetches core account, profile, devices, friends, library (`trophy_titles`), and playtime (`title_stats`) in ~10 HTTP calls.
   - Uses BigQuery's `psn_trophy_sync_state` cursor to **skip unchanged games (`0` extra calls)** and fetch full trophy timestamps (`include_progress=True`), Sony rarity %, and DLC group breakdowns in polite, budget-capped chunks (`PSN_CHUNK_GAMES_LIMIT=8`, `PSN_MAX_HTTP_CALLS_PER_RUN=35`, `2.0s` delay, automatic `429` circuit-breaker).
   - Initial backfill completes cleanly over a few chunks with zero risk of rate-limit blocks; steady-state daily runs take ~10–13 calls total.
4. **Dual-Write Analytics (`13-month` real-time + `unlimited` lifetime SQL):**
   - **Grafana Cloud Prometheus (`remote_write`):** Pushes low-cardinality gaming, library, completion bucket, platform, playtime, and exporter health series (`psn_*`) without exceeding Grafana Cloud's 10k active-series cap. *(Optional mirror to VictoriaMetrics via `VICTORIA_URL`.)*
   - **Google BigQuery (5 tables via staging load + atomic `MERGE`):** Stores daily snapshots (`psn_account_daily`, `psn_game_daily`), **every earned & unearned trophy with exact unlock timestamps & rarity (`psn_trophies`)**, **DLC trophy groups (`psn_trophy_groups`)**, and incremental sync state (`psn_trophy_sync_state`). Supports hourly/weekday trophy heatmaps, monthly progression curves, unearned backlog tracking, and daily playtime `LAG()` deltas forever.
5. **Public-Repo Secret Safety:** Runtime tokens (`0600` host file), GCP credentials (`:ro` UID `1001` bind mount), and deploy keys never enter Git. Every PR/push passes **`gitleaks`**, **`ruff`**, **`pytest`**, and container self-checks **before** any Docker image is built.

---

## End-to-End Architecture

```mermaid
flowchart TB
    Dev["Developer Push / PR -> GitHub (main)"]

    subgraph CI["GitHub Actions (.github/workflows/ci-deploy.yml)"]
        Gate["1. Gate Job: Gitleaks Scan + Ruff + Pytest + CLI --check"]
        Build["2. Build Job (needs gate): Multi-stage Docker Build -> Push GHCR (:sha)"]
        Deploy["3. Deploy Job (production env): Restricted SSH -> Pull New Digest -> ntfy Alert"]
        Gate --> Build --> Deploy
    end

    subgraph Host["Linux Production Host (VM-1 — 1 vCPU / ~1 GB RAM)"]
        Timer["systemd psn-exporter.timer (06:00 Asia/Kolkata)"]
        Service["psn-exporter.service (--pull=missing --read-only --memory=192m)"]
        Env["/home/ubuntu/psn/psn.env (0600) + gcp-sa-key.json (0600, :ro)"]
        Cache["Local Docker Cache (Pinned :sha@sha256:digest)"]
        Timer --> Service
        Env --> Service
        Cache --> Service
    end

    subgraph External["APIs, Warehouses & Alerting"]
        Sony["Sony PSN API (PSNAWP — ~10 core + chunked trophies <= 35 calls)"]
        Prom["Grafana Cloud Prometheus (+ Optional VictoriaMetrics)"]
        BQ["Google BigQuery (account, game, trophies, DLC groups & sync state)"]
        Ntfy["ntfy Push Alerts (Failure / 60-Day NPSSO Token Expiry)"]
    end

    Dev --> Gate
    Deploy -->|"SSH restrict,command=deploy.sh"| Host
    Service <-->|"Read snapshot"| Sony
    Service -->|"remote_write"| Prom
    Service -->|"Staging load + atomic MERGE"| BQ
    Service -.->|"On error or token expiry"| Ntfy
```

---

## Repository Structure

```text
PSN/
├── .github/workflows/
│   └── ci-deploy.yml                 # Secret scan -> Ruff -> Pytest -> GHCR build -> restricted deploy
├── .gitleaks.toml                    # Custom token rules for public-repo scanning
├── .gitignore                        # Blocks *.env, *key*.json, *.pem, tfstate, caches
├── Dockerfile                        # python:3.12-slim, UID/GID 1001 non-root, ENTRYPOINT psn-exporter
├── pyproject.toml                    # Packaging, ruff lint rules, pytest paths
├── requirements.txt                  # Runtime deps (psnawp_api, prometheus-remote-writer, bigquery)
├── requirements-dev.txt              # Runtime + pytest + ruff
├── dashboards/
│   ├── grafana-dashboard-v1.json     # Legacy v1 dashboard
│   ├── grafana-dashboard-v2.json     # Core PSN Gaming Analytics dashboard (${DS_PROMETHEUS})
│   └── unified-dashboard.json        # Extended PSN + Friends/Social Grafana dashboard
├── deploy/
│   ├── deploy.env.example            # Template for auto-managed pinned image ref
│   ├── psn.env.example               # Placeholder-only runtime env template (NEVER commit psn.env)
│   ├── deploy.sh                     # Strict image-ref validator & atomic updater for restricted SSH
│   └── systemd/
│       ├── psn-exporter.service      # Hardened oneshot Docker unit (--pull=missing)
│       └── psn-exporter.timer        # Daily 06:00 IST schedule
├── src/psn_exporter/
│   ├── config.py                     # Env settings validation & secret redaction helper
│   ├── models.py                     # Typed AccountSnapshot / GameTrophyRecord / GamePlaytimeRecord
│   ├── psn_client.py                 # Rate-limit-safe PSNAWP collector
│   ├── notify.py                     # Sanitized ntfy failure & NPSSO expiry alerting
│   ├── main.py                       # CLI (--check, --dry-run, oneshot sync)
│   └── sinks/
│       ├── prometheus.py             # Remote Write serializer & publisher
│       └── bigquery.py               # Staging JSON load + DAY-partitioned SQL MERGE
├── tests/                            # Offline mocked unit tests (no live credentials required)
├── ARCHITECTURE.md                   # Security controls, BigQuery schemas, SQL queries & ops guide
├── JOURNEY.md                        # Chronological architecture evolution & lessons learned
└── README.md                         # Project overview & deployment guide
```

---

## Quickstart & Production Setup

### 1. Local Development & Testing (Zero Secrets Required)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pip install --no-deps -e .

ruff check src tests
pytest -v
psn-exporter --check
```

To test against your live PSN account safely without writing to Grafana Cloud or BigQuery:

```bash
export PSN_TOKEN="<YOUR_64_CHAR_NPSSO_TOKEN>"
psn-exporter --dry-run
```

### 2. Server Installation (`/home/ubuntu/psn`)

1. Copy runtime config templates on the target server (replace placeholders cleanly):
   ```bash
   mkdir -p /home/ubuntu/psn
   cp deploy/psn.env.example /home/ubuntu/psn/psn.env
   cp deploy/deploy.sh /home/ubuntu/psn/deploy.sh
   chmod 0600 /home/ubuntu/psn/psn.env
   chmod 0755 /home/ubuntu/psn/deploy.sh
   ```
2. Place your GCP Service Account JSON (if using BigQuery) at `/home/ubuntu/grafana-key.json` (`chmod 0600`, owned by UID `1001` so it matches the container user cleanly).
3. Initialize `/home/ubuntu/psn/deploy.env` with a verified digest (or run `/home/ubuntu/psn/deploy.sh <image_ref>` once).
4. Install and enable the `systemd` units:
   ```bash
   sudo cp deploy/systemd/psn-exporter.service /etc/systemd/system/
   sudo cp deploy/systemd/psn-exporter.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now psn-exporter.timer
   ```
5. Manually trigger a live one-shot verification:
   ```bash
   sudo systemctl start psn-exporter.service
   journalctl -u psn-exporter.service -n 50 --no-pager
   ```

### 3. Configuring Restricted CI/CD Deployment (Optional)

To let GitHub Actions update the cached image digest on push without giving CI shell access to the host:

1. Generate a dedicated deploy SSH keypair (`ssh-keygen -t ed25519 -C "psn-ci-deploy"`).
2. Prefix the public key in host `~/.ssh/authorized_keys` so ONLY `deploy.sh` can execute:
   ```text
   restrict,command="/home/ubuntu/psn/deploy.sh" ssh-ed25519 AAAA... psn-ci-deploy
   ```
3. Configure these Encrypted Secrets inside GitHub **Environment `production`**:
   - `VM1_HOST`, `VM1_USER`, `VM1_DEPLOY_SSH_KEY`
   - Optional notification secrets: `NTFY_URL`, `NTFY_TOKEN`

---

## Rotating the ~60-Day Sony NPSSO Token

Sony expires `PSN_TOKEN` (`npsso`) roughly every 60 days:
1. When expired, `psn-exporter` emits `psn_token_expired = 1` to Prometheus **and** fires a priority alert to `ntfy`.
2. Obtain a fresh 64-character `npsso` token from your logged-in PlayStation session (`ca.account.sony.com/api/v1/ssocookie`).
3. Update `PSN_TOKEN=...` in `/home/ubuntu/psn/psn.env` on the server (no container rebuild required).
4. Verify immediately with `sudo systemctl start psn-exporter.service`.

---

## Making Future Changes Safely

- **Adding a metric:** Add field collection in [`src/psn_exporter/psn_client.py`](src/psn_exporter/psn_client.py), model field in [`src/psn_exporter/models.py`](src/psn_exporter/models.py), Prometheus output in [`src/psn_exporter/sinks/prometheus.py`](src/psn_exporter/sinks/prometheus.py), BigQuery column in [`src/psn_exporter/sinks/bigquery.py`](src/psn_exporter/sinks/bigquery.py), and unit tests under [`tests/`](tests/).
- **Deploying changes:** Simply commit and push to `main`. GitHub Actions verifies **no secrets + clean lint + all `pytest` cases**, builds a new `linux/amd64` image with an immutable SHA+digest, pulls it once on VM-1, prunes older tags automatically, and alerts you cleanly.
