"""The map side of the card: Google satellite map, flight path and plane."""
import colorsys
import io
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
TILE_ZOOM = 9  # Google's tiles come in whole zoom levels; double-size ones get shrunk to fit
GOOGLE = "https://tile.googleapis.com"
GOOGLE_LOGO = Path(__file__).with_name("google_logo.png")

# height in feet -> hue, measured from the app at 9,275 ft and 24,000 ft, filled in between
HUES = [(0, 55), (1000, 62), (3300, 100), (6500, 150), (9275, 168), (13000, 186), (16500, 205), (20000, 222),
        (24000, 233), (28000, 250), (33000, 285), (36000, 310), (39500, 330), (43000, 360)]
GLIDE_LIMIT = 10 * 60  # seconds the plane keeps gliding on after its last signal, like in the app


def height_color(feet):
    feet = min(max(feet, 0), HUES[-1][0])
    for (low, hue_low), (high, hue_high) in zip(HUES, HUES[1:]):
        if feet <= high:
            hue = hue_low + (hue_high - hue_low) * (feet - low) / (high - low)
            return tuple(round(c * 255) for c in colorsys.hsv_to_rgb(hue / 360 % 1, 0.96, 0.98))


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
        return lat + (after["latitude"] - lat) * part, lon + east * part, heading, feet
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


def google_map(lat, lon):
    """(satellite map with the plane's position at PLANE_X, PLANE_Y, copyright line), or None."""
    key = os.environ.get("GOOGLE_MAPS_KEY", "").strip()
    if not key:
        print("No Google map: GOOGLE_MAPS_KEY isn't set")
        return None
    left, top = to_world(lat, lon)
    left, top = left - PLANE_X, top - PLANE_Y
    count = 2 ** TILE_ZOOM
    size = WORLD / count  # card pixels per tile
    columns = range(math.floor(left / size), math.floor((left + WIDTH) / size) + 1)
    rows = range(max(math.floor(top / size), 0), min(math.floor((top + HEIGHT) / size), count - 1) + 1)
    try:
        with requests.Session() as http, ThreadPoolExecutor(8) as pool:
            session = google_get(http, "/v1/createSession", key, mapType="satellite", layerTypes=["layerRoadmap"],
                                 language="en-US", region="US", scale="scaleFactor2x", highDpi=True).json()["session"]

            def tile(spot):
                column, row = spot
                r = google_get(http, f"/v1/2dtiles/{TILE_ZOOM}/{column % count}/{row}", key, session=session)
                return spot, Image.open(io.BytesIO(r.content)).convert("RGB")

            tiles = dict(pool.map(tile, [(c, r) for c in columns for r in rows]))
            north, west = to_lat_lon(left, top)
            south, east = to_lat_lon(left + WIDTH, top + HEIGHT)
            credit = google_get(http, "/tile/v1/viewport", key, session=session, zoom=TILE_ZOOM, north=north,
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
    view = sheet.transform((round(WIDTH * k), round(HEIGHT * k)), Image.AFFINE, (1, 0, x, 0, 1, y), Image.BICUBIC)
    print(f"Google map: {len(tiles)} tiles")
    return view.resize((WIDTH, HEIGHT), Image.LANCZOS), credit


def add_credit(picture, credit):
    """Google's logo and copyright line, which have to stay on the map. Same spots as the app."""
    logo = Image.open(GOOGLE_LOGO)
    picture.paste(logo, (11, 1120), logo)
    layer = Image.new("RGBA", picture.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((WIDTH - 2, HEIGHT - 6), credit, font=font(20), fill=(235, 235, 235, 215), anchor="rs",
                               stroke_width=2, stroke_fill=(40, 40, 40, 150))
    picture.paste(layer, (0, 0), layer)


QUADS = {"K35R", "K35E", "C135", "R135", "E3TF", "E3CF", "E6", "B703", "B52", "A124", "A225", "A342", "A343", "A345", "A346",
         "A388", "B741", "B742", "B743", "B744", "B748", "B74S", "BLCF", "C17", "C5M", "IL62", "IL76", "IL86", "IL96", "DC8",
         "DC85", "DC86", "DC87", "B461", "B462", "B463", "RJ85", "RJ1H", "C130", "C30J", "A400", "P3", "L188", "DC6", "DC4",
         "AN12", "VC25", "CONI"}
SMALL = {"C150", "C152", "C162", "C172", "C72R", "C177", "C180", "C182", "C185", "C206", "C208", "C210", "BE33", "BE35",
         "BE36", "P28A", "P28R", "P28B", "P32R", "PA32", "PA46", "P46T", "SR20", "SR22", "S22T", "DA40", "DV20", "M20P", "M20T",
         "RV7", "RV8", "RV10", "PC12", "TBM7", "TBM8", "TBM9", "AT3P", "AT8T", "PA18", "DHC2", "AN2"}


def plane_picture(type_code, heading):
    """Orange plane from above, pointing along its heading."""
    size, big = 72, 72 * 8
    shape = Image.new("L", (big, big))
    d = ImageDraw.Draw(shape)
    c = big / 2
    small = type_code in SMALL
    unit = big / 72 * (15 if small else 24)  # half the plane's length

    def draw(points):  # one side; mirrored for the other
        for side in (1, -1):
            d.polygon([(c + side * x * unit, c + y * unit) for x, y in points], fill=255)

    if small:
        draw([(0, -0.85), (0.12, -0.8), (0.14, -0.2), (0.06, 0.9), (0, 0.9)])
        draw([(0, -0.5), (1.1, -0.5), (1.1, -0.1), (0, -0.1)])
        draw([(0, 0.55), (0.45, 0.55), (0.45, 0.88), (0, 0.88)])
    else:
        draw([(0, -1), (0.06, -0.95), (0.1, -0.8), (0.1, 0.5), (0.04, 1), (0, 1)])
        draw([(0.05, -0.34), (0.95, 0.32), (0.95, 0.42), (0.05, 0.12)])
        draw([(0.03, 0.66), (0.4, 0.88), (0.4, 1), (0.03, 0.92)])
        for x, y in ((0.32, -0.3), (0.62, -0.06)) if type_code in QUADS else ((0.34, -0.3),):
            draw([(x - 0.045, y), (x + 0.045, y), (x + 0.045, y + 0.3), (x - 0.045, y + 0.3)])
    shape = shape.rotate(-heading, Image.BICUBIC)
    edge = shape.filter(ImageFilter.MaxFilter(11)).resize((size, size), Image.LANCZOS)
    shape = shape.resize((size, size), Image.LANCZOS)
    shadow = Image.new("L", (size, size))
    shadow.paste(edge.point(lambda v: v // 2), (1, 2))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.putalpha(shadow.filter(ImageFilter.GaussianBlur(1.5)))
    out.alpha_composite(Image.merge("RGBA", [Image.new("L", (size, size), v) for v in (45, 20, 5)] + [edge]))
    out.paste((250, 91, 15), (0, 0), shape)
    return out


def draw_map(track, moment, type_code):
    """The finished map area, or the path on plain grey if there is no Google picture."""
    lat, lon, heading, feet = position_at(track, moment)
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
    plane = plane_picture(type_code, heading)
    picture.paste(plane, (PLANE_X - plane.width // 2, PLANE_Y - plane.height // 2), plane)
    if credit:
        add_credit(picture, credit)
    return picture
