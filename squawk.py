"""
FR24 Squawk Scanner — Lightweight emergency monitor
Asks FR24 for the whole world by squawk code, one lookup per code (7500/7600/7700).
Triggered every 3 minutes via cron-job.org.
"""

import os
import sys
import json
import time
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import requests
from fr24 import FR24, BoundingBox
from fr24.grpc import LiveFeedParams, live_feed
from fr24.proto import parse_data
from fr24.proto.v1_pb2 import LiveFeedResponse

from airline_names import get_airline_name
from discord_utils import card_button, send_discord
from top10 import fetch_top_flights

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

DISCORD_WEBHOOK_SQUAWK  = os.environ.get("DISCORD_WEBHOOK_SQUAWK", "")

# Emergency flight IDs per UTC day, read by daily_summary.py for the daily squawk count
SQUAWK_LOG_FILE = "squawk_log.json"
SQUAWK_LOG_DAYS = 3

# Emergencies and which cards they got: {flight ID: {"since": unix time, "card": bool, "top10": bool, "name": text}}
CARDS_FILE     = "emergency_cards.json"
CARD_SQUAWKS   = ("7500", "7700")  # radio failures are common and mostly harmless
CARD_MIN_AGE   = 100        # seconds; 1 in 5 emergencies is gone by the next scan, so wait for a second sighting
TOP10_WATCH    = 60 * 60    # seconds to keep looking for it in the top 10; they get there within 41 minutes
CARDS_FORGET   = 24 * 3600

SQUAWK_WATCH = ["7500", "7600", "7700"]
QUERY_DELAY  = 1   # seconds between lookups
RETRY_WAIT   = 20  # seconds before the second and last try of a failed lookup
WORLD = BoundingBox(south=-90, north=90, west=-180, east=180)
SQUAWK_MEANINGS = {
    "7500": "✈️ Hijacking",
    "7600": "📻 Radio Failure",
    "7700": "🆘 Emergency",
}


def to_flight(row, squawk):
    """Feed row -> the fields build_squawk_embed uses. The feed leaves the squawk blank."""
    info = row.extra_info
    return SimpleNamespace(
        id=f"{row.flightid:x}", squawk=squawk, callsign=row.callsign,
        registration=info.reg, aircraft_code=info.type, airline_icao=airline_from_callsign(row.callsign),
        origin_airport_iata=getattr(info.route, "from"), destination_airport_iata=info.route.to,
        altitude=row.alt, ground_speed=row.speed, latitude=row.lat, longitude=row.lon,
    )


def airline_from_callsign(callsign):
    """'SKW3701' -> 'SKW'. Private callsigns such as 'N242SY' have no airline."""
    prefix, rest = callsign[:3], callsign[3:4]
    return prefix if prefix.isalpha() and rest.isdigit() else ""


async def flights_squawking(fr24, code):
    query = LiveFeedParams(bounding_box=WORLD, fields={"flight", "reg", "route", "type"}).to_proto()
    query.filters_list.squawks_list.append(int(code, 16))  # FR24 wants 7700 as 0x7700
    response = await live_feed(fr24.http.client, query, fr24.http.grpc_headers)
    response.raise_for_status()
    rows = parse_data(response.content, LiveFeedResponse).unwrap().flights_list
    return [to_flight(row, code) for row in rows]


async def scan():
    """Returns (flights, codes that could not be checked)."""
    found, failed = {}, []
    async with FR24() as fr24:
        for code in SQUAWK_WATCH:
            for attempt in (1, 2):
                try:
                    for f in await flights_squawking(fr24, code):
                        found.setdefault(f.id, f)
                    break
                except Exception as e:
                    log.warning(f"Squawk {code} lookup failed (attempt {attempt}/2): {e!r}")
                    if attempt == 1:
                        await asyncio.sleep(RETRY_WAIT)
            else:
                failed.append(code)
            await asyncio.sleep(QUERY_DELAY)
    return list(found.values()), failed


def fetch_squawks():
    """Returns (flights, error). error is a message if any code couldn't be checked."""
    try:
        flights, failed = asyncio.run(scan())
    except Exception as e:
        log.error(f"Fetch failed: {e!r}")
        return [], f"Could not reach FlightRadar24: {e!r}"
    log.info(f"Found {len(flights)} emergency squawks ({len(failed)}/{len(SQUAWK_WATCH)} lookups failed)")
    if failed:
        return flights, f"FR24 refused the lookup for squawk {', '.join(failed)}, so those emergencies may be missing."
    return flights, None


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


def order_card(flight_id, note, top10=None):
    """Start commands.yml, which draws the card and posts it. A separate run, because it takes a while."""
    repo, branch = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_REF_NAME")
    try:
        r = requests.post(
            f"https://api.github.com/repos/{repo}/actions/workflows/commands.yml/dispatches", timeout=15,
            headers={"Authorization": f"Bearer {os.environ.get('GITHUB_TOKEN')}", "Accept": "application/vnd.github+json"},
            json={"ref": branch, "inputs": {"command": "emergencycard", "flight_id": flight_id, "note": note,
                                            "top10": f"{top10[0]}/{top10[1]}" if top10 else ""}})
        log.info(f"Emergency card for {flight_id}, top 10 {top10}: GitHub said {r.status_code}")
        return r.ok
    except Exception as e:
        log.warning(f"Could not order the card for {flight_id}: {type(e).__name__}")
        return False


def top10_places():
    """{flight ID: (rank, viewers)} right now. Empty if FR24 doesn't answer."""
    return {f"{int(f['flight_id']):x}": (rank, int(f.get("live_clicks") or 0))
            for rank, f in enumerate(asyncio.run(fetch_top_flights())[:10], 1) if f.get("flight_id")}


def order_cards(flights):
    """One card per emergency, and a second one with the viewers bar if it reaches the top 10 later."""
    try:
        with open(CARDS_FILE) as f:
            before = json.load(f)
    except Exception:
        before = {}
    now = int(time.time())
    cards = {i: dict(c) for i, c in before.items() if now - c["since"] < CARDS_FORGET}
    emergencies = {f.id: f for f in flights if f.id and f.squawk in CARD_SQUAWKS and (f.altitude or 0) > 0}

    for flight_id, f in emergencies.items():
        cards.setdefault(flight_id, {"since": now, "card": False, "top10": False,
                                     "name": f.callsign or f.registration or "A plane"})
    new = [i for i in emergencies if not cards[i]["card"] and now - cards[i]["since"] >= CARD_MIN_AGE]
    waiting = [i for i, c in cards.items() if c["card"] and not c["top10"] and now - c["since"] < TOP10_WATCH]
    places = top10_places() if new or waiting else {}

    for i in new:
        squawk = emergencies[i].squawk
        meaning, name = SQUAWK_MEANINGS[squawk], cards[i]["name"]
        if order_card(i, f"{meaning}: **{name}** is squawking {squawk}", places.get(i)):
            cards[i].update(card=True, top10=i in places)
    for i in waiting:
        if i in places:
            rank, viewers = places[i]
            cards[i]["top10"] = order_card(
                i, f"📈 **{cards[i]['name']}** is now #{rank} most tracked, with {viewers:,} watching", places[i])

    if cards != before:
        with open(CARDS_FILE, "w") as f:
            json.dump(cards, f, indent=1, sort_keys=True)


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
            {"name": "Airline",      "value": f"{get_airline_name(airline)}\n`{airline}`", "inline": True},
            {"name": "Route",        "value": f"{origin} → {dest}","inline": True},
            {"name": "Altitude",     "value": alt_str,             "inline": True},
            {"name": "Speed",        "value": spd_str,             "inline": True},
            {"name": "Position",     "value": pos_str,             "inline": True},
            {"name": "FR24 Live",    "value": f"[Track]({fr24_link})", "inline": True},
            {"name": "Flight ID",    "value": f"`{flight_id}`" if flight_id else "N/A", "inline": True},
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

    for flight in flights:
        embed = build_squawk_embed(flight)
        send_discord(DISCORD_WEBHOOK_SQUAWK, content="@", embed=embed,
                     buttons=[card_button(flight.id, time.time())] if getattr(flight, "id", None) else None)
        time.sleep(1.5)

    record_squawks(flights)
    try:
        order_cards(flights)
    except Exception as e:  # the alerts matter more than the cards
        log.error(f"Emergency cards failed: {e!r}")
    log.info("Done.")
    if error:
        sys.exit(1)  # turn the GitHub run red


if __name__ == "__main__":
    main()
