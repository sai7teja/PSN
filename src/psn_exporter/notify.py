"""Lightweight ntfy notification helper for failure and token-expiry alerts."""

from __future__ import annotations

import logging
import urllib.request

from .config import Settings, redact_secrets

logger = logging.getLogger(__name__)


def send_ntfy(
    settings: Settings,
    *,
    title: str,
    message: str,
    priority: int = 3,
    tags: str = "video_game",
) -> bool:
    """Publish a sanitized alert to ntfy when NTFY_URL and NTFY_TOKEN are set."""
    if not settings.ntfy_url or not settings.ntfy_token:
        return False

    endpoint = f"{settings.ntfy_url}/{settings.ntfy_topic}"
    safe_body = redact_secrets(message, settings).encode("utf-8")
    safe_title = redact_secrets(title, settings)

    req = urllib.request.Request(
        endpoint,
        data=safe_body,
        method="POST",
        headers={
            "Authorization": f"Bearer {settings.ntfy_token}",
            "Title": safe_title,
            "Priority": str(priority),
            "Tags": tags,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        logger.warning("Failed to send ntfy notification: %s", redact_secrets(str(exc), settings))
        return False
