"""
Shared Discord webhook sender with rate-limit handling.
"""

import time
import logging
import requests

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 4


def _retry_after(response):
    """Seconds Discord asked us to wait, from the JSON body or the header."""
    try:
        return float(response.json().get("retry_after", 2))
    except Exception:
        pass
    try:
        return float(response.headers.get("Retry-After", 2))
    except Exception:
        return 2.0


def send_discord(webhook_url, content=None, embed=None, embeds=None):
    """Post to a Discord webhook. Retries on rate limits and server errors.
    Returns True if Discord accepted the message."""
    if not webhook_url:
        return False
    payload = {}
    if content:
        payload["content"] = content
    if embed:
        payload["embeds"] = [embed]
    elif embeds:
        payload["embeds"] = embeds

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            r = requests.post(webhook_url, json=payload, timeout=10)
        except Exception as e:
            log.warning(f"Discord send failed (attempt {attempt}/{MAX_ATTEMPTS}): {e}")
            time.sleep(2 * attempt)
            continue

        if r.status_code in (200, 204):
            return True
        if r.status_code == 429:
            wait = _retry_after(r)
            log.warning(f"Rate limited. Waiting {wait}s (attempt {attempt}/{MAX_ATTEMPTS})")
            time.sleep(wait)
            continue
        if r.status_code >= 500:
            log.warning(f"Discord server error {r.status_code} (attempt {attempt}/{MAX_ATTEMPTS})")
            time.sleep(2 * attempt)
            continue

        # 4xx other than 429: retrying won't help (bad payload, deleted webhook...)
        log.error(f"Discord error {r.status_code}: {r.text}")
        return False

    log.error(f"Discord send gave up after {MAX_ATTEMPTS} attempts")
    return False
