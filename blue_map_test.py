"""Temporary: fetches the street map for the blue card prototype and prints it, because the key only works here."""
import base64
import io
import math
import os
from concurrent.futures import ThreadPoolExecutor

import requests
from PIL import Image

from flight_map import google_get

LAT, LON, W, H, PX, PY, ZOOM, T = 6.68, 103.46, 2560, 1392, 1180, 560, 7.55, 7
key = os.environ["GOOGLE_MAPS_KEY"].strip()
world, n = 256 * 2 ** ZOOM, 2 ** T
s = math.sin(math.radians(LAT))
left, top = (LON / 360 + 0.5) * world - PX, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * world - PY
size = world / n
cols = range(math.floor(left / size), math.floor((left + W) / size) + 1)
rows = range(math.floor(top / size), math.floor((top + H) / size) + 1)
STYLE = [{"featureType": "water", "elementType": "geometry", "stylers": [{"color": "#b3d1ff"}]},
         {"featureType": "landscape", "elementType": "geometry", "stylers": [{"color": "#eeebdf"}]}]
for name, options in {"terrain": {"mapType": "terrain", "layerTypes": ["layerRoadmap"]},
                      "styled": {"mapType": "terrain", "layerTypes": ["layerRoadmap"], "styles": STYLE},
                      "road": {"mapType": "roadmap", "styles": STYLE}}.items():
    try:
        with requests.Session() as http, ThreadPoolExecutor(8) as pool:
            session = google_get(http, "/v1/createSession", key, language="en-US", region="US", scale="scaleFactor2x", highDpi=True, **options).json()["session"]

            def tile(spot):
                return spot, Image.open(io.BytesIO(google_get(http, f"/v1/2dtiles/{T}/{spot[0]}/{spot[1]}", key, session=session).content)).convert("RGB")
            tiles = dict(pool.map(tile, [(c, r) for c in cols for r in rows]))
        side = next(iter(tiles.values())).width
        sheet = Image.new("RGB", (len(cols) * side, len(rows) * side))
        for (c, r), p in tiles.items():
            sheet.paste(p, ((c - cols[0]) * side, (r - rows[0]) * side))
        k = side / size
        x, y = (left - cols[0] * size) * k, (top - rows[0] * size) * k
        view = sheet.resize((W, H), Image.LANCZOS, box=(x, y, x + W * k, y + H * k))
        out = io.BytesIO()
        view.save(out, "JPEG", quality=88)
        text = base64.b64encode(out.getvalue()).decode()
        print(name, side, len(tiles), len(text))
        for i in range(0, len(text), 4000):
            print(f"@{name}@{text[i:i + 4000]}")
    except Exception as e:
        print(name, "failed:", str(e).replace(key, "***")[:300])
