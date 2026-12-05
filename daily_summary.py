"""
FR24 Daily Summary
Reads daily_log.json (and squawk_log.json) and posts a summary to the summary webhook.
Triggered once a day at midnight UTC and summarises the previous UTC day.
Set SUMMARY_DATE=YYYY-MM-DD to summarise a different day (e.g. today, on a manual run).
"""

import os
import json
import logging
from datetime import datetime, timedelta, timezone

from aircraft_names import get_aircraft_name
from discord_utils import send_discord

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

DISCORD_WEBHOOK_SUMMARY = os.environ.get("DISCORD_WEBHOOK_SUMMARY", "")
DAILY_LOG_FILE          = "daily_log.json"
SQUAWK_LOG_FILE         = "squawk_log.json"


def target_date():
    override = (os.environ.get("SUMMARY_DATE") or "").strip()
    if override:
        return override
    return (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")


def load_json(path):
    try:
        with open(path, "r") as f:
            return json.load(f)
    except Exception:
        return None


def footer():
    return {"text": f"FR24 Monitor • Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"}


def main():
    date = target_date()
    log.info(f"Daily summary starting for {date}...")

    data = load_json(DAILY_LOG_FILE)
    if not data or data.get("date") != date:
        found = data.get("date") if data else "nothing"
        log.warning(f"No daily log for {date} (log file holds {found}).")
        send_discord(DISCORD_WEBHOOK_SUMMARY, embed={
            "title": f"⚠️ Daily Summary — {date}",
            "description": (
                f"No flight data was recorded for **{date}**.\n"
                "The monitor probably didn't run that day, or its runs failed to save. "
                "Check the FR24 Monitor workflow runs on GitHub."
            ),
            "color": 0xE67E22,
            "footer": footer(),
        })
        return

    total    = data.get("total", 0)
    rare     = data.get("rare", 0)
    filtered = data.get("filtered", 0)
    types    = data.get("types", {})

    # Emergencies seen by either scanner, each flight counted once
    squawk_ids = set(data.get("squawk_ids", []))
    squawk_log = load_json(SQUAWK_LOG_FILE) or {}
    squawk_ids |= set(squawk_log.get(date, []))
    squawk = len(squawk_ids) if squawk_ids else data.get("squawk", 0)

    # Top 10 aircraft types spotted that day
    top_types = sorted(types.items(), key=lambda x: x[1], reverse=True)[:10]
    type_lines = [f"`{code}` {get_aircraft_name(code)} — **{count}**" for code, count in top_types]
    type_str = "\n".join(type_lines) if type_lines else "No data"

    embed = {
        "title": f"📅 Daily Summary — {date}",
        "color": 0x3498DB,
        "fields": [
            {"name": "✈️ Total Flights Spotted", "value": str(total),    "inline": True},
            {"name": "🚨 Rare Detections",        "value": str(rare),     "inline": True},
            {"name": "⚠️ Squawk Alerts",          "value": str(squawk),   "inline": True},
            {"name": "📁 Filtered Flights",        "value": str(filtered), "inline": True},
            {"name": "🏆 Top Aircraft Types",      "value": type_str,      "inline": False},
        ],
        "footer": footer(),
    }

    send_discord(DISCORD_WEBHOOK_SUMMARY, embed=embed)
    log.info("Daily summary sent.")


if __name__ == "__main__":
    main()
