"""/customcardmake: a card where everything can be made up, with a real flight as the base if you give its ID.

It builds or changes a recording in the shape replay.fetch_flight returns, so the cards themselves are drawn as always.
"""
import asyncio
import math
import re
from datetime import datetime, timezone

import replay
from aircraft_names import AIRCRAFT_NAMES
from replay import UserError

DAY = 86400
# common types that aren't in the bot's own list, for when only a type code is given
MORE_NAMES = {
    "A319": "Airbus A319", "A320": "Airbus A320", "A321": "Airbus A321", "A19N": "Airbus A319neo",
    "A20N": "Airbus A320neo", "A21N": "Airbus A321neo", "BCS1": "Airbus A220-100", "BCS3": "Airbus A220-300",
    "A332": "Airbus A330-200", "A333": "Airbus A330-300", "A339": "Airbus A330-900neo", "A343": "Airbus A340-300",
    "A346": "Airbus A340-600", "A359": "Airbus A350-900", "A35K": "Airbus A350-1000", "A388": "Airbus A380-800",
    "B737": "Boeing 737-700", "B738": "Boeing 737-800", "B739": "Boeing 737-900", "B38M": "Boeing 737 MAX 8",
    "B39M": "Boeing 737 MAX 9", "B752": "Boeing 757-200", "B753": "Boeing 757-300", "B763": "Boeing 767-300",
    "B764": "Boeing 767-400", "B772": "Boeing 777-200", "B77L": "Boeing 777-200LR", "B773": "Boeing 777-300",
    "B77W": "Boeing 777-300ER", "B788": "Boeing 787-8 Dreamliner", "B789": "Boeing 787-9 Dreamliner",
    "B78X": "Boeing 787-10 Dreamliner", "MD11": "McDonnell Douglas MD-11", "E190": "Embraer E190", "E75L": "Embraer E175",
    "AT76": "ATR 72-600", "DH8D": "De Havilland Canada Dash 8-400", "C130": "Lockheed C-130 Hercules",
    "C30J": "Lockheed Martin C-130J Hercules", "C17": "Boeing C-17A Globemaster III", "A225": "Antonov An-225 Mriya",
    "C172": "Cessna 172 Skyhawk", "GLF6": "Gulfstream G650",
}


async def _look_up(registration, want_airports):
    """(what FR24 knows about this plane or None, its airport list)."""
    from fr24 import FR24
    from fr24.json import FlightListParams, flight_list
    from fr24.static import fetch_airports
    plane, airports = None, []
    async with FR24() as fr24:
        http = fr24.http
        if registration:
            await replay.log_in(fr24)  # for the serial number and age
            try:
                answer = await flight_list(http.client, FlightListParams(reg=registration, limit=1, timestamp="now"),
                                           http.json_headers, http.auth)
                found = (answer.json().get("result") or {}).get("response") or {}
                if found.get("aircraftInfo"):
                    images = found.get("aircraftImages") or [{}]
                    plane = {**found["aircraftInfo"], "images": images[0].get("images") or {}}
            except Exception as e:
                print(f"Plane not looked up: {type(e).__name__}")
        if want_airports:
            try:
                airports = (await fetch_airports(http.client))["rows"]
            except Exception as e:
                print(f"Airports not available: {type(e).__name__}")
                raise UserError("FR24 didn't give me its airport list. Try again in a minute.") from None
    return plane, airports


def find_airport(text, airports):
    """'ZRH' or 'LSZH' -> the airport in the shape a recording has it. Anything else is a made-up one without a
    place on the map: 'MOON Crater City' -> MOON in Crater City. A name after a real code replaces its city."""
    code, _, city = text.partition(" ")
    code, city = code.upper(), city.strip()
    a = next((a for a in airports if code in (a["iata"], a["icao"])), None)
    if not a:
        return {"name": city or code, "code": {"iata": code, "icao": code}, "position": {"region": {"city": city or code}}}
    return {"name": a["name"], "code": {"iata": a["iata"], "icao": a["icao"]}, "timezone": a["timezone"],
            "position": {"latitude": a["lat"], "longitude": a["lon"], "region": {"city": city or a["city"]}}}


def number(options, name, what):
    """Any whole number from a box, or None if it was left empty. '35,000 ft' works too."""
    text = options.get(name)
    if not text:
        return None
    match = re.fullmatch(r"([+-]?\d{1,15})(\.\d+)?\s*(ft|kts|kt|fpm|%|°)?", text.replace(",", "").strip(), re.I)
    if not match:
        raise UserError(f"{what} has to be a number.")
    return int(match.group(1))


def pair_of_times(text, what):
    """'11:05 13:10' or '11:05 AM 1:10 PM' -> two times of day in seconds. The second one may be missing."""
    times = [(int(h) % 12 + 12 * (half.lower() == "p") if half else h, m) for h, m, half in
             re.findall(r"(?<!\d)(\d{1,2}):(\d\d)(?!\d)(?:\s*([ap])\.?m\b)?", text or "", re.I)]
    if text and not (1 <= len(times) <= 2 and all(int(h) < 24 and int(m) < 60 for h, m in times)):
        raise UserError(f"Write {what} like 11:05 13:10, departure first. It's in UTC.")
    seconds = [int(h) * 3600 + int(m) * 60 for h, m in times]
    return (seconds + [None, None])[:2]


def nearest(time_of_day, moment):
    """The timestamp with this UTC time of day that is closest to the moment."""
    return moment + (time_of_day - moment % DAY + DAY / 2) % DAY - DAY / 2


def last_before(time_of_day, moment):
    return moment - (moment - time_of_day) % DAY


def next_after(time_of_day, moment):
    return moment + (time_of_day - moment) % DAY


def spot(airport):
    place = (airport or {}).get("position") or {}
    return (place["latitude"], place["longitude"]) if place.get("latitude") is not None else None


def along(a, b, part):
    """The point this far along the shortest way from a to b, as FR24 flies it over the globe."""
    def vector(p):
        la, lo = map(math.radians, p)
        return math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)
    angle = replay.distance(a, b) / 3440.065
    if angle < 1e-6:
        return a
    ka, kb = math.sin((1 - part) * angle) / math.sin(angle), math.sin(part * angle) / math.sin(angle)
    x, y, z = (ka * i + kb * j for i, j in zip(vector(a), vector(b)))
    return math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x))


def bearing(a, b):
    (la1, lo1), (la2, lo2) = (map(math.radians, p) for p in (a, b))
    return round(math.degrees(math.atan2(math.sin(lo2 - lo1) * math.cos(la2), math.cos(la1) * math.sin(la2)
                                         - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)))) % 360


def made_up_track(start, here, heading, altitude, speed, took_off, moment):
    """A straight flight from the departure airport to here, climbing on the way."""
    flown = replay.distance(start, here)
    track = []
    for i in range(60 if flown > 1 else 0):
        place = along(start, here, i / 60)
        feet = min(altitude, 1500 + round(flown * i / 60 * 250))
        track.append({"latitude": place[0], "longitude": place[1], "altitude": {"feet": feet}, "speed": {"kts": speed},
                      "heading": bearing(place, here), "verticalSpeed": {"fpm": 0}, "squawk": "",
                      "timestamp": took_off + (moment - took_off) * i / 60})
    return track


def read_position(text):
    if not text:
        return None
    match = re.fullmatch(r"\s*(-?\d{1,2}(?:\.\d+)?)[,\s]+(-?\d{1,3}(?:\.\d+)?)\s*", text)
    if not match or abs(float(match.group(1))) > 85 or abs(float(match.group(2))) > 180:
        raise UserError("Write the position like 47.45, 8.56 (latitude, longitude).")
    return float(match.group(1)), float(match.group(2))


def made_up_moment(text):
    now = datetime.now(timezone.utc)
    if not text:
        return now.timestamp() // 60 * 60
    for form in ("%Y-%m-%d %H:%M", "%H:%M"):
        try:
            when = datetime.strptime(text.strip().replace("T", " "), form)
        except ValueError:
            continue
        if form == "%H:%M":
            when = when.replace(year=now.year, month=now.month, day=now.day)
        return when.replace(tzinfo=timezone.utc).timestamp()
    raise UserError("Write the time like 07:30, or 2026-12-31 07:30 with the date.")


def read_viewers(text):
    """'1 6771' or '#1, 6,771' -> (rank, viewers). Only the viewers: rank 1. 'none' -> None, empty -> 'look up'."""
    if not text:
        return "look up"
    if text.strip().lower() in ("none", "no", "-"):
        return None
    if re.fullmatch(r"-?\d{1,15}|-?\d{1,3}(,\d{3})+", text.strip()):
        return 1, int(text.replace(",", ""))
    match = re.fullmatch(r"\s*#?(-?\d{1,15})[\s,/]+(-?\d[\d,.]{0,20})\s*", text)
    if not match:
        raise UserError("Write the viewers like 6771, or 2 6771 with the rank first.")
    return int(match.group(1)), int(re.sub(r"[,.]", "", match.group(2)))


def prepare(flight_id, when, options):
    """(flight, moment, top10, battery) for replay.make_card."""
    o = {k: str(v).strip() for k, v in options.items() if str(v or "").strip()}
    altitude = number(o, "altitude", "The altitude")
    speed = number(o, "speed", "The speed")
    climb = number(o, "vertical_speed", "The vertical speed")
    heading = number(o, "heading", "The heading")
    battery = number(o, "battery", "The battery")
    squawk, place = o.get("squawk"), read_position(o.get("position"))
    planned, real = pair_of_times(o.get("scheduled"), "the scheduled times"), pair_of_times(o.get("actual"), "the actual times")
    top10 = read_viewers(o.get("viewers"))

    base = replay.fetch_flight(flight_id) if flight_id else None
    moment = replay.pick_moment(base, when) if base else made_up_moment(when)
    registration = o.get("registration", "").upper()
    old_plane = ((base or {}).get("aircraft") or {}).get("identification") or {}
    new_plane = registration and registration != old_plane.get("registration")
    known, airports = asyncio.run(_look_up(registration if new_plane else None,
                                           any(o.get(k) for k in ("from", "to", "diverted_to"))))

    flight = base or {"identification": {"id": "custom"}, "aircraft": {}, "airport": {}, "status": {}, "track": [],
                      "timetable": {}, "grpc_headers": None}

    # who
    ident = flight["identification"]
    if o.get("callsign"):
        ident["callsign"] = o["callsign"].upper()
    if o.get("flight_number"):
        ident["number"] = {"default": o["flight_number"].upper()}

    if not ident.get("callsign"):  # the app shows something there for every plane
        ident["callsign"] = (ident.get("number") or {}).get("default") or registration.replace("-", "") or "N/A"

    # the plane
    if new_plane:
        known = known or {}
        flight["aircraft"] = {"model": known.get("model") or (flight.get("aircraft") or {}).get("model") or {},
                              "identification": {"registration": registration, "modes": known.get("hex"),
                                                 "serialNo": known.get("serialNo"), "age": known.get("age") or {}}}
        if not base:  # a real flight keeps its own photo and airline
            flight["aircraftImages"] = known.get("images") or {}
            if known.get("airline"):
                flight["airline"], flight["owner"] = known["airline"], known.get("owner")
    plane = flight["aircraft"]
    if o.get("type"):
        code = o["type"].upper()
        plane["model"] = {"code": code, "text": AIRCRAFT_NAMES.get(code) or MORE_NAMES.get(code, code)}
    if o.get("model"):
        plane["model"] = {**(plane.get("model") or {}), "text": o["model"]}
    if not base:
        plane["model"] = plane.get("model") or {"code": "A320", "text": "Airbus A320"}
    if o.get("airline"):
        flight["airline"], flight["owner"] = {"name": o["airline"]}, None

    # where
    ends = flight["airport"] = dict(flight.get("airport") or {})
    for box, which in (("from", "origin"), ("to", "destination")):
        if o.get(box):
            ends[which] = find_airport(o[box], airports)
    if o.get("diverted_to"):
        ends["real"] = find_airport(o["diverted_to"], airports)
    elif o.get("to"):
        ends["real"] = None
    status = flight["status"] = dict(flight.get("status") or {})
    if o.get("diverted_to"):
        status["generic"] = {**(status.get("generic") or {}), "status": {"text": "diverted", "type": "arrival", "diverted": "yes"}}

    start, end = spot(ends.get("origin")), spot(ends.get("real") or ends.get("destination"))
    point = dict(replay.point_at(flight["track"], moment)) if base else {
        "altitude": {"feet": 35000}, "speed": {"kts": 450}, "verticalSpeed": {"fpm": 0}, "squawk": ""}
    if base and not place:
        now = replay.flight_map.position_at(flight["track"], moment)
        here = now[:2]
        point["heading"] = now[2]
    else:
        here = place or (along(start, end, 0.5) if start and end else start or end or (0, 0))  # (0, 0): off Africa
        point["heading"] = bearing(here, end) if end and end != here else bearing(start, here) if start else 0
    point.update(latitude=here[0], longitude=here[1], timestamp=moment)
    for value, key, unit in ((altitude, "altitude", "feet"), (speed, "speed", "kts"), (climb, "verticalSpeed", "fpm")):
        if value is not None:
            point[key] = {**(point.get(key) or {}), unit: value}
    if heading is not None:
        point["heading"] = heading  # even 999
    else:
        point["heading"] = round(point["heading"]) % 360
    if squawk:
        point["squawk"] = squawk
    knots = point["speed"]["kts"] or 0

    # when
    table = flight["timetable"] = dict(flight.get("timetable") or {})
    new_way = not base or place or o.get("from")
    if real[0] is not None:
        table["departure"] = last_before(real[0], moment)
    elif base:
        table["departure"] = table.get("departure") or replay.departure(base)  # before the height is changed
    else:
        table["departure"] = moment - max((replay.distance(start, here) / max(knots, 100) * 3600 if start else 3600) + 600, 300)
    if real[1] is not None:
        arrival = next_after(real[1], moment)
    elif not base or place or o.get("to") or o.get("diverted_to"):
        arrival = moment + replay.distance(here, end) / max(knots, 100) * 3600 + 300 if end else moment + 3600 if ends.get("destination") else None
    else:
        arrival = None
    if arrival:
        table["arrival"] = arrival
        generic = status.get("generic") or {}
        status["generic"] = {"status": {**(generic.get("status") or {}), "type": "arrival"}, "eventTime": {"utc": arrival}}
    if planned[0] is not None:
        leaves = nearest(planned[0], table.get("departure") or moment)
        if planned[1] is not None:
            lands = next_after(planned[1], leaves)
        else:  # only the departure was given: as long as the flight really takes
            took_off, landed = table.get("departure"), table.get("arrival") or replay.landing_or_eta(flight)
            lands = leaves + (round((landed - took_off) / 300) * 300 if took_off and landed and landed > took_off else 7200)
        table["scheduled"] = {"departure": leaves, "arrival": lands}
    elif not base and o.get("flight_number") and arrival:  # airline flights always have these
        table["scheduled"] = {"departure": table["departure"] // 300 * 300 - 300, "arrival": arrival // 300 * 300 + 300}
    due = (table.get("scheduled") or {}).get("arrival")
    if due and table.get("arrival") and (arrival or planned[0] is not None):
        late = table["arrival"] - due
        table["delay_color"] = "green" if late < 15 * 60 else "yellow" if late < 45 * 60 else "red"

    # the line on the map
    if new_way:
        took_off = min(table.get("departure") or moment - 3600, moment - 60)
        track = made_up_track(start, here, point["heading"], replay.feet(point), knots, took_off, moment) if start else []
    else:
        track = [p for p in flight["track"] if p["timestamp"] < moment]
    flight["track"] = track + [point] + ([p for p in flight["track"] if p["timestamp"] > moment] if not new_way else [])

    if base and (place or o.get("type") or new_plane):  # the real plane shouldn't fly next to ours
        flight["replaces"] = f"{ident['id']:x}" if isinstance(ident["id"], int) else ident["id"]
        ident["id"] = "custom"
    if top10 == "look up" and ident["id"] == "custom":
        top10 = None
    return flight, moment, top10, battery
