import os
import asyncio
import logging
import time
from datetime import datetime, timezone
from fr24 import FR24

from discord_utils import card_button, send_discord

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

DISCORD_WEBHOOK_TOP10 = os.environ.get("DISCORD_WEBHOOK_TOP10", "")


async def fetch_top_flights():
    try:
        async with FR24() as client:
            result = await client.top_flights.fetch(limit=10)
            data = result.to_dict()
            
            return data.get("scoreboard_list", [])
    except Exception as e:
        log.warning(f"Could not fetch top flights: {e}")
        return []


def fmt_count(value):
    """1234 -> '1,234'. Missing or non-numeric values -> '?' instead of crashing."""
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "?"


def main():
    log.info("Top 10 fetcher starting...")
    flights = asyncio.run(fetch_top_flights())

    if not flights:
        log.info("No data returned.")
        return

    log.info(f"Raw first flight: {flights[0] if flights else 'empty'}")

    lines, buttons = [], []
    for i, flight in enumerate(flights[:10], 1):
        try:
            callsign    = flight.get("callsign") or flight.get("flight_number") or "N/A"
            fnum        = flight.get("flight_number") or "N/A"
            ftype       = flight.get("full_description") or flight.get("type") or "N/A"
            origin      = flight.get("from_city") or flight.get("from_iata") or "N/A"
            dest        = flight.get("to_city") or flight.get("to_iata") or "N/A"
            live        = fmt_count(flight.get("live_clicks"))
            total       = fmt_count(flight.get("total_clicks"))
            squawk      = flight.get("squawk")
            # this feed gives the ID as a plain number; FR24's links and replays use the hex form
            flight_id   = f"{int(flight['flight_id']):x}" if flight.get("flight_id") else None
            fr24_link   = f"https://www.flightradar24.com/{callsign}/{flight_id}" if flight_id and callsign != "N/A" else None

            line = f"`{i}.` **{callsign}**"
            if fnum and fnum != "N/A" and fnum != callsign:
                line += f" ({fnum})"
            line += f"\n　　{ftype} · {origin} → {dest}"
            line += f"\n　　👁️ {live} live · {total} total"
            if squawk:
                squawk_str = str(squawk) if not isinstance(squawk, str) else squawk
                warning = " ⚠️" if squawk_str in ("7500", "7600", "7700") else ""
                line += f" · Squawk {squawk_str}{warning}"
            if fr24_link:
                line += f" · [Track]({fr24_link})"

            if flight_id:
                line += f" · ID `{flight_id}`"
                buttons.append(card_button(flight_id, time.time(), label=i, private=True))

            lines.append(line)
        except Exception:
            lines.append(f"`{i}.` Data unavailable")

    embed = {
        "title": "📡 Top 10 Most Tracked Right Now",
        "description": "\n".join(lines),
        "color": 0x9B59B6,
        "footer": {"text": f"FR24 Monitor • {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"},
    }

    send_discord(DISCORD_WEBHOOK_TOP10, embed=embed, buttons=buttons)
    log.info("Done.")


if __name__ == "__main__":
    main()
