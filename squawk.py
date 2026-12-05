"""
FR24 Squawk Scanner — Lightweight emergency monitor
Zone-based scan, only posts 7500/7600/7700 squawks.
Triggered every 3 minutes via cron-job.org.
"""

import os
import json
import time
import logging
from datetime import datetime, timedelta, timezone
from FlightRadarAPI import FlightRadar24API

from discord_utils import send_discord

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

FR24_USERNAME           = os.environ.get("FR24_USERNAME", "")
FR24_PASSWORD           = os.environ.get("FR24_PASSWORD", "")
DISCORD_WEBHOOK_SQUAWK  = os.environ.get("DISCORD_WEBHOOK_SQUAWK", "")

# Emergency flight IDs per UTC day, read by daily_summary.py for the daily squawk count
SQUAWK_LOG_FILE = "squawk_log.json"
SQUAWK_LOG_DAYS = 3

SQUAWK_WATCH = ["7500", "7600", "7700"]
SQUAWK_MEANINGS = {
    "7500": "✈️ Hijacking",
    "7600": "📻 Radio Failure",
    "7700": "🆘 Emergency",
}


def get_all_zones(zones, parent_name=""):
    result = []
    for name, data in zones.items():
        if name == "subzones":
            continue
        if not isinstance(data, dict):
            continue
        full_name = f"{parent_name}/{name}" if parent_name else name
        subzones = data.get("subzones", {})
        if subzones:
            result.extend(get_all_zones(subzones, full_name))
        else:
            result.append((full_name, data))
    return result


def fetch_squawks():
    """Returns (flights, error). error is a message if FR24 couldn't be reached at all."""
    try:
        fr24 = FlightRadar24API()

        # Fix for FR24 bot detection added ~Apr 29 2026
        _headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Referer": "https://www.flightradar24.com/",
            "Origin": "https://www.flightradar24.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
        }
        for attr in ("_session", "session", "_api"):
            obj = getattr(fr24, attr, None)
            if obj and hasattr(obj, "headers"):
                obj.headers.update(_headers)
                break

        zones = fr24.get_zones()
        zone_list = get_all_zones(zones)

        seen_ids = set()
        found = []
        failed = 0

        for zone_name, bounds in zone_list:
            try:
                bounds_str = f"{bounds['tl_y']},{bounds['br_y']},{bounds['tl_x']},{bounds['br_x']}"
                flights = fr24.get_flights(bounds=bounds_str)
                for f in flights:
                    squawk = (getattr(f, "squawk", "") or "")
                    if squawk not in SQUAWK_WATCH:
                        continue
                    fid = getattr(f, "id", None)
                    if fid and fid not in seen_ids:
                        seen_ids.add(fid)
                        found.append(f)
                time.sleep(0.3)
            except Exception as e:
                failed += 1
                log.warning(f"Zone {zone_name} failed: {e}")
                continue

        log.info(f"Found {len(found)} emergency squawks ({failed}/{len(zone_list)} zones failed)")
        if not zone_list:
            return [], "FR24 returned no zones to scan."
        if failed == len(zone_list):
            return [], f"All {failed} zone requests failed. FR24 may be down or blocking GitHub's servers."
        return found, None
    except Exception as e:
        log.error(f"Fetch failed: {e}")
        return [], f"Could not reach FlightRadar24: {e}"


def record_squawks(flights):
    """Add today's emergency flight IDs to squawk_log.json. Writes only if something changed."""
    try:
        with open(SQUAWK_LOG_FILE, "r") as f:
            data = json.load(f)
    except Exception:
        data = {}

    now   = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    ids   = set(data.get(today, []))
    before = len(ids)
    for f in flights:
        fid = getattr(f, "id", None)
        if fid:
            ids.add(fid)

    keep = {(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(SQUAWK_LOG_DAYS)}
    pruned = {d: v for d, v in data.items() if d in keep}
    if len(ids) == before and pruned == data:
        return
    pruned[today] = sorted(ids)
    try:
        with open(SQUAWK_LOG_FILE, "w") as f:
            json.dump(pruned, f, indent=1, sort_keys=True)
    except Exception as e:
        log.warning(f"Could not save squawk log: {e}")


def fmt(v):
    return str(v) if v not in [None, "", "None", "N/A"] else "N/A"


def build_squawk_embed(flight):
    reg      = fmt(getattr(flight, "registration",           None))
    ftype    = fmt(getattr(flight, "aircraft_code",          None))
    callsign = fmt(getattr(flight, "callsign",               None))
    airline  = fmt(getattr(flight, "airline_icao",           None))
    origin   = fmt(getattr(flight, "origin_airport_iata",       None))
    dest     = fmt(getattr(flight, "destination_airport_iata",  None))
    squawk   = fmt(getattr(flight, "squawk",                 None))
    alt      = getattr(flight, "altitude",     None)
    spd      = getattr(flight, "ground_speed", None)
    lat      = getattr(flight, "latitude",     None)
    lon      = getattr(flight, "longitude",    None)

    try:
        alt_str = f"{int(alt):,} ft" if alt and int(alt) > 0 else "N/A"
    except Exception:
        alt_str = "N/A"
    try:
        spd_str = f"{int(spd)} kts" if spd and int(spd) > 0 else "N/A"
    except Exception:
        spd_str = "N/A"
    try:
        pos_str = f"{float(lat):.4f}, {float(lon):.4f}" if lat and lon else "N/A"
    except Exception:
        pos_str = "N/A"

    meaning  = SQUAWK_MEANINGS.get(squawk, "🆘 Emergency")
    flight_id = getattr(flight, "id", "") or ""
    fr24_link = f"https://www.flightradar24.com/{callsign}/{flight_id}" if callsign != "N/A" else f"https://www.flightradar24.com/{flight_id}"

    return {
        "title": f"⚠️ SQUAWK {squawk} — {reg}",
        "description": f"**{meaning}**",
        "color": 0xFFD700,
        "fields": [
            {"name": "Registration", "value": reg,                 "inline": True},
            {"name": "Type",         "value": ftype,               "inline": True},
            {"name": "Callsign",     "value": callsign,            "inline": True},
            {"name": "Airline",      "value": airline,             "inline": True},
            {"name": "Route",        "value": f"{origin} → {dest}","inline": True},
            {"name": "Altitude",     "value": alt_str,             "inline": True},
            {"name": "Speed",        "value": spd_str,             "inline": True},
            {"name": "Position",     "value": pos_str,             "inline": True},
            {"name": "FR24 Live",    "value": f"[Track]({fr24_link})", "inline": True},
        ],
        "footer": {"text": f"FR24 Squawk Scanner • {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"},
    }


def send_error(message):
    send_discord(DISCORD_WEBHOOK_SQUAWK, embed={
        "title": "❌ Squawk Scan Failed",
        "description": message,
        "color": 0xFF0000,
        "footer": {"text": f"FR24 Squawk Scanner • {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"},
    })


def main():
    log.info("Squawk scanner starting...")
    flights, error = fetch_squawks()
    if error:
        send_error(error)
        return

    for flight in flights:
        embed = build_squawk_embed(flight)
        send_discord(DISCORD_WEBHOOK_SQUAWK, content="@", embed=embed)
        time.sleep(1.5)

    record_squawks(flights)
    log.info("Done.")


if __name__ == "__main__":
    main()
