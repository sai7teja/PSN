"""One-shot CLI entrypoint for the PSN Analytics Exporter."""

from __future__ import annotations

import argparse
import logging
import sys

from .config import Settings, redact_secrets
from .notify import send_ntfy
from .psn_client import fetch_snapshot
from .sinks import (
    build_account_row,
    build_metrics,
    merge_game_records,
    push_prometheus,
    sync_to_bigquery,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("psn_exporter")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI execution flags."""
    parser = argparse.ArgumentParser(description="PlayStation Network Daily Analytics Exporter")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate imports and optionally loaded environment shape, then exit 0.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch PSN data and validate payloads without writing to Grafana Cloud or BigQuery.",
    )
    return parser.parse_args(argv)


def run(args: argparse.Namespace, settings: Settings) -> int:
    """Execute one-shot check, dry-run, or live export workflow."""
    if args.check:
        logger.info("psn-exporter configuration and package imports check passed.")
        return 0

    try:
        settings.validate(require_sinks=not args.dry_run)
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    logger.info("=" * 60)
    logger.info("PSN Exporter: Daily One-Shot Execution Initiated")
    logger.info("=" * 60)

    snapshot = fetch_snapshot(settings.psn_token, timezone_name=settings.timezone_name)
    metrics = build_metrics(snapshot)

    if not snapshot.success:
        if settings.prometheus_enabled or settings.victoria_url:
            try:
                push_prometheus(
                    metrics,
                    grafana_url=settings.grafana_url,
                    grafana_user=settings.grafana_user,
                    grafana_api_key=settings.grafana_api_key,
                    victoria_url=settings.victoria_url,
                )
            except Exception as prom_exc:
                logger.warning("Failed pushing error telemetry: %s", redact_secrets(str(prom_exc), settings))

        title = "PSN NPSSO Token Expired" if snapshot.token_expired else "PSN Exporter Failed"
        tags = "warning,key" if snapshot.token_expired else "rotating_light,x"
        body = (
            "PSN NPSSO token expired or rejected by Sony. Rotate PSN_TOKEN in psn.env on VM-1."
            if snapshot.token_expired
            else f"PSN daily sync failed: {snapshot.error_message}"
        )
        send_ntfy(settings, title=title, message=body, priority=4, tags=tags)
        return 1

    acct_row = build_account_row(snapshot)
    game_rows = merge_game_records(
        snapshot.trophy_games,
        snapshot.playtime_games,
        snapshot_date=snapshot.snapshot_date,
        synced_at_iso=snapshot.synced_at_iso,
    )

    if args.dry_run:
        logger.info(
            "Dry-run summary (%s): %d Prometheus series, 1 account row, %d BigQuery game rows.",
            acct_row["snapshot_date"],
            len(metrics),
            len(game_rows),
        )
        return 0

    sink_errors: list[str] = []

    if settings.prometheus_enabled or settings.victoria_url:
        try:
            push_prometheus(
                metrics,
                grafana_url=settings.grafana_url,
                grafana_user=settings.grafana_user,
                grafana_api_key=settings.grafana_api_key,
                victoria_url=settings.victoria_url,
            )
        except Exception as exc:
            err = redact_secrets(str(exc), settings)
            logger.error("Prometheus sink failed: %s", err)
            sink_errors.append(f"Prometheus: {err}")

    if settings.bigquery_enabled:
        try:
            sync_to_bigquery(snapshot, settings)
        except Exception as exc:
            err = redact_secrets(str(exc), settings)
            logger.error("BigQuery sink failed: %s", err)
            sink_errors.append(f"BigQuery: {err}")

    if sink_errors:
        send_ntfy(
            settings,
            title="PSN Exporter Sink Error",
            message="; ".join(sink_errors),
            priority=4,
            tags="warning",
        )
        return 1

    if settings.ntfy_notify_on_success:
        send_ntfy(
            settings,
            title=f"PSN Sync OK ({snapshot.snapshot_date})",
            message=(
                f"Synced {len(metrics)} metrics & {len(game_rows)} games "
                f"(Level {snapshot.trophy_level}, {snapshot.total_playtime_hours}h total)."
            ),
            priority=2,
            tags="video_game,white_check_mark",
        )

    logger.info("Daily one-shot execution completed successfully. Container exiting.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Process CLI entrypoint."""
    args = parse_args(argv)
    settings = Settings.from_env()
    return run(args, settings)


if __name__ == "__main__":
    raise SystemExit(main())
