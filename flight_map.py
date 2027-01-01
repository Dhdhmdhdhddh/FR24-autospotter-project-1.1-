"""The map side of the card: Google satellite map, flight path, airports, nearby planes and the plane itself."""
import colorsys
import io
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter

from card import font

WIDTH, HEIGHT = 1419, 1250  # the map area on the card
PLANE_X, PLANE_Y = 419, 622  # the app keeps the plane mid-screen, which is left of centre in the map area
ZOOM = 9.737  # measured from the app: this much of the world fits on the screen
WORLD = 256 * 2 ** ZOOM  # card pixels around the whole world
GOOGLE = "https://tile.googleapis.com"
GOOGLE_LOGO = Path(__file__).with_name("google_logo.png")
PLANE_ICONS = Path(__file__).with_name("plane_icons")  # shapes from FR24's own icon sheet, nose up
ICON_SCALE = 0.37  # sheet pixels -> card pixels, measured from the app
# FR24 icon names without a shape of their own on the sheet -> the closest one
SAME_ICON = {"B738": "A320", "B736": "A320", "A346": "A343", "C303": "C206", "SI2": "ASW20"}
UPRIGHT = {"BALL", "SLEI"}  # these don't turn with their heading
ORANGE, YELLOW = (250, 91, 15), (247, 205, 35)  # the chosen plane, the others
PIN_BLUE = (48, 127, 186)

# height in feet -> hue, measured from the app at 9,275, 24,000 and 29,000 ft, filled in between
HUES = [(0, 55), (1000, 62), (3300, 100), (6500, 150), (9275, 168), (13000, 186), (16500, 205), (20000, 222),
        (24000, 231), (29000, 247), (33000, 285), (36000, 310), (39500, 330), (43000, 360)]
GLIDE_LIMIT = 10 * 60  # seconds the plane keeps gliding on after its last signal, like in the app


def height_color(feet):
    feet = min(max(feet, 0), HUES[-1][0])
    for (low, hue_low), (high, hue_high) in zip(HUES, HUES[1:]):
        if feet <= high:
            hue = hue_low + (hue_high - hue_low) * (feet - low) / (high - low)
            return tuple(round(c * 255) for c in colorsys.hsv_to_rgb(hue / 360 % 1, 0.97, 0.95))


def to_world(lat, lon):
    """Latitude and longitude -> position on a world map measured in card pixels."""
    sin = math.sin(math.radians(min(max(lat, -85), 85)))
    return (lon / 360 + 0.5) * WORLD, (0.5 - math.log((1 + sin) / (1 - sin)) / (4 * math.pi)) * WORLD


def to_lat_lon(x, y):
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / WORLD))))
    return lat, (x / WORLD * 360) % 360 - 180


def position_at(track, moment):
    """(lat, lon, heading, feet) at this moment, filling in between the recorded points."""
    before = [p for p in track if p["timestamp"] <= moment][-1]
    after = next((p for p in track if p["timestamp"] > moment), None)
    lat, lon, heading = before["latitude"], before["longitude"], before.get("heading") or 0
    feet, silent = before["altitude"]["feet"], moment - before["timestamp"]
    if after and (after["timestamp"] - before["timestamp"] <= 60 or silent > GLIDE_LIMIT):
        part = silent / (after["timestamp"] - before["timestamp"])
        east = (after["longitude"] - lon + 180) % 360 - 180  # the short way, also across the date line
        turn = ((after.get("heading") or 0) - heading + 180) % 360 - 180
        return lat + (after["latitude"] - lat) * part, lon + east * part, (heading + turn * part) % 360, feet
    if after and feet > 0:  # signal lost for a while: carry on straight ahead
        # single speeds jump around when the signal is poor, so use the average of the last few
        recent = [p["speed"]["kts"] or 0 for p in track if p["timestamp"] <= moment][-5:]
        miles = sum(recent) / len(recent) * silent / 3600
        lat += miles / 60 * math.cos(math.radians(heading))
        lon += miles / 60 * math.sin(math.radians(heading)) / max(math.cos(math.radians(lat)), 0.05)
    return lat, lon, heading, feet


def google_get(http, path, key, **params):
    """One request to Google. Errors never include the address, because it contains the key."""
    try:
        if path == "/v1/createSession":
            r = http.post(GOOGLE + path, params={"key": key}, json=params, timeout=20)
        else:
            r = http.get(GOOGLE + path, params={**params, "key": key}, timeout=20)
    except requests.RequestException as e:
        raise RuntimeError(type(e).__name__) from None
    if not r.ok:
        raise RuntimeError(f"{r.status_code} {r.text[:300]}".replace(key, "***"))
    return r


def google_map(lat, lon, size=(WIDTH, HEIGHT), spot=(PLANE_X, PLANE_Y), zoom=ZOOM, **look):
    """(map with this position at this spot, copyright line), or None. Satellite, unless look says otherwise."""
    key = os.environ.get("GOOGLE_MAPS_KEY", "").strip()
    if not key:
        print("No Google map: GOOGLE_MAPS_KEY isn't set")
        return None
    scale = 2 ** (zoom - ZOOM)
    left, top = (place * scale - middle for place, middle in zip(to_world(lat, lon), spot))
    width, height = size
    tile_zoom = math.floor(zoom)  # Google's tiles come in whole zoom levels; double-size ones get shrunk to fit
    count = 2 ** tile_zoom
    size = WORLD * scale / count  # card pixels per tile
    columns = range(math.floor(left / size), math.floor((left + width) / size) + 1)
    rows = range(max(math.floor(top / size), 0), min(math.floor((top + height) / size), count - 1) + 1)
    look = look or {"mapType": "satellite", "layerTypes": ["layerRoadmap"]}
    try:
        with requests.Session() as http, ThreadPoolExecutor(8) as pool:
            session = google_get(http, "/v1/createSession", key, **look, language="en-US", region="US",
                                 scale="scaleFactor2x", highDpi=True).json()["session"]

            def tile(spot):
                column, row = spot
                r = google_get(http, f"/v1/2dtiles/{tile_zoom}/{column % count}/{row}", key, session=session)
                return spot, Image.open(io.BytesIO(r.content)).convert("RGB")

            tiles = dict(pool.map(tile, [(c, r) for c in columns for r in rows]))
            north, west = to_lat_lon(left / scale, top / scale)
            south, east = to_lat_lon((left + width) / scale, (top + height) / scale)
            credit = google_get(http, "/tile/v1/viewport", key, session=session, zoom=tile_zoom, north=north,
                                south=south, east=east, west=west).json().get("copyright") or "Map data ©Google"
    except (RuntimeError, KeyError, ValueError, OSError) as e:
        print(f"Google map failed: {e}")
        return None
    side = next(iter(tiles.values())).width
    sheet = Image.new("RGB", (len(columns) * side, len(rows) * side), "#1b2b4b")
    for (column, row), picture in tiles.items():
        sheet.paste(picture, ((column - columns[0]) * side, (row - rows[0]) * side))
    k = side / size  # tile pixels per card pixel
    x, y = (left - columns[0] * size) * k, (top - rows[0] * size) * k
    view = sheet.transform((round(width * k), round(height * k)), Image.AFFINE, (1, 0, x, 0, 1, y), Image.BICUBIC)
    print(f"Google map: {len(tiles)} tiles")
    return view.resize((width, height), Image.LANCZOS), credit


def add_credit(picture, credit):
    """Google's logo and copyright line, which have to stay on the map and be readable.
    Both sit just above the tablet's navigation bar, which would darken them."""
    logo = Image.open(GOOGLE_LOGO)
    picture.paste(logo, (11, 1120), logo)
    layer = Image.new("RGBA", picture.size, (0, 0, 0, 0))
    draw, small = ImageDraw.Draw(layer), font(17)
    right, bottom = WIDTH, 1170
    draw.rectangle([right - draw.textlength(credit, font=small) - 16, bottom - 26, right, bottom], fill=(20, 20, 20, 150))
    draw.text((right - 8, bottom - 13), credit, font=small, fill=(240, 240, 240, 255), anchor="rm")
    picture.paste(layer, (0, 0), layer)


def icon_for(type_code):
    """Which FR24 icon a plane type uses, learned from live traffic."""
    for icon, types in json.loads((PLANE_ICONS / "types.json").read_text()).items():
        if type_code in types.split():
            return icon
    return "A320"


def plane_picture(icon, heading, color):
    """A plane icon pointing along its heading, with FR24's dark edge and soft shadow."""
    name = SAME_ICON.get(icon, icon)
    if not (PLANE_ICONS / f"{name}.png").exists():
        name = "A320"
    size, sharp = 84, 4  # drawn large then shrunk for smooth edges

    def turned(file):
        shape = Image.open(PLANE_ICONS / file)
        k = ICON_SCALE * sharp
        shape = shape.resize((round(shape.width * k), round(shape.height * k)), Image.LANCZOS)
        canvas = Image.new("L", (size * sharp, size * sharp))
        canvas.paste(shape, ((canvas.width - shape.width) // 2, (canvas.height - shape.height) // 2))
        return canvas if name in UPRIGHT else canvas.rotate(-heading, Image.BICUBIC)

    shape = turned(f"{name}.png")
    edge = shape.filter(ImageFilter.MaxFilter(2 * sharp - 1)).resize((size, size), Image.LANCZOS)
    shape = shape.resize((size, size), Image.LANCZOS)
    shadow = Image.new("L", (size, size))
    shadow.paste(edge.point(lambda v: v // 2), (1, 2))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.putalpha(shadow.filter(ImageFilter.GaussianBlur(1.5)))
    if name == "EC":  # see-through rotor blades
        rotor = Image.new("RGBA", (size, size), (225, 220, 200, 0))
        rotor.putalpha(turned("EC_rotor.png").resize((size, size), Image.LANCZOS).point(lambda v: v * 2 // 3))
        out.alpha_composite(rotor)
    dark = Image.new("RGBA", (size, size), tuple(c // 6 for c in color) + (0,))
    dark.putalpha(edge)
    out.alpha_composite(dark)
    out.paste(color, (0, 0), shape)
    return out


def pin_picture():
    """FR24's blue airport pin. Its tip is at (20, 42)."""
    k = 8
    shadow = Image.new("RGBA", (48 * k, 48 * k), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse([20 * k, 30 * k, 41 * k, 41 * k], fill=(70, 75, 80, 130))
    pin = Image.new("RGBA", shadow.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(pin)
    for radius, tip, color in ((15, 42, "white"), (12.8, 38.8, PIN_BLUE)):
        y = 18  # middle of the round part; the sides run from there to the tip, just touching the circle
        side = math.acos(radius / (tip - y))
        dx, dy = radius * math.sin(side), radius * math.cos(side)
        d.ellipse([(20 - radius) * k, (y - radius) * k, (20 + radius) * k, (y + radius) * k], fill=color)
        d.polygon([((20 - dx) * k, (y + dy) * k), ((20 + dx) * k, (y + dy) * k), (20 * k, tip * k)], fill=color)
    d.ellipse([(20 - 6.7) * k, (18 - 6.7) * k, (20 + 6.7) * k, (18 + 6.7) * k], fill="white")
    shadow.alpha_composite(pin)
    return shadow.convert("RGBa").resize((48, 48), Image.LANCZOS).convert("RGBA")


def view_edges(lat, lon, margin=0):
    """(south, north, west, east) of the map area with the plane at this position."""
    x, y = to_world(lat, lon)
    north, west = to_lat_lon(x - PLANE_X - margin, y - PLANE_Y - margin)
    south, east = to_lat_lon(x - PLANE_X + WIDTH + margin, y - PLANE_Y + HEIGHT + margin)
    return south, north, west, east


def draw_map(track, moment, type_code, flight_id=None, traffic=(), airports=(), red_tag=None):
    """The finished map area, on plain grey if there is no Google picture.

    traffic: FR24's list of planes around here at this moment, this one included.
    red_tag: the callsign of a plane in an emergency, which the app puts next to it.
    """
    lat, lon, heading, feet = position_at(track, moment)
    icon = icon_for(type_code)
    for p in traffic:
        if p["id"] == flight_id:
            icon = p["icon"]
            if moment - max(q["timestamp"] for q in track if q["timestamp"] <= moment) > 60:
                # FR24's own position beats our guess when the recording has a hole
                lat, lon, heading = p["lat"], p["lon"], p["heading"]
    picture, credit = google_map(lat, lon) or (Image.new("RGB", (WIDTH, HEIGHT), "#808080"), None)
    home_x, home_y = to_world(lat, lon)

    def place(la, lo):
        x, y = to_world(la, lo)
        x = (x - home_x + WORLD / 2) % WORLD - WORLD / 2  # the short way round the world
        return PLANE_X + x, PLANE_Y + y - home_y

    points = [(*place(p["latitude"], p["longitude"]), p["altitude"]["feet"])
              for p in track if p["timestamp"] <= moment] + [(PLANE_X, PLANE_Y, feet)]
    sharp = 3  # drawn large then shrunk for smooth lines
    path = Image.new("RGBA", (WIDTH * sharp, HEIGHT * sharp), (0, 0, 0, 0))
    d = ImageDraw.Draw(path)
    for (x1, y1, _), (x2, y2, height) in zip(points, points[1:]):
        if max(x1, x2) < -20 or min(x1, x2) > WIDTH + 20 or max(y1, y2) < -20 or min(y1, y2) > HEIGHT + 20:
            continue
        color = height_color(height)
        d.line([(x1 * sharp, y1 * sharp), (x2 * sharp, y2 * sharp)], fill=color, width=3 * sharp)
        r = 1.5 * sharp
        d.ellipse([x2 * sharp - r, y2 * sharp - r, x2 * sharp + r, y2 * sharp + r], fill=color)
    path = path.convert("RGBa").resize((WIDTH, HEIGHT), Image.LANCZOS).convert("RGBA")
    picture.paste(path, (0, 0), path)

    def stamp(stamp_picture, x, y, tip=None):
        ax, ay = tip or (stamp_picture.width / 2, stamp_picture.height / 2)
        if -50 < x < WIDTH + 50 and -50 < y < HEIGHT + 50:
            picture.paste(stamp_picture, (round(x - ax), round(y - ay)), stamp_picture)

    pin = pin_picture()
    for airport in sorted(airports, key=lambda a: -a["lat"]):
        stamp(pin, *place(airport["lat"], airport["lon"]), tip=(20, 42))
    for p in sorted(traffic, key=lambda p: -p["lat"]):
        x, y = place(p["lat"], p["lon"])
        if p["id"] != flight_id and -50 < x < WIDTH + 50 and -50 < y < HEIGHT + 50:
            stamp(plane_picture(p["icon"], p["heading"], YELLOW), x, y)
    stamp(plane_picture(icon, heading, ORANGE), PLANE_X, PLANE_Y)
    if red_tag:
        k, face = 4, font(20 * 4)  # drawn large then shrunk for smooth edges
        tag = Image.new("RGBA", (round(face.getlength(red_tag)) + 12 * k, 27 * k), (0, 0, 0, 0))
        g = ImageDraw.Draw(tag)
        g.rounded_rectangle([0, 0, tag.width - 1, tag.height - 1], 7 * k, fill="#eb0000")
        g.text((tag.width / 2, tag.height / 2), red_tag, font=face, fill="white", anchor="mm")
        tag = tag.resize((tag.width // k, 27), Image.LANCZOS)
        picture.paste(tag, (PLANE_X + 24, PLANE_Y - 13), tag)
    if credit:
        add_credit(picture, credit)
    return picture
