"""Runtime configuration loader and secret redaction utilities."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

_TOKEN_PATTERNS = (
    re.compile(r"gl(?:c|sa)_[A-Za-z0-9_=-]{10,}"),
    re.compile(r"tk_[A-Za-z0-9]{10,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{10,}"),
)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    val = int(raw.strip())
    return max(minimum, val)


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    val = float(raw.strip())
    return max(minimum, val)


@dataclass(frozen=True)
class Settings:
    """Validated runtime settings sourced strictly from environment variables."""

    psn_token: str = ""
    grafana_url: str = ""
    grafana_user: str = ""
    grafana_api_key: str = ""
    victoria_url: str | None = None
    bigquery_enabled: bool = False
    bigquery_project: str = ""
    bigquery_dataset: str = ""
    bigquery_location: str = "US"
    bigquery_account_table: str = "psn_account_daily"
    bigquery_game_table: str = "psn_game_daily"
    bigquery_trophy_table: str = "psn_trophies"
    bigquery_group_table: str = "psn_trophy_groups"
    bigquery_state_table: str = "psn_trophy_sync_state"
    chunk_games_limit: int = 8
    max_http_calls_per_run: int = 35
    api_sleep_light: float = 0.5
    api_sleep_detail: float = 2.0
    stale_refresh_days: int = 90
    fetch_details: bool = True
    ntfy_url: str | None = None
    ntfy_token: str | None = None
    ntfy_topic: str = "infrastructure"
    ntfy_notify_on_success: bool = False
    timezone_name: str = "Asia/Kolkata"

    @classmethod
    def from_env(cls) -> Settings:
        """Construct Settings from process environment variables."""
        return cls(
            psn_token=os.getenv("PSN_TOKEN", "").strip(),
            grafana_url=os.getenv("GRAFANA_URL", "").strip(),
            grafana_user=os.getenv("GRAFANA_USER", "").strip(),
            grafana_api_key=os.getenv("GRAFANA_API_KEY", "").strip(),
            victoria_url=(os.getenv("VICTORIA_URL", "").strip() or None),
            bigquery_enabled=_env_bool("BQ_ENABLED", default=False),
            bigquery_project=os.getenv("BQ_PROJECT", "").strip(),
            bigquery_dataset=os.getenv("BQ_DATASET", "").strip(),
            bigquery_location=(os.getenv("BQ_LOCATION", "US").strip() or "US"),
            bigquery_account_table=(
                os.getenv("BQ_ACCOUNT_TABLE", "psn_account_daily").strip() or "psn_account_daily"
            ),
            bigquery_game_table=(
                os.getenv("BQ_GAME_TABLE", "psn_game_daily").strip() or "psn_game_daily"
            ),
            bigquery_trophy_table=(
                os.getenv("BQ_TROPHY_TABLE", "psn_trophies").strip() or "psn_trophies"
            ),
            bigquery_group_table=(
                os.getenv("BQ_GROUP_TABLE", "psn_trophy_groups").strip() or "psn_trophy_groups"
            ),
            bigquery_state_table=(
                os.getenv("BQ_STATE_TABLE", "psn_trophy_sync_state").strip()
                or "psn_trophy_sync_state"
            ),
            chunk_games_limit=_env_int("PSN_CHUNK_GAMES_LIMIT", 8, minimum=0),
            max_http_calls_per_run=_env_int("PSN_MAX_HTTP_CALLS_PER_RUN", 35, minimum=10),
            api_sleep_light=_env_float("PSN_API_SLEEP_LIGHT", 0.5, minimum=0.0),
            api_sleep_detail=_env_float("PSN_API_SLEEP_DETAIL", 2.0, minimum=0.0),
            stale_refresh_days=_env_int("PSN_STALE_REFRESH_DAYS", 90, minimum=0),
            fetch_details=_env_bool("PSN_FETCH_DETAILS", default=True),
            ntfy_url=(os.getenv("NTFY_URL", "").strip().rstrip("/") or None),
            ntfy_token=(os.getenv("NTFY_TOKEN", "").strip() or None),
            ntfy_topic=(os.getenv("NTFY_TOPIC", "infrastructure").strip() or "infrastructure"),
            ntfy_notify_on_success=_env_bool("NTFY_NOTIFY_ON_SUCCESS", default=False),
            timezone_name=(os.getenv("TZ", "Asia/Kolkata").strip() or "Asia/Kolkata"),
        )

    @property
    def prometheus_enabled(self) -> bool:
        """Return True when Grafana Cloud remote write credentials are configured."""
        return bool(self.grafana_url and self.grafana_user and self.grafana_api_key)

    def validate(self, *, require_sinks: bool = True) -> None:
        """Validate required configuration without printing secret values."""
        missing: list[str] = []
        if not self.psn_token:
            missing.append("PSN_TOKEN")

        if require_sinks:
            prom_partial = any([self.grafana_url, self.grafana_user, self.grafana_api_key])
            if prom_partial and not self.prometheus_enabled:
                for key, val in (
                    ("GRAFANA_URL", self.grafana_url),
                    ("GRAFANA_USER", self.grafana_user),
                    ("GRAFANA_API_KEY", self.grafana_api_key),
                ):
                    if not val:
                        missing.append(key)

            if self.bigquery_enabled:
                if not self.bigquery_project:
                    missing.append("BQ_PROJECT")
                if not self.bigquery_dataset:
                    missing.append("BQ_DATASET")

            if not self.prometheus_enabled and not self.victoria_url and not self.bigquery_enabled:
                missing.append("GRAFANA_URL/GRAFANA_USER/GRAFANA_API_KEY or BQ_ENABLED=true")

        if missing:
            raise ValueError(f"Missing required configuration: {', '.join(missing)}")


def redact_secrets(text: str, settings: Settings | None = None) -> str:
    """Mask known tokens and secret values from log or alert strings."""
    cleaned = text
    if settings:
        for secret in (settings.psn_token, settings.grafana_api_key, settings.ntfy_token):
            if secret and len(secret) >= 6:
                cleaned = cleaned.replace(secret, "[REDACTED]")
    for pattern in _TOKEN_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned
