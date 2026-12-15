"""Prometheus Remote Write metric serializer and publisher."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from prometheus_remote_writer import RemoteWriter

from ..models import AccountSnapshot

logger = logging.getLogger(__name__)


def _point(name: str, value: int | float, ts_ms: int, **labels: str) -> dict[str, Any]:
    metric_labels: dict[str, str] = {"__name__": name}
    metric_labels.update(labels)
    return {"metric": metric_labels, "values": [value], "timestamps": [ts_ms]}


def build_metrics(snapshot: AccountSnapshot) -> list[dict[str, Any]]:
    """Transform an AccountSnapshot into low-cardinality Prometheus Remote Write samples."""
    ts = snapshot.timestamp_ms
    if not snapshot.success:
        return [
            _point("psn_data_last_sync_success", 0, ts),
            _point("psn_token_expired", 1 if snapshot.token_expired else 0, ts),
            _point("psn_rate_limited", 1 if snapshot.rate_limited else 0, ts),
            _point("psn_sync_errors_total", 1, ts, error_type="general"),
        ]

    metrics: list[dict[str, Any]] = [
        _point("psn_account_trophy_level", snapshot.trophy_level, ts),
        _point("psn_account_trophy_progress", snapshot.trophy_progress_pct, ts),
        _point("psn_account_trophy_tier", snapshot.trophy_tier, ts),
    ]

    if snapshot.has_trophies:
        for trophy_type, cnt in (
            ("bronze", snapshot.bronze),
            ("silver", snapshot.silver),
            ("gold", snapshot.gold),
            ("platinum", snapshot.platinum),
            ("total", snapshot.total_trophies),
        ):
            metrics.append(_point("psn_account_trophies_earned", cnt, ts, type=trophy_type))
            metrics.append(_point("psn_trophies_total", cnt, ts, type=trophy_type))

        metrics.append(_point("psn_trophy_points_total", snapshot.trophy_points_total, ts))

    if snapshot.is_plus is not None:
        metrics.append(_point("psn_account_is_plus", 1 if snapshot.is_plus else 0, ts))

    if snapshot.devices_fetched:
        metrics.append(_point("psn_account_registered_devices_total", len(snapshot.devices), ts))
        for dev in snapshot.devices:
            metrics.append(_point("psn_primary_console_device", 1, ts, model=dev.model))
            if dev.activation_timestamp_ms is not None:
                metrics.append(
                    _point(
                        "psn_console_activation_timestamp",
                        dev.activation_timestamp_ms,
                        ts,
                        model=dev.model,
                    )
                )

    if snapshot.friend_requests_pending is not None:
        metrics.append(
            _point("psn_friend_requests_pending_count", snapshot.friend_requests_pending, ts)
        )

    if snapshot.friends_count is not None:
        metrics.append(_point("psn_friends_count", snapshot.friends_count, ts))
        metrics.append(_point("psn_friends_online_count", snapshot.friends_online_count, ts))

    # Library & PSNProfiles summary gauges
    metrics.append(_point("psn_games_total", len(snapshot.trophy_games), ts))
    metrics.append(_point("psn_unearned_trophies_total", snapshot.unearned_trophies_total, ts))

    for plat_name, cnt in snapshot.platform_game_counts.items():
        metrics.append(_point("psn_games_platform_count", cnt, ts, platform=plat_name))

    for bucket_name, cnt in snapshot.completion_buckets.items():
        metrics.append(_point("psn_games_completion_bucket", cnt, ts, bucket=bucket_name))

    for game in snapshot.trophy_games:
        labels = {
            "title": game.title_name,
            "title_id": game.np_communication_id,
            "platform": game.platform,
        }
        metrics.append(_point("psn_game_trophy_progress_percent", game.progress_pct, ts, **labels))
        metrics.append(
            _point("psn_title_progress_percent", game.progress_pct, ts, title=game.title_name)
        )

        for t_type, cnt in (
            ("platinum", game.earned_platinum),
            ("gold", game.earned_gold),
            ("silver", game.earned_silver),
            ("bronze", game.earned_bronze),
        ):
            metrics.append(_point("psn_game_trophies_earned", cnt, ts, **labels, type=t_type))
            metrics.append(
                _point("psn_title_earned_trophies", cnt, ts, title=game.title_name, type=t_type)
            )

        for t_type, cnt in (
            ("platinum", game.defined_platinum),
            ("gold", game.defined_gold),
            ("silver", game.defined_silver),
            ("bronze", game.defined_bronze),
        ):
            metrics.append(_point("psn_game_trophies_defined", cnt, ts, **labels, type=t_type))

        if game.last_updated_ms is not None:
            metrics.append(
                _point("psn_game_trophy_last_updated_timestamp", game.last_updated_ms, ts, **labels)
            )

    metrics.extend(
        [
            _point("psn_games_completed_total", snapshot.games_completed, ts),
            _point("psn_games_in_progress_total", snapshot.games_in_progress, ts),
            _point("psn_games_unplayed_total", snapshot.games_unplayed, ts),
        ]
    )
    if snapshot.library_completion_rate_pct is not None:
        metrics.append(
            _point("psn_library_completion_rate_percent", snapshot.library_completion_rate_pct, ts)
        )

    # Playtime & velocity metrics
    if "title_stats" not in snapshot.sync_errors:
        for game in snapshot.playtime_games:
            labels = {
                "title": game.title_name,
                "title_id": game.title_id,
                "platform": game.platform,
            }
            if game.play_time_minutes > 0:
                metrics.append(
                    _point("psn_game_play_time_minutes", game.play_time_minutes, ts, **labels)
                )
                metrics.append(
                    _point(
                        "psn_play_time_minutes", game.play_time_minutes, ts, title=game.title_name
                    )
                )

            metrics.append(_point("psn_game_play_count", game.play_count, ts, **labels))
            metrics.append(_point("psn_play_count", game.play_count, ts, title=game.title_name))

            if game.avg_session_minutes is not None:
                metrics.append(
                    _point("psn_game_avg_session_minutes", game.avg_session_minutes, ts, **labels)
                )
            if game.first_played_ms is not None:
                metrics.append(
                    _point("psn_game_first_played_timestamp", game.first_played_ms, ts, **labels)
                )
            if game.last_played_ms is not None:
                metrics.append(
                    _point("psn_game_last_played_timestamp", game.last_played_ms, ts, **labels)
                )

        if snapshot.total_playtime_hours is not None:
            metrics.append(_point("psn_playtime_total_hours", snapshot.total_playtime_hours, ts))
        for plat, hours in snapshot.platform_playtime_hours.items():
            metrics.append(_point("psn_playtime_platform_hours", hours, ts, platform=plat))
        metrics.append(_point("psn_games_played_last_30d_count", snapshot.games_played_last_30d, ts))

        ranked = sorted(
            snapshot.playtime_games, key=lambda item: item.play_time_minutes, reverse=True
        )
        for rank, game in enumerate(ranked[:25], start=1):
            metrics.append(
                _point(
                    "psn_game_playtime_rank",
                    rank,
                    ts,
                    title=game.title_name,
                    platform=game.platform,
                )
            )

    # Sync health, chunk progress & quota metrics
    sync_epoch_s = int(ts // 1000)
    total_errs = sum(snapshot.sync_errors.values())
    metrics.extend(
        [
            _point("psn_data_last_sync_success", 1, ts),
            _point("psn_token_expired", 0, ts),
            _point("psn_rate_limited", 1 if snapshot.rate_limited else 0, ts),
            _point("psn_data_last_sync_timestamp", sync_epoch_s, ts),
            _point("psn_data_last_sync", sync_epoch_s, ts),
            _point("psn_sync_duration_seconds", snapshot.sync_duration_seconds, ts),
            _point("psn_api_calls_per_sync", snapshot.api_calls_used, ts),
            _point("psn_detail_games_fetched", snapshot.detail_games_fetched, ts),
            _point("psn_detail_games_pending", snapshot.detail_games_pending, ts),
            _point("psn_detail_trophies_synced_chunk", len(snapshot.trophy_details), ts),
            _point("psn_sync_errors_total", total_errs, ts, error_type="none"),
        ]
    )
    return metrics


def push_prometheus(
    metrics: list[dict[str, Any]],
    *,
    grafana_url: str = "",
    grafana_user: str = "",
    grafana_api_key: str = "",
    victoria_url: str | None = None,
    writer_factory: Callable[..., Any] = RemoteWriter,
) -> dict[str, int]:
    """Send serialized metrics to Grafana Cloud and optional VictoriaMetrics endpoint."""
    results = {"grafana_cloud": 0, "victoriametrics": 0}
    if not metrics:
        logger.warning("No metrics supplied to Prometheus sink.")
        return results

    if grafana_url and grafana_user and grafana_api_key:
        writer = writer_factory(
            url=grafana_url,
            auth={"username": grafana_user, "password": grafana_api_key},
        )
        writer.send(metrics)
        results["grafana_cloud"] = len(metrics)
        logger.info("Successfully pushed %d metric series to Grafana Cloud.", len(metrics))

    if victoria_url:
        try:
            vm_writer = writer_factory(url=victoria_url)
            vm_writer.send(metrics)
            results["victoriametrics"] = len(metrics)
            logger.info("Successfully mirrored %d metric series to VictoriaMetrics.", len(metrics))
        except Exception as exc:
            logger.warning("VictoriaMetrics mirror skipped: %s", exc)

    return results
