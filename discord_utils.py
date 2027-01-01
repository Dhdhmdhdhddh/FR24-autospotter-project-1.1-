"""
Shared Discord sender with rate-limit handling, and the "Make card" buttons.
"""

import functools
import json
import os
import time
import logging
import requests

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
API = "https://discord.com/api/v10"


def card_button(flight_id, moment, label="Make card", private=False):
    """A button that makes the card of this flight at this moment. worker/worker.js handles the tap.

    private: only the person who tapped it sees the card.
    """
    branch = "test" if os.environ.get("GITHUB_REF_NAME") == "test" else "main"  # whose code makes the card
    return {"type": 2, "style": 2, "label": str(label),
            "custom_id": f"card:{branch}:{'private' if private else 'public'}:{flight_id}:{int(moment)}"}


def ask_button(flight_id, guess, takeoff=0, landing=0, label="Make card"):
    """Like card_button, but worker/worker.js first asks for the time in a form.

    guess: the time already filled in, 0 if it's still flying (an empty form then means right now).
    takeoff, landing: shown as a hint, 0 if not known.
    """
    branch = "test" if os.environ.get("GITHUB_REF_NAME") == "test" else "main"
    return {"type": 2, "style": 2, "label": str(label),
            "custom_id": f"ask:{branch}:{flight_id}:{int(guess)}:{int(takeoff)}:{int(landing)}"}


def button_rows(buttons):
    """Discord wants buttons in rows of at most five."""
    return [{"type": 1, "components": buttons[i:i + 5]} for i in range(0, len(buttons), 5)]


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


@functools.cache
def webhook_channel(webhook_url):
    """The ID of the channel a webhook posts to, or None."""
    try:
        return requests.get(webhook_url, timeout=10).json().get("channel_id")
    except Exception as e:
        log.warning(f"Could not look up the webhook's channel: {type(e).__name__}")
        return None


def send_discord(webhook_url, content=None, embed=None, embeds=None, buttons=None, image=None):
    """Post to a Discord webhook. Retries on rate limits and server errors. image: path of a PNG to attach.
    Returns True if Discord accepted the message.

    Buttons only work on the bot's own posts, so with buttons (and for cards, to match) the bot posts to the
    webhook's channel. If it can't, the webhook posts it without them."""
    if not webhook_url:
        return False
    payload = {"allowed_mentions": {"parse": []}}  # never ping anyone
    if content:
        payload["content"] = content
    if embed:
        payload["embeds"] = [embed]
    elif embeds:
        payload["embeds"] = embeds

    token = os.environ.get("DISCORD_BOT_TOKEN")
    if (buttons or image) and token and (channel := webhook_channel(webhook_url)):
        if _post(f"{API}/channels/{channel}/messages", {**payload, "components": button_rows(buttons or [])},
                 {"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (autospotter, 1.0)"}, image):
            return True
        log.warning("The bot couldn't post, so the webhook does it without buttons")
    return _post(webhook_url, payload, image=image)


def _post(url, payload, headers=None, image=None):
    body = {"json": payload}
    if image:
        with open(image, "rb") as f:
            body = {"files": {"payload_json": (None, json.dumps(payload), "application/json"),
                              "files[0]": ("card.png", f.read(), "image/png")}}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            r = requests.post(url, **body, headers=headers, timeout=30 if image else 10)
        except Exception as e:  # only the type: the full text contains the webhook's address
            log.warning(f"Discord send failed (attempt {attempt}/{MAX_ATTEMPTS}): {type(e).__name__}")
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
