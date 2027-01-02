"""A replay of a whole flight as a video that looks like watching it live in the app.

    python flight_video.py 433609c1 video.mp4 [--start 21:10] [--end 21:53] [--seconds 60]

Needs ffmpeg. The map slides under the plane, its line grows, the planes around it fly along and the card keeps up.
"""
import argparse
import asyncio
import io
import json
import math
import os
import subprocess
import time
from bisect import bisect_right
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

import numpy as np
import requests
from PIL import Image, ImageDraw

import card
import flight_map as fm
import replay

FPS = 30
SIZE = (1280, 800)
CARD_EVERY = 6  # the card gets redrawn after this many frames, and each time the clock goes on a minute
LOW = 10000  # feet: below this, time runs slower, because that's where things happen
SLOWER = 3
SPEED = 200  # seconds of flight in one second of video, for short parts. Longer ones have to go faster
SHORTEST, LONGEST = 15, 60  # seconds of video
MOST_MOMENTS = 150  # how often FR24 gets asked for the planes around, roughly
MAX_BYTES = 9_300_000  # Discord takes 10 MB
MARGIN = 350  # card pixels around the view where nearby planes are asked for, so they fly in from outside
TILE_ZOOM = math.floor(fm.ZOOM)
TILE = fm.WORLD / 2 ** TILE_ZOOM  # card pixels per Google tile


class Path3D:
    """The flight's own path, smooth between the recorded points."""

    def __init__(self, track):
        points = {p["timestamp"]: p for p in track}  # one per second at most
        self.times = np.array(sorted(points), float)
        points = [points[t] for t in self.times]
        self.lat = np.array([p["latitude"] for p in points])
        self.lon = np.unwrap([p["longitude"] for p in points], period=360)
        self.heading = np.unwrap([p.get("heading") or 0 for p in points], period=360)
        self.feet = np.array([p["altitude"]["feet"] or 0 for p in points])

    def at(self, t):
        return tuple(float(np.interp(t, self.times, v)) for v in (self.lat, self.lon, self.heading, self.feet))

    def world(self, t):
        lat, lon, heading, feet = self.at(t)
        return (lon / 360 + 0.5) * fm.WORLD, fm.to_world(lat, lon)[1], heading, feet


def frame_times(path, start, end, seconds=None):
    """The moment each frame shows. Near the ground time runs slower. Without seconds it picks a length that fits."""
    t = np.arange(start, end + 1)
    weight = np.where(np.interp(t, path.times, path.feet) < LOW, SLOWER, 1).astype(float)
    smooth = np.hanning(121)
    weight = np.convolve(np.pad(weight, 60, mode="edge"), smooth / smooth.sum(), mode="valid")
    used = np.concatenate([[0], np.cumsum(weight)[:-1]])
    seconds = seconds or min(max(used[-1] / SPEED, SHORTEST), LONGEST)
    return np.interp(np.linspace(0, used[-1], round(seconds * FPS)), used, t)


# ---------------------------------------------------------------- what's around

async def _snapshots(path, times, headers):
    """FR24's planes around the flight at each of these times, and its airport list."""
    from fr24 import FR24, BoundingBox
    from fr24.grpc import LiveFeedPlaybackParams, live_feed_playback
    from fr24.proto import parse_data
    from fr24.proto.v1_pb2 import Icon, PlaybackResponse
    from fr24.static import fetch_airports
    found, troubles = [], 0
    async with FR24() as fr24:
        client = fr24.http.client
        airports = (await fetch_airports(client))["rows"]
        for i, t in enumerate(times):
            around = [path.world(s)[:2] for s in (times[max(i - 1, 0)], t, times[min(i + 1, len(times) - 1)])]
            left, right = min(x for x, _ in around) - fm.PLANE_X - MARGIN, max(x for x, _ in around) - fm.PLANE_X + fm.WIDTH + MARGIN
            top, bottom = min(y for _, y in around) - fm.PLANE_Y - MARGIN, max(y for _, y in around) - fm.PLANE_Y + fm.HEIGHT + MARGIN
            (north, west), (south, east) = fm.to_lat_lon(left, top), fm.to_lat_lon(right, bottom)
            planes = {}
            for w, e in ([(west, east)] if west < east else [(west, 180), (-180, east)]):
                if troubles > 5:
                    break
                try:
                    box = BoundingBox(south=south, north=north, west=w, east=e)
                    r = await live_feed_playback(client, LiveFeedPlaybackParams(bounding_box=box, timestamp=int(t), hfreq=0), headers)
                    for p in parse_data(r.content, PlaybackResponse).unwrap().live_feed_response.flights_list:
                        if not p.on_ground:
                            planes[f"{p.flightid:x}"] = (p.lat, p.lon, p.track, p.speed,
                                                         Icon.Name(p.icon) if p.icon in Icon.values() else "A320")
                    troubles = 0
                except Exception as error:  # older flights don't have these
                    troubles += 1
                    print(f"Nearby planes not available: {type(error).__name__}", flush=True)
                    await asyncio.sleep(3)
                await asyncio.sleep(0.7)  # FR24 doesn't like it faster
            found.append((float(t), planes))
    return found, [(a["lat"], a["lon"]) for a in airports]


def snapshot_times(path, start, end):
    times, t = [], start
    slack = max((end - start) / MOST_MOMENTS, 60)
    while t < end:
        times.append(t)
        t += 60 if path.at(t)[3] < LOW else max(120, slack)
    return [*times, end]


def planes_at(snapshots, t, own_id):
    """[(lat, lon, heading, icon)] between two snapshots."""
    i = min(max(bisect_right([s[0] for s in snapshots], t) - 1, 0), len(snapshots) - 1)
    (t1, now), (t2, then) = snapshots[i], snapshots[min(i + 1, len(snapshots) - 1)]
    part = (t - t1) / (t2 - t1) if t2 > t1 else 0
    out = []
    for name in now.keys() | then.keys():
        if name == own_id:
            continue
        a, b = now.get(name), then.get(name)
        if a and b:
            turn = (b[2] - a[2] + 180) % 360 - 180
            # a curve that leaves and arrives in the directions it was flying
            east = (b[1] - a[1] + 180) % 360 - 180
            squeeze = max(math.cos(math.radians(a[0])), 0.05)
            dx, dy = east * squeeze, b[0] - a[0]
            length = math.hypot(dx, dy)
            (ax, ay), (bx, by) = ((math.sin(math.radians(h)) * length, math.cos(math.radians(h)) * length) for h in (a[2], b[2]))
            p = part
            h1, h2, h3 = p ** 3 - 2 * p ** 2 + p, -2 * p ** 3 + 3 * p ** 2, p ** 3 - p ** 2
            if abs(turn) < 170:
                x, y = h1 * ax + h2 * dx + h3 * bx, h1 * ay + h2 * dy + h3 * by
            else:
                x, y = p * dx, p * dy
            out.append((a[0] + y, a[1] + x / squeeze, a[2] + turn * part, a[4]))
        else:  # only on one side: fly on for half of the time
            one, away = (a, t - t1) if a else (b, t - t2)
            if abs(away) <= (t2 - t1) / 2:
                miles, h = one[3] * away / 3600, math.radians(one[2])
                out.append((one[0] + miles / 60 * math.cos(h),
                            one[1] + miles / 60 * math.sin(h) / max(math.cos(math.radians(one[0])), 0.05), one[2], one[4]))
    return sorted(out, key=lambda p: -p[0])


# ---------------------------------------------------------------- the map

def tiles_needed(path, times):
    need = set()
    for t in times[::3]:
        x, y, _, _ = path.world(t)
        left, top = x - fm.PLANE_X, y - fm.PLANE_Y
        for column in range(math.floor((left - 30) / TILE), math.floor((left + fm.WIDTH + 30) / TILE) + 1):
            for row in range(math.floor((top - 30) / TILE), math.floor((top + fm.HEIGHT + 30) / TILE) + 1):
                if 0 <= row < 2 ** TILE_ZOOM:
                    need.add((column, row))
    return sorted(need)


def fetch_map(path, times, folder):
    """Google's tiles for the whole way, saved in the folder. Returns [(from this moment on, copyright line)]."""
    key = os.environ.get("GOOGLE_MAPS_KEY", "").strip()
    need = tiles_needed(path, times)
    print(f"Map tiles: {len(need)}", flush=True)
    if not key:
        print("No Google map: GOOGLE_MAPS_KEY isn't set")
        return []
    try:
        return _fetch_tiles(path, times, need, folder, key)
    except (RuntimeError, KeyError, ValueError, OSError) as e:
        print(f"Google map failed: {e}")
        for tile in folder.glob("*.png"):
            tile.unlink()
        return []


def _fetch_tiles(path, times, need, folder, key):
    with requests.Session() as http, ThreadPoolExecutor(8) as pool:
        session = fm.google_get(http, "/v1/createSession", key, mapType="satellite", layerTypes=["layerRoadmap"],
                                language="en-US", region="US", scale="scaleFactor2x", highDpi=True).json()["session"]

        def tile(spot):
            r = fm.google_get(http, f"/v1/2dtiles/{TILE_ZOOM}/{spot[0] % 2 ** TILE_ZOOM}/{spot[1]}", key, session=session)
            Image.open(io.BytesIO(r.content)).convert("RGB").save(folder / f"{spot[0]}_{spot[1]}.png")
        list(pool.map(tile, need))
        credits, last = [], None
        for t in times:
            x, y, _, _ = path.world(t)
            if last and math.hypot(x - last[0], y - last[1]) < 400:
                continue
            last = (x, y)
            (north, west), (south, east) = (fm.to_lat_lon(x - fm.PLANE_X, y - fm.PLANE_Y),
                                            fm.to_lat_lon(x - fm.PLANE_X + fm.WIDTH, y - fm.PLANE_Y + fm.HEIGHT))
            line = fm.google_get(http, "/tile/v1/viewport", key, session=session, zoom=TILE_ZOOM, north=north, south=south,
                                 east=east, west=west).json().get("copyright") or "Map data ©Google"
            credits.append((float(t), line))
    return credits


class Ground:
    """The map in pieces, with the plane's line drawn on it as far as it has flown."""

    def __init__(self, folder, path, start):
        self.folder, self.path, self.pieces = folder, path, {}
        self.drawn = None
        times = [t for t in path.times if t <= start]
        for t in times:
            self.fly_to(t)

    def edges(self, column, row):
        return round(column * TILE), round(row * TILE), round((column + 1) * TILE), round((row + 1) * TILE)

    def piece(self, column, row):
        if (column, row) not in self.pieces:
            x1, y1, x2, y2 = self.edges(column, row)
            file = self.folder / f"{column}_{row}.png"
            self.pieces[column, row] = Image.open(file).resize((x2 - x1, y2 - y1), Image.LANCZOS) if file.exists() \
                else Image.new("RGB", (x2 - x1, y2 - y1), "#808080")
        return self.pieces[column, row]

    def fly_to(self, t):
        """Adds the line from the last place to this one."""
        x, y, _, feet = self.path.world(t)
        if self.drawn:
            x0, y0 = self.drawn
            if math.hypot(x - x0, y - y0) < 0.7:
                return
            sharp, color = 4, fm.height_color(feet)
            left, top = math.floor(min(x, x0)) - 4, math.floor(min(y, y0)) - 4
            w, h = math.ceil(abs(x - x0)) + 9, math.ceil(abs(y - y0)) + 9
            mask = Image.new("L", (w * sharp, h * sharp))
            d = ImageDraw.Draw(mask)
            a, b = (((p - left) * sharp, (q - top) * sharp) for p, q in ((x0, y0), (x, y)))
            d.line([a, b], fill=255, width=3 * sharp)
            r = 1.5 * sharp
            for p, q in (a, b):
                d.ellipse([p - r, q - r, p + r, q + r], fill=255)
            mask = mask.resize((w, h), Image.LANCZOS)
            for column in range(math.floor(left / TILE), math.floor((left + w) / TILE) + 1):
                for row in range(math.floor(top / TILE), math.floor((top + h) / TILE) + 1):
                    if (column, row) in self.pieces or (self.folder / f"{column}_{row}.png").exists() or not any(self.folder.iterdir()):
                        x1, y1, _, _ = self.edges(column, row)
                        self.piece(column, row).paste(color, (left - x1, top - y1), mask)
        self.drawn = (x, y)

    def view(self, left, top):
        out = Image.new("RGB", (fm.WIDTH, fm.HEIGHT), "#1b2b4b")
        for column in range(math.floor(left / TILE), math.floor((left + fm.WIDTH) / TILE) + 1):
            for row in range(math.floor(top / TILE), math.floor((top + fm.HEIGHT) / TILE) + 1):
                x1, y1, _, _ = self.edges(column, row)
                out.paste(self.piece(column, row), (x1 - left, y1 - top))
        return out


@lru_cache(3000)
def plane_icon(icon, heading, color):
    return fm.plane_picture(icon, heading, color)


# ---------------------------------------------------------------- the frames

def draw_part(job):
    """Draws frames first..last-1 into one piece of raw video, encoded without loss. Runs in its own process."""
    folder, first, last = Path(job["folder"]), job["first"], job["last"]
    flight, times, snapshots, credits = job["flight"], job["times"], job["snapshots"], job["credits"]
    path = Path3D(flight["track"])
    ground = Ground(folder / "tiles", path, times[first])
    own_id, icon = job["own_id"], job["icon"]
    pins = [fm.to_world(lat, lon) for lat, lon in sorted(job["airports"], key=lambda a: -a[0])]
    pin = fm.pin_picture()
    photo = (Image.open(folder / "photo.png").convert("RGB"), job["credit"]) if (folder / "photo.png").exists() else (None, None)
    out = folder / f"part{first:06}.mkv"
    video = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % SIZE,
                              "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "8", str(out)],
                             stdin=subprocess.PIPE)
    black, white = (Image.new("RGB", (fm.WIDTH, fm.HEIGHT), c) for c in ("black", "white"))
    screen = minute = None
    for n in range(first, last):
        t = times[n]
        ground.fly_to(t)
        x, y, heading, feet = path.world(t)
        left, top = round(x - fm.PLANE_X), round(y - fm.PLANE_Y)
        view = ground.view(left, top)
        for px, py in pins:
            px = (px - x + fm.WORLD / 2) % fm.WORLD - fm.WORLD / 2 + x
            if -30 < px - left < fm.WIDTH + 30 and -10 < py - top < fm.HEIGHT + 50:
                view.paste(pin, (round(px - left - 20), round(py - top - 42)), pin)
        for lat, lon, turned, kind in planes_at(snapshots, t, own_id):
            px, py = fm.to_world(lat, lon)
            px = (px - x + fm.WORLD / 2) % fm.WORLD - fm.WORLD / 2 + x
            if -45 < px - left < fm.WIDTH + 45 and -45 < py - top < fm.HEIGHT + 45:
                stamp = plane_icon(kind, round(turned / 4) * 4 % 360, fm.YELLOW)
                view.paste(stamp, (round(px - left - 42), round(py - top - 42)), stamp)
        stamp = plane_icon(icon, round(heading / 2) * 2 % 360, fm.ORANGE)
        view.paste(stamp, (fm.PLANE_X - 42, fm.PLANE_Y - 42), stamp)
        if credits:
            fm.add_credit(view, credits[max(bisect_right([c[0] for c in credits], t) - 1, 0)][1])
        if n % CARD_EVERY == 0 or t // 60 != minute:  # the first frame of each part too
            minute = t // 60
            position, details = replay.card_inputs(flight, t)
            position.altitude = round(feet / 25) * 25
            eta = details["time"]["estimated"]["arrival"]
            shown = min(t, eta) if eta else t  # the card's countdown stops at zero
            # drawn on black and on white: the difference shows how see-through the bars over the map are
            dark, light = (card.render_card(position, details, *photo, None, shown, m) for m in (black, white))
            screen = dark
            dark, light = (np.asarray(s.crop((card.W, 0, *s.size)), np.int16) for s in (dark, light))
            through, over = light - dark, dark
            rows = np.flatnonzero((through != 255).any(axis=(1, 2)) | (over != 0).any(axis=(1, 2)))
        picture = np.asarray(view).copy()
        picture[rows] = over[rows] + (picture[rows].astype(np.int32) * through[rows] // 255)
        frame = screen.copy()
        frame.paste(Image.fromarray(picture), (card.W, 0))
        video.stdin.write(frame.resize(SIZE, Image.LANCZOS, reducing_gap=1.0).tobytes())
    video.stdin.close()
    if video.wait():
        raise RuntimeError("ffmpeg failed")
    return str(out)


def make_video(flight, path_out, start=None, end=None, seconds=None, folder=Path("video_parts")):
    folder = Path(folder)
    (folder / "tiles").mkdir(parents=True, exist_ok=True)
    for old in folder.glob("part*"):
        old.unlink()
    clock = time.time()

    def done(what):
        print(f"{what}: {time.time() - clock:.0f} s", flush=True)
    path = Path3D(flight["track"])
    takeoff, landing = replay.flight_span(flight)
    last = (landing or path.times[-1]) + 60
    start = start or max(takeoff - 30, path.times[0])
    end = end or min(last, path.times[-1])
    if end - start < 120:
        raise replay.UserError("That part is too short. Pick at least 2 minutes, with `to` after `from`.")
    times = frame_times(path, start, end, seconds)
    seconds = len(times) / FPS
    ident = flight["identification"]
    own_id = f"{ident['id']:x}" if isinstance(ident.get("id"), int) else ident.get("id")
    saved = folder / "around.json"  # only for trying things out again
    if saved.exists():
        snapshots, airports = json.loads(saved.read_text())
    else:
        snapshots, airports = asyncio.run(_snapshots(path, snapshot_times(path, start, end), flight["grpc_headers"]))
        saved.write_text(json.dumps([snapshots, airports]))
    done(f"Nearby planes, {len(snapshots)} moments")
    credits = fetch_map(path, times, folder / "tiles")
    done("Map")
    icon = next((s[1][own_id][4] for s in snapshots if own_id in s[1]), None) \
        or fm.icon_for(((flight.get("aircraft") or {}).get("model") or {}).get("code") or "")
    photo, credit = card.fetch_photo(replay.card_inputs(flight, times[0])[1])
    if photo:
        photo.save(folder / "photo.png")
    job = {"folder": str(folder), "flight": {k: v for k, v in flight.items() if k != "grpc_headers"}, "times": [float(t) for t in times],
           "snapshots": snapshots, "airports": airports, "credits": credits, "own_id": own_id, "icon": icon, "credit": credit}
    workers = os.cpu_count() or 2
    edges = [round(len(times) * i / (workers * 3) / CARD_EVERY) * CARD_EVERY for i in range(workers * 3)] + [len(times)]
    with ProcessPoolExecutor(workers) as pool:
        parts = list(pool.map(draw_part, [{**job, "first": a, "last": b} for a, b in zip(edges, edges[1:]) if b > a]))
    done(f"{len(times)} pictures")
    (folder / "parts.txt").write_text("".join(f"file '{Path(p).resolve()}'\n" for p in parts))
    rate = int(MAX_BYTES * 8 / seconds * 0.97)
    for step in (1, 2):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(folder / "parts.txt"),
                        "-c:v", "libx264", "-preset", "medium", "-b:v", str(min(rate, 6_000_000)), "-pass", str(step), "-passlogfile", str(folder / "pass"),
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", *(["-f", "null", "-"] if step == 1 else [str(path_out)])], check=True)
    done(f"Video, {seconds:.0f} s, {Path(path_out).stat().st_size / 1e6:.1f} MB")
    return start, end, seconds


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("flight_id")
    parser.add_argument("out")
    parser.add_argument("--start", help="UTC, like 21:10")
    parser.add_argument("--end")
    parser.add_argument("--seconds", type=float, help="length of the video, otherwise it picks one that fits")
    parser.add_argument("--folder", default="video_parts")
    args = parser.parse_args()
    flight = replay.fetch_flight(args.flight_id, login=bool(os.environ.get("FR24_USERNAME")))
    start, end = (replay.pick_moment(flight, t) if t else None for t in (args.start, args.end))
    make_video(flight, args.out, start, end, args.seconds, args.folder)


if __name__ == "__main__":
    main()
