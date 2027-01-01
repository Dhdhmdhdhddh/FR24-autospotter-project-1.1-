"""Find flight IDs from a flight number, callsign or registration, like WN842 on 08-25-2026.

FR24 searches one year back with the Gold login, and about a week without it. Before that we hunt: flight IDs are
a counter that goes up with time, so with a takeoff time we can check the IDs handed out just before it.
"""
import asyncio
import re
import time
from datetime import datetime, timedelta, timezone

from discord_utils import ask_button
from replay import UserError, clock, flight_span, info_text, log_in

YEAR = 365 * 86400
MOST = 10      # flights to list
OLDEST = (0x28a95e1, 1389834432)   # (ID, first signal) of the oldest recording we know, 2014-01-16
RECENT = (0x4334312d, 1798762860)  # one from 2027-01-01, to measure between
HUNT_SECONDS = 8 * 60
EARLY = 7 * 60  # most airliners get their ID between 15 minutes before takeoff and takeoff itself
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


async def other_names(client, name):
    """WN842 is SWA842 on the radio, and old recordings may only have one of them."""
    from fr24.static import fetch_airlines
    names = {name}
    match = re.fullmatch(r"([A-Z0-9]{2})(\d{1,4}[A-Z]?)", name)
    if match:
        try:
            names |= {a["ICAO"] + match[2] for a in (await fetch_airlines(client))["rows"]
                      if a.get("Code") == match[1] and a.get("ICAO")}
        except Exception as e:
            print(f"Airline list not available: {type(e).__name__}")
    return names


async def hunt(name, moment):
    """The flight that took off around this moment, by checking IDs one after another. None if not found in time.

    No login here: these are many lookups, and the recordings open without it."""
    from fr24 import FR24
    from fr24.json import PlaybackParams, playback
    started = time.monotonic()
    async with FR24() as fr24:
        http, line_up = fr24.http, asyncio.Semaphore(3)
        waits = iter((30, 60))  # seconds to pause when FR24 says "too many requests", then we give up
        rest_until = 0
        names = await other_names(http.client, name)

        async def look(number):
            """(ID, flight or None)"""
            nonlocal rest_until
            async with line_up:
                await asyncio.sleep(max(0, rest_until - time.monotonic()))
                try:
                    response = await playback(http.client, PlaybackParams(flight_id=f"{number:x}"),
                                              http.json_headers, http.auth)
                except Exception as e:
                    print(f"Lookup failed: {type(e).__name__}")
                    await asyncio.sleep(3)
                    return number, None
                await asyncio.sleep(0.25)
                if response.status_code == 429 and time.monotonic() >= rest_until:
                    wait = next(waits, None)
                    if wait:
                        asked = response.headers.get("retry-after", "")
                        wait = max(wait, int(asked) if asked.isdigit() else 0)
                        print(f"Hunt: FR24 said too many requests, waiting {wait} s")
                        rest_until = time.monotonic() + wait
            if response.status_code == 429 and time.monotonic() < rest_until:
                return await look(number)
            if response.status_code in (402, 403, 429):
                print(f"Hunt: FR24 refused, code {response.status_code}, after {time.monotonic() - started:.0f} s")
                raise UserError("FR24 is turning away the computer I'm running on, so I stopped. "
                                "Try again in a bit, you usually get a different one.")
            try:
                flight = response.json()["result"]["response"]["data"]["flight"]
            except (ValueError, KeyError, TypeError):
                return number, None
            return number, flight if flight and flight.get("track") else None

        # close in on the ID that was being handed out at the time
        target, low, high = moment - EARLY, OLDEST, RECENT
        middle = low[0]
        for _ in range(12):
            middle = int(low[0] + (high[0] - low[0]) * (target - low[1]) / (high[1] - low[1]))
            known = [(n, f["track"][0]["timestamp"]) for n, f in
                     await asyncio.gather(*(look(middle + k) for k in range(6))) if f]
            if not known:
                break
            spot = sorted(known, key=lambda k: k[1])[len(known) // 2]
            if abs(spot[1] - target) < 120 or not low[0] < spot[0] < high[0]:
                break
            low, high = (spot, high) if spot[1] < target else (low, spot)

        checked = 0
        while time.monotonic() - started < HUNT_SECONDS:  # outward from there, 30 on each side at a time
            numbers = [middle + side * (checked // 2 + k) for k in range(30) for side in (1, -1)]
            for number, flight in await asyncio.gather(*(look(n) for n in numbers)):
                if not flight:
                    continue
                ident = flight.get("identification") or {}
                plane = (flight.get("aircraft") or {}).get("identification") or {}
                if names & {ident.get("callsign"), (ident.get("number") or {}).get("default"), plane.get("registration")}:
                    print(f"Hunt: found after {checked + 60} IDs, {time.monotonic() - started:.0f} s")
                    return f"{number:x}", flight
            checked += 60
    print(f"Hunt: gave up after {checked} IDs")
    return None


def find_old(name, moment, say):
    if moment < OLDEST[1]:
        raise UserError("FR24's recordings only go back to January 16, 2014.")
    say(f"That's more than a year ago, so I'm hunting for {name} one ID at a time. "
        f"This can take up to {HUNT_SECONDS // 60 + 1} minutes…")
    found = asyncio.run(hunt(name, moment))
    if not found:
        raise UserError(f"I couldn't find {name} around {clock(moment, True)} UTC. "
                        "It works best with the exact takeoff time in UTC.")
    flight_id, flight = found
    takeoff, landing = flight_span(flight)
    landing = landing or flight["track"][-1]["timestamp"]
    guess = moment if takeoff < moment < landing else (takeoff + landing) / 2
    button = ask_button(flight_id, guess, takeoff, landing)
    return f"{info_text(flight)}\nID: `{flight_id}`", [button]


def line(number, f):
    if f.get("seen"):
        times = f"seen {clock(f['takeoff'])}" + (f"–{clock(f['landing'])}" if f["landing"] != f["takeoff"] else "")
    else:
        times = f"{clock(f['takeoff'])}–{'now' if f['live'] else clock(f['landing'])}"
    date = f"{datetime.fromtimestamp(f['takeoff'], timezone.utc):%b %-d, %Y}"
    return f"`{number}.` **{f['name']}** · {f['from']} → {f['to']} · {f['reg']}\n　　{date}, {times} UTC · ID `{f['id']}`"


def find(name, when, say=print):
    """(text, card buttons) for /findflight. say: shows a message while it is still searching."""
    name = re.sub(r"\s", "", name).upper()
    if not re.fullmatch(r"[A-Z0-9-]{2,10}", name):
        raise UserError("That doesn't look like a flight number. It should look like `WN842`.")
    day, moment = parse_when(when)
    now = datetime.now(timezone.utc).timestamp()
    if day and day > now:
        raise UserError("That date hasn't happened yet.")
    if day and day < now - YEAR:
        if not moment:
            raise UserError("FR24 only lets me search 1 year back. For older flights I also need the takeoff time in "
                            "UTC, like `17:30`, so I can hunt for the ID.")
        return find_old(name, moment, say)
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
        guess = exact or (0 if f["live"] else (f["takeoff"] + f["landing"]) / 2)
        hint = (0, 0) if f.get("seen") else (f["takeoff"], 0 if f["live"] else f["landing"])
        buttons.append(ask_button(f["id"], guess, *hint, label=number if len(shown) > 1 else "Make card"))
    more = f"\n…and {len(flights) - MOST} more. Add a date to narrow it down." if len(flights) > MOST else ""
    return note + "\n".join(line(n, f) for n, f in enumerate(shown, 1)) + more, buttons
