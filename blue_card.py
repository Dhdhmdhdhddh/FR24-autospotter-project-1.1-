"""The card like the app looked until March 2017: blue, in a frame on the right. Copied from FR24's own 2014 tablet screenshot."""
import io
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFilter

import flight_map
from card import font

PIECES = Path(__file__).with_name("old_looks")
SIZE = (2560, 1600)  # drawn at the size of the real screenshot
MAP_TOP, MAP_BOTTOM = 112, 1504
RED, YELLOW = (240, 84, 24), (255, 218, 33)  # the chosen plane, the others
MIDDLE = 2169  # of the card
UNTIL = datetime(2017, 4, 1, tzinfo=timezone.utc).timestamp()  # flights from before this get the blue card
PLANE = (1304, 640)  # where the app keeps the plane on the map
CLOSEST, FARTHEST = 9.3, 6.5  # zoom; the closest one is from the real screenshot
PINNED = 2000  # how busy an airport has to be for a pin, in FR24's list; matches a 2014 playback around MH370
# flights where we know what FR24 really showed back then. MH370: from a 2014 screenshot and a recorded playback
KNOWN = {"2d81a27": {
    "photo": ("https://cdn.jetphotos.com/full/3/33625_1378597741.jpg", "Michael CYK", "Planespotters"),
    "ahead": False,  # no line ahead of the plane
    "model": "Boeing 777-2H6ER",
    "scheduled": {"departure": 1394210100, "arrival": 1394231400},
    "estimated": {"arrival": 1394212800},  # 01:20 makes no sense, but it's what FR24 showed; no countdown to it
    "zero_from": 1394212835,  # FR24 showed 0 ft for the last two positions, the recording says 35,000
    # the recording lacks these, so: (latitude, vertical speed, radar)
    "readings": [
        (2.93, 3072, "F-WMSA2"), (3.00, 3072, "F-WMSA2"), (3.08, 512, "F-WMSA2"), (3.16, 2560, "F-WMSA2"),
        (3.25, 2816, "F-WMSA2"), (3.35, 2304, "F-WMSA2"), (3.45, 2432, "F-WMSA2"), (3.55, 1920, "F-WMSA2"),
        (3.66, 2560, "F-WMSA2"), (3.77, 1536, "F-WMSA2"), (3.88, 1280, "F-WMSA2"), (4.00, 1536, "F-WMSA2"),
        (4.07, 1280, "F-WMSA2"), (4.22, 1280, "T-WMSA8"), (4.33, 1152, "T-WMKP2"), (4.46, 2176, "T-WMKP2"),
        (4.58, 1536, "T-WMKP2"), (4.70, 0, "T-WMKP2"), (4.79, 0, "T-WMKP2"), (4.94, 0, "F-WMKC1"),
        (5.04, 0, "T-WMKN1"), (5.17, -128, "T-WMKN1"), (5.29, -128, "F-WMKC1"), (5.39, 0, "T-WMKN1"),
        (5.53, -128, "F-WMKC1"), (5.65, 0, "F-WMKC1"), (6.97, 0, "F-WMKC1")]}}
LOOK = {"mapType": "terrain", "layerTypes": ["layerRoadmap"], "styles": [  # Google's colours of back then
    {"featureType": "water", "elementType": "geometry", "stylers": [{"color": "#b3d1ff"}]},
    {"featureType": "landscape", "elementType": "geometry", "stylers": [{"color": "#eeebdf"}]}]}
ZONES = {"Asia/Kuala_Lumpur": "MYT", "Asia/Singapore": "SGT", "Asia/Dubai": "GST"}  # newer lists only say "+08"


def fit(g, text, size, width, **style):
    while size > 12 and g.textlength(text, font(size, **style)) > width:
        size -= 1
    return font(size, **style)


def clock(ts, zone):
    if not ts:
        return "N/A"
    return f"{datetime.fromtimestamp(ts, ZoneInfo(zone)):%I:%M %p}".lstrip("0").lower()


def zone_name(airport, ts):
    zone = (airport.get("timezone") or {}).get("name") or "UTC"
    short = ZONES.get(zone) or datetime.fromtimestamp(ts, ZoneInfo(zone)).strftime("%Z")
    return zone, short if short.isalpha() else "UTC" + short.replace("+0", "+").replace("-0", "-")


def shadow_text(picture, xy, text, face, anchor="ls", fill="white"):
    """White text with the app's soft dark shadow."""
    layer = Image.new("L", picture.size)
    ImageDraw.Draw(layer).text((xy[0], xy[1] + 2), text, font=face, fill=150, anchor=anchor)
    box = layer.getbbox()
    if box:
        box = (box[0] - 6, box[1] - 6, box[2] + 6, box[3] + 6)
        picture.paste((10, 40, 70), box[:2], layer.crop(box).filter(ImageFilter.GaussianBlur(1.5)))
    ImageDraw.Draw(picture).text(xy, text, font=face, fill=fill, anchor=anchor)


def pick_photo(images, moment):
    """The newest photo that was already on JetPhotos at this moment, or else FR24's first one, or None.
    FR24 hands out today's photos, even for old flights, but the address ends with the time of upload:
    .../70324_1394379298.jpg"""
    def uploaded(image):
        found = re.search(r"_(\d{9,10})(?:_tb)?\.jpg", image.get("src") or "")
        return int(found[1]) if found else moment + 1
    return max((i for i in images if uploaded(i) <= moment), key=uploaded, default=images[0] if images else None)


def fetch_photo(images, moment):
    """(photo, photographer), or (None, None)."""
    image = pick_photo(images, moment)
    if not image:
        return None, None
    try:
        r = requests.get(image["src"], timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        photo = Image.open(io.BytesIO(r.content)).convert("RGB")
    except Exception as e:
        print(f"Photo download failed: {type(e).__name__}")
        return None, None
    # without JetPhotos' own strip at the bottom, because the card draws one itself
    return photo.crop((0, 0, photo.width, round(photo.height * 0.945))), image.get("copyright") or "Unknown photographer"


def pick_zoom(here, airports):
    """As close as the app, or further out until the departure or arrival airport is on the screen."""
    x, y = flight_map.to_world(*here)
    for step in range(round((CLOSEST - FARTHEST) * 10) + 1):
        zoom = CLOSEST - step / 10
        k = 2 ** (zoom - flight_map.ZOOM)
        for airport in airports:
            place = airport.get("position") or {}
            if place.get("latitude") is None:
                continue
            ax, ay = flight_map.to_world(place["latitude"], place["longitude"])
            dx = (ax - x + flight_map.WORLD / 2) % flight_map.WORLD - flight_map.WORLD / 2
            if 40 < PLANE[0] + dx * k < 1750 and 90 < PLANE[1] + (ay - y) * k < 1290:
                return zoom
    return 8


def draw_photo(out, photo, credit, site):
    """site: where the photo comes from. FR24 used Planespotters until it bought JetPhotos in 2015."""
    w, h = 672, 448
    if photo:
        scale = max(w / photo.width, h / photo.height)
        cw, ch = min(w / scale, photo.width), min(h / scale, photo.height)  # min: rounding can go over the edge
        x, y = (photo.width - cw) / 2, (photo.height - ch) / 2
        out.paste(photo.convert("RGB").resize((w, h), Image.LANCZOS, box=(x, y, x + cw, y + ch)), (1833, 159))
    else:
        ImageDraw.Draw(out).rectangle([1833, 159, 2504, 606], fill="#c9d3da")
    g = ImageDraw.Draw(out)
    g.rectangle([1833, 607, 2504, 621], fill="black")
    if credit:
        g.text((1838, 614), f"Photo Copyright © {credit}", font=font(15, True), fill="white", anchor="lm")
        if site == "Planespotters":
            out.paste(Image.open(PIECES / "planespotters.png"), (2306, 607))
        else:
            g.text((2500, 614), site, font=font(15, True), fill="white", anchor="rm")


def draw_label(out, number, callsign, airline):
    g = ImageDraw.Draw(out)
    big, small, line = font(36, True), font(23.5), font(27)
    width = max(17 + g.textlength(number, big) + 12 + g.textlength(callsign, small) + 33, 17 + g.textlength(airline, line) + 33)
    right = round(1809 + width)
    shade = Image.new("L", out.size)
    ImageDraw.Draw(shade).rectangle([1809, 152, right + 2, 237], fill=120)
    box = (1809, 146, right + 10, 246)
    out.paste((0, 0, 0), box[:2], shade.crop(box).filter(ImageFilter.GaussianBlur(3)))
    for y in range(150, 234):
        v = round(36 - 24 * (y - 150) / 84)
        g.line([(1809, y), (right, y)], fill=(v, v, v))
    g.text((1825, 189), number, font=big, fill="white", anchor="ls")
    g.text((1825 + g.textlength(number, big) + 12, 189), callsign, font=small, fill="white", anchor="ls")
    g.text((1826, 222), airline, font=line, fill="white", anchor="ls")


def draw_route(out, details, moment):
    """Airports, times and the progress bar."""
    g = ImageDraw.Draw(out)
    airports = [details["airport"].get(k) or {} for k in ("origin", "destination")]
    codes = [(a.get("code") or {}).get("iata") or "N/A" for a in airports]
    cities = [((a.get("position") or {}).get("region") or {}).get("city") or "" for a in airports]
    big = font(53.5, True)
    widths = [g.textlength(c, big) for c in codes]
    takeoff, arrow, landing = (Image.open(PIECES / f"{n}.png") for n in ("takeoff", "arrow", "landing"))
    x = round(MIDDLE - (52 + 24 + widths[0] + 30 + arrow.width + 30 + widths[1] + 26 + landing.width) / 2)
    out.paste(takeoff, (x, 655))
    x += 52 + 24
    for n in (0, 1):
        shadow_text(out, (x, 684), codes[n], big)
        shadow_text(out, (x + widths[n] / 2, 714), cities[n], font(24.5, True), "ms")
        x += round(widths[n])
        if n == 0:
            out.paste(arrow, (x + 30, 642))
            x += 30 + arrow.width + 30
    out.paste(landing, (x + 26, 652))

    times = details["time"]
    planned, real, due = times.get("scheduled") or {}, times.get("real") or {}, times.get("estimated") or {}
    for middle, airport, parts in ((2049, airports[0], (("STD", planned.get("departure")), ("ATD", real.get("departure")))),
                                   (2303, airports[1], (("STA", planned.get("arrival")), ("ETA", due.get("arrival"))))):
        zone, short = zone_name(airport, moment)
        g.line([(middle - 1, 721), (middle - 1, 785)], fill=(36, 96, 148))
        g.line([(middle, 721), (middle, 785)], fill=(86, 152, 204))
        for side, (name, ts) in enumerate(parts):
            value, head, tail, face = clock(ts, zone), font(20.5, True), font(20.5), font(25.5, True)
            head_w = g.textlength(name + " ", head)
            width = max(g.textlength(value, face), head_w + g.textlength(f"({short})", tail))
            left = middle + 12 if side else middle - 13 - width
            g.text((left, 744), name, font=head, fill="#b9e2f7", anchor="ls")
            g.text((left + head_w, 744), f"({short})", font=tail, fill="#b9e2f7", anchor="ls")
            shadow_text(out, (left, 779), value, face)

    flown, to_go = times.get("distances") or (None, None)
    share = flown / (flown + to_go) if flown is not None and flown + to_go else 0
    end = 1820 + 693 * share

    def rows(y):  # (blue, grey) of each line of the bar, from the real one
        if y < 797:
            t = (y - 790) / 6
            return tuple(round(a + (b - a) * t) for a, b in ((85, 56), (163, 124), (204, 173))), (225, 225, 225)
        if y == 797:
            return (116, 184, 216), (235, 235, 235)
        if y < 823:
            t = (y - 798) / 24
            return tuple(round(a + (b - a) * t) for a, b in ((88, 48), (167, 112), (208, 163))), (218 - round(22 * t),) * 3
        return (40, 103, 155), (188, 188, 188)

    for y in range(790, 837):
        blue, grey = rows(y)
        slant = (797 - y) * 28 / 7 if y < 797 else 0  # the top side leans back
        left, right, stop = 1820 + slant * 0.8, 2513 - slant, max(end - slant, 1820 + slant * 0.8)
        g.line([(left, y), (right, y)], fill=grey)
        if share:
            g.line([(left, y), (min(stop, right), y)], fill=blue)
    face = font(23, True)
    real_start, arrival = real.get("departure"), due.get("arrival")
    countdown = details["time"].get("countdown", True)

    def span(seconds):
        return f"{int(seconds) // 3600:02}:{int(seconds) % 3600 // 60:02}"
    if flown is not None:
        shadow_text(out, (1831, 829), f"{flown * 1.852:.0f} km" + (f" ({span(moment - real_start)} ago)" if real_start else ""), face)
        shadow_text(out, (2508, 829), f"{to_go * 1.852:.0f} km" + (f" (in {span(arrival - moment)})" if countdown and arrival and arrival > moment else ""), face, "rs")


def draw_table(out, flight, details, climb, radar):
    g = ImageDraw.Draw(out)
    plane = details["aircraft"]

    def cell(x, y, label, value, extra=None, right=2204):
        width = right - x
        g.text((x, y), label, font=font(26), fill="#555555", anchor="ls")
        g.text((x, y + 43), value, font=fit(g, value, 38, width, bold=True), fill="black", anchor="ls")
        if extra:
            g.text((right, y), extra, font=font(26), fill="#666666", anchor="rs")
    model = plane.get("model") or {}
    feet, knots = flight.altitude, flight.ground_speed
    cell(1906, 868, "Aircraft", model.get("text") or "N/A", model.get("code"), 2518)
    cell(1906, 951, "Registration", flight.registration or "N/A")
    cell(2220, 951, "ModeS", plane.get("hex") or "N/A", right=2518)
    cell(1906, 1036, "Altitude", f"{feet} ft", f"{feet * 0.3048:.0f} m")
    cell(2220, 1036, "Vertical speed", "N/A" if climb is None else f"{climb} fpm", right=2518)
    cell(1906, 1119, "Speed", f"{knots} kts", f"{knots * 1.852:.0f} km/h")
    cell(2220, 1119, "Track", f"{flight.heading}°", right=2518)
    cell(1906, 1202, "Latitude", f"{flight.latitude:.4f}")
    cell(2220, 1202, "Longitude", f"{flight.longitude:.4f}", right=2518)
    cell(1906, 1287, "Radar", radar or "N/A")
    cell(2220, 1287, "Squawk", flight.squawk or "N/A", right=2518)


def draw_map(street_map, zoom, track, moment, details, spot, type_code, traffic=(), airports=(), ahead=True):
    """(the street map with the paths, airports and planes, how many planes are on the screen)

    ahead: the straight line on to the destination, like the app drew it.
    """
    picture = street_map.convert("RGB")
    k = 256 * 2 ** zoom / flight_map.WORLD
    lat, lon, heading, feet = flight_map.position_at(track, moment)
    (mlat, mlon), (mx, my) = spot
    home = flight_map.to_world(mlat, mlon)

    def place(la, lo):
        x, y = flight_map.to_world(la, lo)
        x = (x - home[0] + flight_map.WORLD / 2) % flight_map.WORLD - flight_map.WORLD / 2  # the short way round
        return mx + x * k, my + (y - home[1]) * k
    here = place(lat, lon)
    big = Image.new("RGBA", (picture.width * 2, picture.height * 2), (0, 0, 0, 0))
    g = ImageDraw.Draw(big)
    ends = [(a.get("position") or {}) for a in (details["airport"].get(n) or {} for n in ("origin", "destination"))]
    ends = [place(p["latitude"], p["longitude"]) if p.get("latitude") is not None else None for p in ends]
    points = [(*place(p["latitude"], p["longitude"]), p["altitude"]["feet"]) for p in track if p["timestamp"] <= moment] + [(*here, feet)]
    if ahead and ends[1]:
        points.append((*ends[1], feet))
    for (x1, y1, _), (x2, y2, height) in zip(points, points[1:]):
        g.line([(x1 * 2, y1 * 2), (x2 * 2, y2 * 2)], fill=flight_map.height_color(height), width=6)
    line = big.convert("RGBa").resize(picture.size, Image.LANCZOS).convert("RGBA")
    picture.paste(line, (0, 0), line)
    grow = 1.28
    pin = flight_map.pin_picture()
    pin = pin.resize((round(48 * grow), round(48 * grow)), Image.LANCZOS)
    for end in [place(a["lat"], a["lon"]) for a in airports] + ends:
        if end and -60 < end[0] < picture.width + 60 and -60 < end[1] < picture.height + 60:
            picture.paste(pin, (round(end[0] - 20 * grow), round(end[1] - 42 * grow)), pin)
    planes = [(*place(p["lat"], p["lon"]), p["icon"], p["heading"], YELLOW) for p in sorted(traffic, key=lambda p: -p["lat"])]
    for x, y, icon, course, color in planes + [(*here, flight_map.icon_for(type_code), heading, RED)]:
        if -60 < x < picture.width + 60 and -60 < y < picture.height + 60:
            plane = flight_map.plane_picture(icon, course, color)
            plane = plane.resize((round(84 * grow),) * 2, Image.LANCZOS)
            picture.paste(plane, (round(x - plane.width / 2), round(y - plane.height / 2)), plane)
    shown = sum(0 <= x < picture.width and 0 <= y < picture.height for x, y, *_ in planes) + 1
    return picture, shown


def render(flight, details, photo, credit, moment, track, street_map, zoom, spot, map_credit, climb=None, radar=None, site="JetPhotos", traffic=(), airports=(),
           tracked=None, ahead=True):
    """tracked: how many planes FR24 followed worldwide, for the counter at the bottom."""
    out = Image.new("RGB", SIZE, "black")
    picture, shown = draw_map(street_map, zoom, track, moment, details, spot, flight.aircraft_code, traffic, airports, ahead)
    out.paste(picture, (0, MAP_TOP))
    if map_credit:
        logo = Image.open(Path(__file__).with_name("google_logo.png"))
        logo = logo.resize((round(logo.width * 1.28), round(logo.height * 1.28)), Image.LANCZOS)
        out.paste(logo, (14, 1448), logo)
        ImageDraw.Draw(out).text((2549, 1497), map_credit, font=font(23), fill="black", anchor="rs")
    if tracked:
        ImageDraw.Draw(out).text((1280, 1470), f"{shown} / {tracked:,}", font=font(31), fill=(50, 50, 50), anchor="ms")
    frame = Image.open(PIECES / "blue_template.png")
    out.paste(frame, (0, 0), frame)
    draw_photo(out, photo, credit, site)
    draw_label(out, flight.number or flight.callsign, flight.callsign if flight.number else "", (details.get("airline") or {}).get("name") or "")
    draw_route(out, details, moment)
    draw_table(out, flight, details, climb, radar)
    return out.resize((2000, 1250), Image.LANCZOS)


def make(position, details, point, track, moment, surroundings, only_card=False):
    """The finished card. surroundings: asks FR24 for (nearby planes, airports) inside (south, north, west, east)."""
    position.number = ((details["identification"].get("number") or {}).get("default")) or ""
    position.ground_speed, position.squawk = (point.get("speed") or {}).get("kts") or 0, point.get("squawk")
    lat, lon = flight_map.position_at(track, moment)[:2]
    zoom = pick_zoom((lat, lon), [details["airport"].get(k) or {} for k in ("origin", "destination")])
    size = (SIZE[0], MAP_BOTTOM - MAP_TOP)
    street_map, traffic, airports = None, (), ()
    if not only_card:
        k = 2 ** (zoom - flight_map.ZOOM)
        x, y = flight_map.to_world(lat, lon)
        north, west = flight_map.to_lat_lon(x - (PLANE[0] + 60) / k, y - (PLANE[1] + 60) / k)
        south, east = flight_map.to_lat_lon(x + (size[0] - PLANE[0] + 60) / k, y + (size[1] - PLANE[1] + 60) / k)
        traffic, airports = surroundings((south, north, west, east))
        traffic = [p for p in traffic if p["id"] != position.id]
        busy = PINNED * max(1, 6 ** (7.9 - zoom))  # fewer pins when more of the world is on the screen
        airports = [a for a in airports if (a.get("size") or 0) >= busy]
        street_map = flight_map.google_map(lat, lon, size, PLANE, zoom, **LOOK)
    picture, map_credit = street_map or (Image.new("RGB", size, "#e5e3df"), "")
    images, site = (details["aircraft"]["images"] or {}).get("large") or [], "JetPhotos"
    climb, radar = (point.get("verticalSpeed") or {}).get("fpm"), None
    known = KNOWN.get(position.id) or {}
    if known:
        src, photographer, site = known["photo"]
        images = [{"src": src, "copyright": photographer}]
        details["aircraft"]["model"] = {**details["aircraft"]["model"], "text": known["model"]}
        details["time"].update(scheduled=known["scheduled"], estimated=known["estimated"], countdown=False)
        if point["timestamp"] >= known["zero_from"]:
            position.altitude = 0
        nearest = min(known["readings"], key=lambda reading: abs(reading[0] - point["latitude"]))
        if abs(nearest[0] - point["latitude"]) < 0.1 or point["latitude"] > 5.6:  # nothing changed anymore after that
            _, climb, radar = nearest
    photo, credit = fetch_photo(images, moment)
    screen = render(position, details, photo, credit, moment, track, picture, zoom, ((lat, lon), PLANE), map_credit,
                    climb=climb, radar=radar, traffic=traffic, airports=airports, site=site,
                    ahead=known.get("ahead", True))
    return screen.crop((1401, 93, 1986, 1141)) if only_card else screen
