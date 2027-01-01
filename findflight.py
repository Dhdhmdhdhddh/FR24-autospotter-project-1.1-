"""Find flight IDs from a flight number, callsign or registration, like WN842 on 08-25-2026.

FR24 searches one year back with the Gold login, and about a week without it.
"""
import asyncio
import re
from datetime import datetime, timedelta, timezone

from discord_utils import card_button
from replay import UserError, clock, log_in

YEAR = 365 * 86400
MOST = 10      # flights to list
SLACK = 20 * 60  # seconds around takeoff and landing that still count for an exact time


def parse_when(text):
    """'08-25-2026 17:30' -> (start of that UTC day, exact moment). Either can be None."""
    parts = (text or "").split()
    if not parts:
        return None, None
    day = None
    for pattern in ("%m-%d-%Y", "%Y-%m-%d"):
        try:
            day = datetime.strptime(parts[0].replace("/", "-"), pattern).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    if not day:
        raise UserError("Write the date like `08-25-2026` (month, day, year). A time needs a date too.")
    if len(parts) == 1:
        return day.timestamp(), None
    match = re.fullmatch(r"(\d{1,2}):(\d\d)", parts[1])
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise UserError("Write the time like `17:30`. It's in UTC.")
    return day.timestamp(), (day + timedelta(hours=int(match[1]), minutes=int(match[2]))).timestamp()


def from_row(row):
    """One flight of FR24's flight list. None if it never flew, so has no ID."""
    flight_id = row["identification"].get("id")
    if not flight_id:
        return None
    real, planned = row["time"].get("real") or {}, row["time"].get("scheduled") or {}
    airports = row.get("airport") or {}
    origin, destination = airports.get("origin") or {}, airports.get("destination") or {}
    live = bool((row.get("status") or {}).get("live"))
    takeoff = real.get("departure") or planned.get("departure")
    return {
        "id": flight_id, "live": live, "takeoff": takeoff,
        "landing": None if live else real.get("arrival") or planned.get("arrival") or takeoff,
        "name": (row["identification"].get("number") or {}).get("default") or row["identification"].get("callsign"),
        "from": (origin.get("code") or {}).get("iata") or "N/A", "to": (destination.get("code") or {}).get("iata") or "N/A",
        "offset": (origin.get("timezone") or {}).get("offset") or 0,
        "reg": (row.get("aircraft") or {}).get("registration") or "N/A",
    }


def on_day(flight, day):
    """Took off on this date, in UTC or on the clock of the departure airport."""
    return any(day <= flight["takeoff"] + shift < day + 86400 for shift in (0, flight["offset"]))


def flying_at(flight, moment):
    return flight["takeoff"] - SLACK <= moment and (flight["live"] or moment <= flight["landing"] + SLACK)


async def search_list(http, name, day, now):
    """FR24's own flight history, by flight number or registration."""
    from fr24.json import FlightListParams, flight_list
    until = min(day + 86400 + 14 * 3600, now) if day else None  # late evening in America is the next day in UTC
    for kind in ("flight", "reg"):
        params = FlightListParams(**{kind: name}, limit=100, timestamp=int(until) if until and until < now else "now")
        response = await flight_list(http.client, params, http.json_headers, http.auth)
        if response.status_code == 200:
            rows = ((response.json().get("result") or {}).get("response") or {}).get("data") or []
            found = [f for f in map(from_row, rows) if f and f["takeoff"]]
            if found:
                return found
        else:
            print(f"Flight list ({kind}): code {response.status_code}")
        await asyncio.sleep(1)
    return []


async def search_sky(http, name, moments):
    """{flight ID: details} of planes with this callsign in the air at these moments. For flights without a number."""
    from fr24 import BoundingBox
    from fr24.grpc import LiveFeedPlaybackParams, live_feed_playback
    from fr24.proto import parse_data
    from fr24.proto.v1_pb2 import PlaybackResponse
    found = {}
    world = BoundingBox(south=-90, north=90, west=-180, east=180)
    for moment in moments:
        query = LiveFeedPlaybackParams(bounding_box=world, timestamp=int(moment), hfreq=0,
                                       fields={"flight", "reg", "route", "type"}).to_proto()
        query.live_feed_request.filters_list.callsigns_list.append(name)
        try:
            response = await live_feed_playback(http.client, query, http.grpc_headers)
            planes = parse_data(response.content, PlaybackResponse).unwrap().live_feed_response.flights_list
        except Exception as e:
            print(f"Sky search failed: {type(e).__name__}")
            planes = []
        for p in planes:
            if p.callsign.upper() != name:
                continue
            info = p.extra_info
            seen = found.setdefault(f"{p.flightid:x}", {
                "id": f"{p.flightid:x}", "live": False, "takeoff": moment, "name": p.callsign, "seen": True,
                "from": getattr(info.route, "from") or "N/A", "to": info.route.to or "N/A", "offset": 0,
                "reg": info.reg or "N/A"})
            seen["landing"] = moment
        await asyncio.sleep(1)
    return list(found.values())


async def search(name, day, moment):
    from fr24 import FR24
    now = datetime.now(timezone.utc).timestamp()
    async with FR24() as fr24:
        await log_in(fr24)
        http = fr24.http
        flights = await search_list(http, name, day, now)
        if day:
            flights = [f for f in flights if on_day(f, day) or moment and flying_at(f, moment)]
        if not flights and day:
            hours = [moment] if moment else [day + h * 3600 for h in range(24)]
            flights = await search_sky(http, name, [t for t in hours if t <= now])
    return sorted({f["id"]: f for f in flights}.values(), key=lambda f: f["takeoff"], reverse=not day)


def line(number, f):
    if f.get("seen"):
        times = f"seen {clock(f['takeoff'])}" + (f"–{clock(f['landing'])}" if f["landing"] != f["takeoff"] else "")
    else:
        times = f"{clock(f['takeoff'])}–{'now' if f['live'] else clock(f['landing'])}"
    date = f"{datetime.fromtimestamp(f['takeoff'], timezone.utc):%b %-d, %Y}"
    return f"`{number}.` **{f['name']}** · {f['from']} → {f['to']} · {f['reg']}\n　　{date}, {times} UTC · ID `{f['id']}`"


def find(name, when):
    """(text, card buttons) for /findflight."""
    name = re.sub(r"\s", "", name).upper()
    if not re.fullmatch(r"[A-Z0-9-]{2,10}", name):
        raise UserError("That doesn't look like a flight number. It should look like `WN842`.")
    day, moment = parse_when(when)
    now = datetime.now(timezone.utc).timestamp()
    if day and day > now:
        raise UserError("That date hasn't happened yet.")
    if day and day < now - YEAR:
        raise UserError("FR24 only lets me search 1 year back. If you have the flight ID, `/idcheck` and `/cardmake` "
                        "still work for older flights.")
    flights = asyncio.run(search(name, day, moment))
    print(f"Found {len(flights)} flights")
    if not flights:
        tip = "" if moment or not day else " If it's a callsign, adding a time in UTC can help."
        raise UserError(f"I couldn't find {name}{' on that date' if day else ' in the last flights'}.{tip}")
    note = ""
    if moment:
        in_air = [f for f in flights if flying_at(f, moment)]
        if in_air:
            flights = in_air
        else:
            note = f"Nothing was flying at {clock(moment)} UTC, but I found this on that day:\n"
    exact = moment if moment and not note else None
    shown = flights[:MOST]
    buttons = []
    for number, f in enumerate(shown, 1):
        best = exact or (now if f["live"] else (f["takeoff"] + f["landing"]) / 2)
        buttons.append(card_button(f["id"], best, number if len(shown) > 1 else "Make card"))
    more = f"\n…and {len(flights) - MOST} more. Add a date to narrow it down." if len(flights) > MOST else ""
    return note + "\n".join(line(n, f) for n, f in enumerate(shown, 1)) + more, buttons
