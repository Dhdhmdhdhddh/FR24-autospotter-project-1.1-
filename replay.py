"""Look up any FR24 flight by its ID, landed or not, and draw its card at a chosen moment.

    python replay.py info 4333002e
    python replay.py card 4333002e 17:30               (24-hour clock, UTC)
    python replay.py card 4333002e "2026-12-31 17:30"  (flights longer than a day need the date)
"""
import argparse
import asyncio
import functools
import math
import os
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import requests

import blue_card
import card
import flight_map

TOP10_CHANNEL = "1490182118230327389"  # the top 10 posts double as our log of viewer counts
TOP10_MAX_GAP = 5 * 60  # seconds; no post this close to the chosen time -> no viewers bar
DISCORD_EPOCH_MS = 1420070400000
LOGIN_WAITS = (0, 10, 30)  # seconds before each login try; FR24 refuses several in a row


class UserError(Exception):
    """Something to tell the person asking, such as a time outside the flight."""


async def log_in(fr24):
    """Everything still works without, just with less: no serial number and age, and a shorter history."""
    username, password = os.environ.get("FR24_USERNAME"), os.environ.get("FR24_PASSWORD")
    for wait in LOGIN_WAITS if username and password else ():
        await asyncio.sleep(wait)
        try:
            await fr24.login({"username": username, "password": password})
            return
        except Exception as e:
            code = getattr(getattr(e, "response", None), "status_code", "")
            print(f"FR24 login failed: {type(e).__name__} {code}")


async def _fetch(flight_id, login):
    from fr24 import FR24
    from fr24.json import PlaybackParams, playback
    async with FR24() as fr24:
        if login:
            await log_in(fr24)
        http = fr24.http
        response = await playback(http.client, PlaybackParams(flight_id=flight_id), http.json_headers, http.auth)
        return response, http.grpc_headers, await _fetch_timetable(http, flight_id, response) if login else {}


async def _fetch_timetable(http, flight_id, response):
    """Recordings leave out the scheduled times, but FR24's flight list has them, one year back with Gold.
    {} for flights without a timetable, like the military, or older ones."""
    from fr24.json import FlightListParams, flight_list
    try:
        flight = response.json()["result"]["response"]["data"]["flight"]
        number = ((flight.get("identification") or {}).get("number") or {}).get("default")
        last = max(p["timestamp"] for p in flight["track"])
        now = datetime.now(timezone.utc).timestamp()
        if not number or now - last > 366 * 86400:
            return {}
        until = int(last + 86400)
        for when in ([until, "now"] if until < now else ["now"]):
            answer = await flight_list(http.client, FlightListParams(flight=number, limit=100, timestamp=when),
                                       http.json_headers, http.auth)
            rows = ((answer.json().get("result") or {}).get("response") or {}).get("data") or []
            for row in rows:
                if row["identification"].get("id") == flight_id:
                    return {"scheduled": row["time"].get("scheduled") or {},
                            "delay_color": (row.get("status") or {}).get("icon"),
                            "departure": (row["time"].get("real") or {}).get("departure"),
                            "arrival": (row["time"].get("real") or {}).get("arrival")
                            or (row["time"].get("estimated") or {}).get("arrival")}
            if now - last > 7 * 86400:
                break
    except Exception as e:  # the card still works without, like a flight with no timetable
        print(f"Scheduled times not available: {type(e).__name__}")
    return {}


def distance(a, b):
    """Nautical miles between two (latitude, longitude) points."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 3440.065 * math.asin(min(1, math.sqrt(h)))


def diverted_to(flight):
    """The airport this flight goes to instead of its destination, or None."""
    status = ((flight.get("status") or {}).get("generic") or {}).get("status") or {}
    airports = flight.get("airport") or {}
    real, planned = airports.get("real") or {}, airports.get("destination") or {}
    if (status.get("diverted") or status.get("text") == "diverted") and real.get("code") and real["code"] != planned.get("code"):
        return real


def distances(flight, point):
    """(from the departure airport, to the arrival airport), or None if an airport is unknown.
    A diverted flight counts to the airport it's really going to."""
    here, result = (point["latitude"], point["longitude"]), []
    for which in ("origin", "destination"):
        airport = (flight.get("airport") or {}).get(which) or {}
        if which == "destination":
            airport = diverted_to(flight) or airport
        place = airport.get("position") or {}
        if place.get("latitude") is None or place.get("longitude") is None:
            return None
        result.append(distance((place["latitude"], place["longitude"]), here))
    return tuple(result)


async def _fetch_surroundings(moment, edges, headers):
    from fr24 import FR24, BoundingBox
    from fr24.grpc import LiveFeedPlaybackParams, live_feed_playback
    from fr24.proto import parse_data
    from fr24.proto.v1_pb2 import Icon, PlaybackResponse
    from fr24.static import fetch_airports
    south, north, west, east = edges
    traffic, airports = [], []
    async with FR24() as fr24:
        client = fr24.http.client
        # a view across the date line is two boxes
        for w, e in ([(west, east)] if west < east else [(west, 180), (-180, east)]):
            try:
                box = BoundingBox(south=south, north=north, west=w, east=e)
                response = await live_feed_playback(
                    client, LiveFeedPlaybackParams(bounding_box=box, timestamp=int(moment), hfreq=0), headers or fr24.http.grpc_headers)
                found = parse_data(response.content, PlaybackResponse).unwrap().live_feed_response.flights_list
                traffic += [{"id": f"{p.flightid:x}", "lat": p.lat, "lon": p.lon, "heading": p.track,
                             "icon": Icon.Name(p.icon) if p.icon in Icon.values() else "A320"}
                            for p in found if not p.on_ground]
            except Exception as e:  # FR24 only keeps this for a while, and the card works without it
                print(f"Nearby planes not available: {type(e).__name__}")
        try:
            airports = (await fetch_airports(client))["rows"]
        except Exception as e:
            print(f"Airports not available: {type(e).__name__}")
    print(f"Nearby planes: {len(traffic)}, airports: {len(airports)}")
    return traffic, airports


def fetch_flight(flight_id, login=True):
    """The whole recording. Logging in adds the serial number and age."""
    flight_id = flight_id.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{6,9}", flight_id):
        raise UserError("That doesn't look like a flight ID. It should look like 4333002e.")
    response, headers, timetable = asyncio.run(_fetch(flight_id, login))
    if response.status_code != 200:
        raise UserError(f"FR24 couldn't give me that flight (code {response.status_code}).")
    data = ((response.json().get("result") or {}).get("response") or {}).get("data") or {}
    flight = data.get("flight") or {}
    if not flight.get("track"):
        raise UserError("FR24 has no recording for that flight. The ID may be wrong or too old.")
    flight["track"].sort(key=lambda p: p["timestamp"])
    flight["timetable"] = timetable
    flight["grpc_headers"] = headers  # keeps the login for the nearby planes, so there's only one per card
    return flight


def feet(point):
    return (point.get("altitude") or {}).get("feet") or 0


def flight_span(flight):
    """(takeoff, landing) as timestamps. Landing is None while the flight is still in the air."""
    track = flight["track"]
    airborne = [p["timestamp"] for p in track if feet(p) > 0]
    takeoff = airborne[0] if airborne else track[0]["timestamp"]
    if (flight.get("status") or {}).get("live"):
        return takeoff, None
    return takeoff, landing_or_eta(flight) or (airborne or [track[-1]["timestamp"]])[-1]


def departure(flight):
    """When it took off. Recordings often start a few minutes in, so go back by how high it already was."""
    takeoff = flight_span(flight)[0]
    height = feet(point_at(flight["track"], takeoff))
    return takeoff - height / 1500 * 60 if height < 10000 else takeoff  # about 1,500 ft a minute


def clock(ts, with_date=False):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M" if with_date else "%H:%M")


def span_text(flight):
    takeoff, landing = flight_span(flight)
    long = (landing or flight["track"][-1]["timestamp"]) - takeoff >= 86400
    return f"{clock(takeoff, long)}–{clock(landing, long) if landing else 'now'} UTC"


def pick_moment(flight, when):
    """Turn '07:30' or '2026-12-31 07:30' (UTC) into a timestamp inside this flight. A timestamp stays as it is."""
    if isinstance(when, (int, float)):
        return when
    track = flight["track"]
    first, last = track[0]["timestamp"], track[-1]["timestamp"]
    live = (flight.get("status") or {}).get("live")
    if when and when.startswith("~"):  # from a button: the closest moment we have
        exact = datetime.strptime(when, "~%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()
        return min(max(exact, first), last)
    if not when:
        if live:
            return last
        raise UserError(f"That flight has landed, so pick a time. It ran {span_text(flight)}.")
    match = re.fullmatch(r"(?:(\d{4}-\d\d-\d\d)[ T])?(\d{1,2}):(\d\d)", when.strip())
    try:
        date, hour, minute = match.groups()
        time_of_day = timedelta(hours=int(hour), minutes=int(minute))
        if time_of_day >= timedelta(days=1) or int(minute) > 59:
            raise ValueError
        day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc) if date else None
    except (AttributeError, ValueError):
        raise UserError("Write the time like 07:30, or 2026-12-31 07:30 with the date.") from None
    if day:
        options = [(day + time_of_day).timestamp()]
    else:
        start = datetime.fromtimestamp(first, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        days = (last - int(start.timestamp())) // 86400 + 1
        options = [(start + timedelta(days=n) + time_of_day).timestamp() for n in range(days)]
    # a minute of slack, so the exact start and end shown by "info" both work
    options = [t for t in options if first - 60 <= t <= last + 60]
    if not options:
        raise UserError(f"That flight ran {span_text(flight)}. Pick a time in there.")
    if len(options) > 1:
        raise UserError(f"That flight passed {when} more than once. Add the date, like {clock(options[0], True)}.")
    return min(max(options[0], first), last)


def point_at(track, moment):
    """The last recorded position at or before this moment."""
    return [p for p in track if p["timestamp"] <= moment][-1]


def landing_or_eta(flight):
    status = (flight.get("status") or {}).get("generic") or {}
    if (status.get("status") or {}).get("type") != "arrival":
        return None
    return (status.get("eventTime") or {}).get("utc")


async def _fetch_airlines():
    from fr24 import FR24
    from fr24.static import fetch_airlines
    async with FR24() as fr24:
        return (await fetch_airlines(fr24.http.client))["rows"]


@functools.cache
def airline_from_callsign(callsign):
    """'DLH419' -> Lufthansa. Older recordings leave the airline out."""
    from airline_names import get_airline_name
    match = re.match(r"([A-Z]{3})\d", callsign or "")
    if not match:
        return None
    code = match.group(1)
    name = get_airline_name(code)
    if name == code:  # not in our own list: ask FR24's
        try:
            name = next((a["Name"] for a in asyncio.run(_fetch_airlines()) if a.get("ICAO") == code), None)
        except Exception as e:
            print(f"Airline list not available: {type(e).__name__}")
            return None
    return {"name": name} if name else None


def years_old(age, moment):
    """FR24 gives the plane's age today. For older flights, work it out from the build date ('May 2002')."""
    years = age.get("years")
    if years is None or datetime.now(timezone.utc).timestamp() - moment < 30 * 86400:
        return years
    try:
        built = datetime.strptime(age.get("date") or "", "%b %Y")
    except ValueError:
        return years
    day = datetime.fromtimestamp(moment, timezone.utc)
    return max((day.year - built.year) * 12 + day.month - built.month, 0) // 12


def card_inputs(flight, moment):
    """The replay in the shape card.render_card expects, frozen at this moment."""
    point = point_at(flight["track"], moment)
    ident, aircraft = flight.get("identification") or {}, flight.get("aircraft") or {}
    plane = aircraft.get("identification") or {}
    model = aircraft.get("model") or {}
    age = plane.get("age") or {}  # filled in only when logged in, like the serial number
    years = years_old(age, moment)
    details = {
        "squawk": str(point.get("squawk") or "").zfill(4), "identification": ident, "airline": flight.get("airline") or (
            None if flight.get("owner") else airline_from_callsign(ident.get("callsign"))), "owner": flight.get("owner"),
        "airport": {**(flight.get("airport") or {}), "diverted_to": diverted_to(flight)},
        "time": {"real": {"departure": (flight.get("timetable") or {}).get("departure") or departure(flight)}, "estimated": {"arrival": landing_or_eta(flight) or (flight.get("timetable") or {}).get("arrival")},
                 **(flight.get("timetable") or {}), "distances": distances(flight, point)},
        "aircraft": {"model": model, "hex": plane.get("modes"), "msn": plane.get("serialNo"),
                     "images": flight.get("aircraftImages") or {},
                     "age": None if years is None else f"{years} year{'' if years == 1 else 's'}",
                     "built": age.get("date")},
    }
    position = SimpleNamespace(
        id=f"{ident['id']:x}" if isinstance(ident.get("id"), int) else ident.get("id"), callsign=ident.get("callsign") or "", aircraft_code=model.get("code"),
        registration=plane.get("registration") or "", altitude=feet(point),
        vertical_speed=(point.get("verticalSpeed") or {}).get("fpm") or 0,
        latitude=point.get("latitude"), longitude=point.get("longitude"), heading=point.get("heading"))
    return position, details


def find_in_post(description, flight_id, model=None, origin=None):
    """(rank, viewers) of this flight in one top 10 post.

    Old posts have the ID as a plain number, and none at all for planes without a callsign.
    Those are matched by plane and departure city, if only one fits.
    """
    ids = rf"(?:{flight_id}|{int(flight_id, 16)})"
    exact, similar = [], []
    for entry in re.split(r"\n(?=`\d+\.`)", description or ""):
        rank, viewers = re.match(r"`(\d+)\.`", entry), re.search(r"([\d,]+) live", entry)
        if not rank or not viewers:
            continue
        found = int(rank.group(1)), int(viewers.group(1).replace(",", ""))
        if re.search(rf"(?:/|`){ids}(?:\)|`)", entry):
            exact.append(found)
        elif "**N/A**" in entry and "ID `" not in entry and model and origin and f"{model} · {origin} →" in entry:
            similar.append(found)
    return exact[0] if exact else similar[0] if len(similar) == 1 else None


def top10_at(flight_id, moment, model=None, origin=None):
    """(rank, viewers) from the top 10 post closest to this moment, or None."""
    token = os.environ.get("DISCORD_BOT_TOKEN")
    if not token or moment * 1000 < DISCORD_EPOCH_MS:  # no Discord yet back then
        return None
    try:
        r = requests.get(f"https://discord.com/api/v10/channels/{TOP10_CHANNEL}/messages",
                         params={"around": (int(moment * 1000) - DISCORD_EPOCH_MS) << 22, "limit": 10},
                         headers={"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (cards, 1.0)"},
                         timeout=15)
        r.raise_for_status()
        posts = [(abs(((int(m["id"]) >> 22) + DISCORD_EPOCH_MS) / 1000 - moment), m["embeds"][0])
                 for m in r.json() if m.get("embeds")]
    except Exception as e:  # the card is still worth making without the viewers bar
        print(f"Top 10 lookup failed: {type(e).__name__}")
        return None
    gap, post = min(posts, key=lambda p: p[0], default=(None, None))
    return find_in_post(post.get("description"), flight_id, model, origin) if post and gap <= TOP10_MAX_GAP else None


def city(airports, which):
    return ((((airports or {}).get(which) or {}).get("position") or {}).get("region") or {}).get("city")


def info_text(flight):
    position, details = card_inputs(flight, flight["track"][-1]["timestamp"])
    places = [city(details["airport"], k) or "N/A" for k in ("origin", "destination")]
    operator = (details["airline"] or details["owner"] or {}).get("name") or "Private owner"
    return "\n".join([
        f"{position.callsign or 'No callsign'} · {operator}",
        f"{details['aircraft']['model'].get('text') or position.aircraft_code} · {position.registration or 'N/A'}",
        f"{places[0]} → {places[1]}",
        f"Date: {clock(flight_span(flight)[0], True)[:10]}",
        f"Flight time: {span_text(flight)}",
        f"Highest: {max(feet(p) for p in flight['track']):,} ft",
    ])


def make_card(flight, when, path, top10="look up", only_card=False, own_photo=None, look=None, battery=None):
    """only_card: just the panel, without the map.
    top10: (rank, viewers), None for no viewers bar, or "look up" to ask the top 10 channel.
    own_photo: (picture, photographer or None) instead of FR24's.
    look: "blue" or "modern", otherwise the one the app had back then. battery: the tablet's, in percent."""
    moment = pick_moment(flight, when)
    position, details = card_inputs(flight, moment)

    def surroundings(edges):
        traffic, airports = asyncio.run(_fetch_surroundings(moment, edges, flight["grpc_headers"]))
        return [p for p in traffic if p["id"] != flight.get("replaces")], airports

    if look == "blue" or not look and moment < blue_card.UNTIL:
        blue_card.make(position, details, point_at(flight["track"], moment), flight["track"], moment,
                       surroundings, only_card, own_photo).save(path)
        return moment, None
    photo, credit = own_photo or card.fetch_photo(details)
    unnamed = not position.callsign
    if top10 == "look up":
        top10 = top10_at(position.id, moment, details["aircraft"]["model"].get("text") if unnamed else None,
                         city(details["airport"], "origin") if unnamed else None)
    map_picture = None
    if not only_card:
        edges = flight_map.view_edges(*flight_map.position_at(flight["track"], moment)[:2], margin=300)
        traffic, airports = surroundings(edges)
        map_picture = flight_map.draw_map(flight["track"], moment, position.aircraft_code, position.id, traffic, airports)
    card.render_card(position, details, photo, credit, top10, moment, map_picture, only_card, battery).save(path)
    return moment, top10


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["info", "card"])
    parser.add_argument("flight_id")
    parser.add_argument("time", nargs="?", help="UTC, like 07:30")
    parser.add_argument("--out", default="card.png")
    args = parser.parse_args()
    try:
        flight = fetch_flight(args.flight_id, login=args.command == "card")
        print(info_text(flight))
        if args.command == "card":
            moment, top10 = make_card(flight, args.time, args.out)
            print(f"{args.out}: {clock(moment, True)} UTC, top10={top10}")
            aircraft = card_inputs(flight, moment)[1]["aircraft"]
            print(f"serial={aircraft['msn']} age={aircraft['age']} built={aircraft['built']}")
    except UserError as e:
        raise SystemExit(str(e))


if __name__ == "__main__":
    main()
