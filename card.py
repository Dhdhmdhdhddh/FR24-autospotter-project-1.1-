"""
Flight card image maker (Pillow). Not wired into the alerts yet.
Demo: python card.py  ->  picks a live flight and writes card.png
"""

import io
import os
import glob
import asyncio
import logging
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace

import requests
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)

W, H = 581, 1040
MAP_W = 1419  # map area right of the panel; 581 + 1419 = 2000, same as the app
FLAG_DIR = "/usr/share/iso-flags-svg/country-4x3"  # flat vector flags
LOGO = Path(__file__).with_name("fr24_wordmark.png")  # header wordmark
MAP_LOGO = Path(__file__).with_name("fr24_logo.png")  # radar icon + wordmark, over the map
GREY, WHITE, LABEL, DARK, YELLOW = "#ececec", "#ffffff", "#666666", "#333333", "#f5b81c"

# registration prefix -> (country, ISO code). Longest matching prefix wins.
PREFIXES = {
    "N": ("United States", "US"), "C-": ("Canada", "CA"), "G-": ("United Kingdom", "GB"),
    "D-": ("Germany", "DE"), "F-": ("France", "FR"), "I-": ("Italy", "IT"), "EC-": ("Spain", "ES"),
    "TC-": ("Turkey", "TR"), "EP-": ("Iran", "IR"), "UR-": ("Ukraine", "UA"), "RA-": ("Russia", "RU"),
    "RF-": ("Russia", "RU"), "EW-": ("Belarus", "BY"), "4K-": ("Azerbaijan", "AZ"),
    "EK": ("Armenia", "AM"), "UP-": ("Kazakhstan", "KZ"), "UK": ("Uzbekistan", "UZ"),
    "EX-": ("Kyrgyzstan", "KG"), "B-": ("China", "CN"), "A6-": ("UAE", "AE"), "YI-": ("Iraq", "IQ"),
    "YA-": ("Afghanistan", "AF"), "5A-": ("Libya", "LY"), "ST-": ("Sudan", "SD"),
    "PK-": ("Indonesia", "ID"), "HK-": ("Colombia", "CO"), "XA-": ("Mexico", "MX"),
    "XB-": ("Mexico", "MX"), "YV": ("Venezuela", "VE"), "VH-": ("Australia", "AU"),
    "ZS-": ("South Africa", "ZA"), "LZ-": ("Bulgaria", "BG"), "SP-": ("Poland", "PL"),
    "PH-": ("Netherlands", "NL"), "JA": ("Japan", "JP"), "PR-": ("Brazil", "BR"),
    "PT-": ("Brazil", "BR"), "VT-": ("India", "IN"), "LV-": ("Argentina", "AR"),
    "HZ-": ("Saudi Arabia", "SA"), "A7-": ("Qatar", "QA"), "EI-": ("Ireland", "IE"), "5Y-": ("Kenya", "KE"), "9Q-": ("DR Congo", "CD"),
}


def country_from_reg(reg, country_id=None):
    reg = (reg or "").upper()
    if country_id == 236:  # FR24's ID for the US; military serials have no prefix
        return "United States", "US"
    for prefix in sorted(PREFIXES, key=len, reverse=True):
        if reg.startswith(prefix):
            return PREFIXES[prefix]
    return "-", None


def timezone_label(tz):
    """'CET (UTC+01:00)' like the app, or 'UTC' when the airport is unknown."""
    offset = tz.get("offset")
    if offset is None:
        return "UTC"
    hours, minutes = divmod(abs(offset) // 60, 60)
    utc = f"UTC{'-' if offset < 0 else '+'}{hours:02}:{minutes:02}"
    abbr = tz.get("abbr") or ""
    return f"{abbr} ({utc})" if abbr.isalpha() else utc


def font(size, bold=False, medium=False):
    style = "Bold" if bold else "Regular"
    for name in (f"Roboto-{'Medium' if medium else style}.ttf", f"LiberationSans-{style}.ttf",
                 "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"):
        hits = glob.glob(f"/usr/share/fonts/**/{name}", recursive=True)
        if hits:
            return ImageFont.truetype(hits[0], size)
    return ImageFont.load_default(size)


def us_flag():
    """Drawn pixel by pixel: 13 stripes of exactly 2px stay sharp, unlike a shrunk image."""
    flag = Image.new("RGBA", (48, 26), "#ffffff")
    g = ImageDraw.Draw(flag)
    for y in range(0, 26, 4):
        g.rectangle([0, y, 47, y + 1], fill="#c8102e")
    g.rectangle([0, 0, 21, 13], fill="#2a2f6c")
    for row, y in enumerate(range(2, 13, 3)):
        for x in range(2 + (row % 2) * 2, 21, 4):
            g.point((x, y), fill="#ffffff")
    return flag


def flag_image(iso):
    """Flat 48x26 flag like the app's, or None if it isn't available."""
    if not iso:
        return None
    if iso == "US":
        return us_flag()
    try:
        png = subprocess.run(["rsvg-convert", "-w", "48", "-h", "26", f"{FLAG_DIR}/{iso.lower()}.svg"],
                             capture_output=True, check=True, timeout=10).stdout
        return Image.open(io.BytesIO(png)).convert("RGBA")
    except (OSError, subprocess.SubprocessError):
        return None


def plane_icon(size, fill=None, outline=None):
    """Top-down airliner pointing right, drawn large then shrunk for smooth edges."""
    pts = [(96, 50), (86, 43), (64, 43), (40, 6), (30, 6), (42, 43), (20, 43), (11, 30), (4, 30),
           (9, 50), (4, 70), (11, 70), (20, 57), (42, 57), (30, 94), (40, 94), (64, 57), (86, 57)]
    big = Image.new("RGBA", (400, 400))
    d = ImageDraw.Draw(big)
    scaled = [(x * 4, y * 4) for x, y in pts]
    if fill:
        d.polygon(scaled, fill=fill)
    else:
        d.line(scaled + scaled[:2], fill=outline, width=20, joint="curve")
    return big.resize((size, size), Image.LANCZOS)


def fetch_photo(details):
    """First FR24 (JetPhotos) picture as (image, photographer), or (None, None).
    Uses the 'medium' size: it has no black bar baked in, so the credit is drawn by us."""
    images = ((details.get("aircraft") or {}).get("images") or {}).get("medium") or []
    if not images:
        return None, None
    try:
        r = requests.get(images[0]["src"], timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        photo = Image.open(io.BytesIO(r.content)).convert("RGB")
        return photo, images[0].get("copyright") or "Unknown photographer"
    except Exception as e:
        log.warning(f"Photo download failed: {e}")
        return None, None


async def _member_details(flight_id, username, password):
    from fr24 import FR24
    from fr24.grpc import FlightDetailsParams, flight_details
    from fr24.proto import parse_data
    from fr24.proto.v1_pb2 import FlightDetailsResponse
    async with FR24() as fr24:
        await fr24.login({"username": username, "password": password})
        if fr24.http.auth is None:
            raise RuntimeError("login not accepted")
        query = FlightDetailsParams(flight_id=int(flight_id, 16), verbose=False)
        response = await flight_details(fr24.http.client, query, fr24.http.grpc_headers)
        response.raise_for_status()
        info = parse_data(response.content, FlightDetailsResponse).unwrap().aircraft_info
    known_age = info.ac_age or info.ac_birth_date
    return {"msn": info.msn or None,
            "age": f"{info.ac_age} year{'' if info.ac_age == 1 else 's'}" if known_age else None}


def member_details(flight_id):
    """Serial number and age, which FR24 only sends to paying members.
    Logs in once per call. Returns {} without a login, or if anything goes wrong."""
    username, password = os.environ.get("FR24_USERNAME"), os.environ.get("FR24_PASSWORD")
    if not (username and password):
        return {}
    try:
        return asyncio.run(_member_details(flight_id, username, password))
    except Exception as e:
        log.warning(f"Member details unavailable: {type(e).__name__}")  # no message: it could hold login data
        return {}


def photo_dots(details):
    """How many swipe dots the app shows: one per photo (3 at most) plus its 'upload yours' page."""
    photos = ((details.get("aircraft") or {}).get("images") or {}).get("medium") or []
    return min(len(photos), 3) + 1 if photos else 0


def add_photo_dots(im, count, y=418):
    """See-through white dots centred on the photo, the first one bright."""
    size, gap, scale = 17, 33.6, 4  # drawn large then shrunk for smooth edges
    for i in range(count):
        dot = Image.new("L", (size * scale, size * scale))
        ImageDraw.Draw(dot).ellipse([0, 0, size * scale - 1, size * scale - 1], fill=204 if i == 0 else 79)
        dot = dot.resize((size, size), Image.LANCZOS)
        x = W / 2 + (i - (count - 1) / 2) * gap
        im.paste(WHITE, (round(x - size / 2), y - size // 2), dot)


def fade_strip(width, height, alpha):
    """See-through dark strip: even on the left, fading to nothing on the right."""
    solid = width // 3
    row = [alpha if x < solid else round(alpha * (1 - (x - solid) / (width - solid)))
           for x in range(width)]
    mask = Image.new("L", (width, 1))
    mask.putdata(row)
    strip = Image.new("RGBA", (width, height), (20, 20, 30, 0))
    strip.putalpha(mask.resize((width, height)))
    return strip


def top10_entry(api, flight_id):
    """(rank, viewers) if this flight is in FR24's 10 most tracked, else None."""
    try:
        rows = (api.get_most_tracked() or {}).get("data") or []
    except Exception as e:
        log.warning(f"Most-tracked lookup failed: {e}")
        return None
    for rank, row in enumerate(rows[:10], 1):
        if row.get("flight_id") == flight_id:
            return rank, row.get("clicks") or 0
    return None


def add_top10_strip(card, rank, viewers):
    """Lay the see-through '#1 Worldwide / Tracked by' strip over the top of the photo."""
    gold = "#e8bd45"
    out = card.convert("RGBA")
    out.alpha_composite(Image.new("RGBA", (W, 51), (40, 40, 45, 170)), (0, 140))
    out = out.convert("RGB")
    g = ImageDraw.Draw(out)
    mid, bold, plain = 166, font(24, True), font(24)

    g.text((16, mid), f"#{rank}", font=bold, fill=gold, anchor="lm")
    g.text((16 + g.textlength(f"#{rank} ", bold), mid), "Worldwide", font=plain, fill=gold, anchor="lm")

    g.rounded_rectangle([512, 154, 565, 177], 4, fill=gold)
    g.text((538, mid), "LIVE", font=font(18, True), fill="#444850", anchor="mm")
    # people icon
    for cx, r, base in ((474, 4, 174), (494, 4, 174), (484, 5, 176)):
        g.ellipse([cx - r, base - 19, cx + r, base - 19 + 2 * r], fill=gold)
        g.pieslice([cx - r - 3, base - 8, cx + r + 3, base + 4], 180, 360, fill=gold)

    count = f"{viewers:,}"
    g.text((456, mid), count, font=bold, fill=gold, anchor="rm")
    g.text((456 - g.textlength(count, bold), mid), "Tracked by ", font=plain, fill=gold, anchor="rm")
    return out


def no_photo_panel(height=342):
    """The 'Aircraft photo not available' panel: a drawn sky, icon and text."""
    stops = [(0.0, (70, 122, 176)), (0.35, (158, 184, 206)), (0.55, (84, 118, 156)), (1.0, (56, 88, 128))]
    column = []
    for y in range(height):
        t = y / (height - 1)
        for (a, ca), (b, cb) in zip(stops, stops[1:]):
            if a <= t <= b:
                k = (t - a) / (b - a)
                column.append(tuple(round(ca[i] + (cb[i] - ca[i]) * k) for i in range(3)))
                break
    panel = Image.new("RGB", (1, height))
    panel.putdata(column)
    panel = panel.resize((W, height))
    g = ImageDraw.Draw(panel)
    # two stacked frames, a plane and a crossed circle
    g.line([(234, 133), (227, 133), (227, 54), (334, 54), (334, 62)], fill=WHITE, width=3)
    g.rectangle([238, 66, 346, 143], outline=WHITE, width=3)
    icon = plane_icon(54, outline=WHITE).rotate(25, resample=Image.BICUBIC)
    panel.paste(icon, (265, 77), icon)
    g.ellipse([317, 112, 355, 150], fill=(130, 160, 188), outline=WHITE, width=3)
    g.line([(328, 123), (344, 139)], fill=WHITE, width=3)
    g.line([(344, 123), (328, 139)], fill=WHITE, width=3)

    g.text((W // 2, 188), "Aircraft photo not available", font=font(26, True), fill=WHITE, anchor="mm")
    body = font(23)
    g.text((W // 2, 239), "If you have a photo and want it to appear on", font=body, fill=WHITE, anchor="mm")
    lead, link = "Flightradar24, upload it to ", "jetphotos.com"
    x = (W - g.textlength(lead + link, body)) / 2
    g.text((x, 275), lead, font=body, fill=WHITE, anchor="lm")
    g.text((x + g.textlength(lead, body), 275), link, font=body, fill="#7cc4ff", anchor="lm")
    return panel


def recent_flights_bar(reg):
    bar = Image.new("RGB", (W, 67), "#327cb7")
    g = ImageDraw.Draw(bar)
    g.rectangle([60, 18, 95, 50], outline=WHITE, width=2)  # calendar
    g.line([(60, 26), (95, 26)], fill=WHITE, width=2)
    for x in (69, 86):
        g.line([(x, 13), (x, 21)], fill=WHITE, width=2)
    for x in (67, 76, 85):
        for y in (32, 41):
            g.rectangle([x, y, x + 3, y + 3], fill=WHITE)
    g.text((124, 34), f"Recent {reg} flights", font=font(26, True), fill=WHITE, anchor="lm")
    g.line([(541, 29), (551, 39), (561, 29)], fill=WHITE, width=3, joint="curve")
    return bar


def assemble(card, flight, has_photo):
    """Stack header, photo area, details, 'Recent flights' bar and altitude."""
    photo_part = card.crop((0, 140, W, 467)) if has_photo else no_photo_panel()
    parts = [card.crop((0, 0, W, 140)), photo_part, card.crop((0, 467, W, 930)),
             recent_flights_bar(flight.registration or "N/A"), card.crop((0, 930, W, H))]
    out = Image.new("RGB", (W, sum(p.height for p in parts)), GREY)
    y = 0
    for part in parts:
        out.paste(part, (0, y))
        y += part.height
    return out


def add_map_area(card):
    """Widen the card with the map area on the right. Plain grey placeholder for now."""
    out = Image.new("RGB", (W + MAP_W, card.height), "#808080")
    out.paste(card, (0, 0))
    logo = Image.open(MAP_LOGO).convert("RGBA")
    logo = logo.resize((298, round(298 * logo.height / logo.width)), Image.LANCZOS)
    out.paste(logo, (851, 60), logo)  # same spot as the app
    return out


def render_card(flight, details, photo=None, credit=None, top10=None):
    im = Image.new("RGB", (W, H), GREY)
    g = ImageDraw.Draw(im)

    def text(x, y, s, size, color=DARK, bold=False, anchor="la", max_width=None):
        s, f = str(s), font(size, bold)
        if max_width and g.textlength(s, f) > max_width:
            while s and g.textlength(s + "…", f) > max_width:
                s = s[:-1]
            s += "…"
        g.text((x, y), s, font=f, fill=color, anchor=anchor)

    def paste(icon, x, y):
        im.paste(icon, (x, y), icon)

    def pair(x, y, label, value, max_width):
        text(x, y, label, 17, LABEL, True)
        text(x, y + 28, value, 25, max_width=max_width)

    aircraft = details.get("aircraft") or {}
    airport = details.get("airport") or {}
    times = details.get("time") or {}
    code = flight.aircraft_code or "N/A"

    # header (positions measured from the app)
    g.rectangle([0, 0, W, 140], fill=DARK)
    g.line([(58, 86), (36, 86)], fill=WHITE, width=3)
    g.line([(46, 75), (35, 86), (46, 97)], fill=WHITE, width=3, joint="curve")
    operator = (details.get("airline") or details.get("owner") or {}).get("name") or "Private owner"
    identification = details.get("identification") or {}
    title = identification.get("callsign") or flight.callsign
    title = None if title in ("", "N/A") else title
    number = (identification.get("number") or {}).get("default")

    def badge(x, label, color):
        width = g.textlength(label, font(18, True)) + 14
        g.rounded_rectangle([x, 59, x + width, 86], 5, fill=color)
        text(x + 7, 73, label, 18, WHITE, True, "lm")
        return x + width + 7

    x = 93
    if title:
        text(x, 74, title, 36, "#f5b81c", True, "lm")
        x += g.textlength(title, font(36, True)) + 9
        if number and number != title:
            x = badge(x, number, "#a9a9a9")
    badge(x, code, "#0b639c")
    text(93, 110, operator, 24, WHITE, anchor="lm", max_width=335)
    logo = Image.open(LOGO).convert("RGBA")
    logo = logo.resize((114, round(114 * logo.height / logo.width)), Image.LANCZOS)
    paste(logo, 446, 98)
    # star (decoration only)
    star = [(545, 55), (550, 65), (562, 66), (553, 74), (556, 86), (545, 80), (534, 86), (537, 74),
            (528, 66), (540, 65)]
    g.line(star + star[:2], fill=YELLOW, width=3, joint="curve")

    # photo: fill the box, centre-cropped
    top, box_h = 140, 327
    g.rectangle([0, top, W, top + box_h], fill="#b7c3d0")
    if photo:
        scale = max(W / photo.width, box_h / photo.height)
        p = photo.resize((round(photo.width * scale), round(photo.height * scale)), Image.LANCZOS)
        left, upper = (p.width - W) // 2, (p.height - box_h) // 2
        im.paste(p.crop((left, upper, left + W, upper + box_h)), (0, top))
        if credit:
            paste(fade_strip(400, 47, 110), 0, top + box_h - 47)
            text(13, top + box_h - 24, f"© {credit}", 18, WHITE, anchor="lm", max_width=W - 30)

        add_photo_dots(im, photo_dots(details))

    # "open photo" button, bottom right of the photo (decoration only)
    bx, by = 532, top + box_h - 49
    g.line([(bx + 14, by + 3), (bx, by + 3), (bx, by + 33), (bx + 31, by + 33), (bx + 31, by + 19)],
           fill=WHITE, width=3, joint="curve")
    g.line([(bx + 14, by + 19), (bx + 31, by + 2)], fill=WHITE, width=3)
    g.line([(bx + 20, by + 2), (bx + 32, by + 2), (bx + 32, by + 14)], fill=WHITE, width=3)

    # route
    for cx, key in ((145, "origin"), (437, "destination")):
        a = airport.get(key) or {}
        iata = (a.get("code") or {}).get("iata") or "N/A"
        city = ((a.get("position") or {}).get("region") or {}).get("city") or "Not available"
        tz = a.get("timezone") or {}
        text(cx, 482, iata, 76, anchor="ma")
        text(cx, 568, city.upper(), 23, anchor="ma", max_width=270)
        leg_time = (times.get("real") or {}).get("departure") if key == "origin" else \
            (times.get("estimated") or {}).get("arrival")
        if tz.get("offset") is not None or leg_time:  # unknown airport: its time is shown in UTC
            text(cx, 600, timezone_label(tz), 17, "#999999", anchor="ma")
    g.line([290, 467, 290, 620], fill=WHITE, width=4)
    g.ellipse([254, 481, 326, 553], fill=WHITE)
    paste(plane_icon(52, fill=YELLOW), 264, 491)

    # times
    def clock(kind, leg, place):
        ts = (times.get(kind) or {}).get(leg)
        if not ts:
            return "-"
        offset = ((airport.get(place) or {}).get("timezone") or {}).get("offset") or 0
        local = datetime.fromtimestamp(ts, timezone(timedelta(seconds=offset)))
        return local.strftime("%I:%M %p").lstrip("0")

    def show_time(right, value):
        clock_part, _, half = value.partition(" ")
        if half:
            text(right, 661, half, 18, anchor="rs")
            right -= g.textlength(half, font(18)) + 6
        text(right, 661, clock_part, 30, anchor="rs")

    g.rectangle([0, 621, W, 680], fill="#dddddd")
    for line in ([0, 621, W, 621], [290, 621, 290, 680], [0, 680, W, 680]):
        g.line(line, fill=WHITE, width=4)
    text(13, 638, "ACTUAL", 21, LABEL, True)
    show_time(276, clock("real", "departure", "origin"))
    text(305, 638, "ESTIMATED", 21, LABEL, True)
    show_time(566, clock("estimated", "arrival", "destination"))

    # aircraft block
    g.line([91, 682, 91, H], fill=WHITE, width=4)
    paste(plane_icon(52, outline="#444444").rotate(90), 20, 704)
    model = (aircraft.get("model") or {}).get("text") or code
    pair(118, 700, f"AIRCRAFT TYPE  ({code})", model, W - 140)
    g.line([118, 768, 556, 768], fill=WHITE, width=3)
    pair(118, 782, "REGISTRATION", flight.registration or "N/A", 220)
    country, iso = country_from_reg(flight.registration, aircraft.get("countryId"))
    flag = flag_image(iso)
    if flag:
        text(350, 782, "COUNTRY OF REG.", 17, LABEL, True)
        paste(flag, 350, 811)
    else:
        pair(350, 782, "COUNTRY OF REG.", country, 215)
    pair(118, 857, "SERIAL NUMBER (MSN)", aircraft.get("msn") or "-", 220)
    pair(350, 857, "AGE", aircraft.get("age") or "-", 215)

    # altitude block
    g.line([0, 930, W, 930], fill=WHITE, width=4)
    paste(plane_icon(48, outline="#444444"), 22, 948)
    g.line([46, 998, 46, 1024], fill="#444444", width=3)
    g.line([(39, 1006), (46, 998), (53, 1006)], fill="#444444", width=3)
    g.line([(39, 1017), (46, 1024), (53, 1017)], fill="#444444", width=3)
    pair(118, 948, "BAROMETRIC ALTITUDE", f"{flight.altitude:,} ft", 220)
    pair(350, 948, "VERTICAL SPEED", f"{flight.vertical_speed:+,} fpm" if flight.vertical_speed else "0 fpm", 215)
    out = assemble(im, flight, photo is not None)
    if top10:
        out = add_top10_strip(out, *top10)
    return add_map_area(out)


def demo_flights(api):
    """Top 10 flights first (to show the strip), then some watched types."""
    for row in ((api.get_most_tracked() or {}).get("data") or [])[:10]:
        details = api.get_flight_details(SimpleNamespace(id=row["flight_id"]))
        reg = (details.get("aircraft") or {}).get("registration")
        for flight in api.get_flights(registration=reg) if reg else []:
            if flight.id == row["flight_id"]:
                yield flight, details
    for ftype in ["A124", "IL76", "A310", "MD11", "K35R"]:
        for flight in api.get_flights(aircraft_type=ftype)[:5]:
            if flight.registration not in ("", "N/A"):
                yield flight, api.get_flight_details(flight)


def main():
    from FlightRadarAPI import FlightRadar24API
    api = FlightRadar24API()
    for flight, details in demo_flights(api):
        photo, credit = fetch_photo(details)
        if photo:
            top10 = top10_entry(api, flight.id)
            member = member_details(flight.id)
            details.setdefault("aircraft", {}).update({k: v for k, v in member.items() if v})
            print(f"member details: msn={member.get('msn')} age={member.get('age')}")
            render_card(flight, details, photo, credit, top10).save("card.png")
            print(f"card.png: {flight.aircraft_code} {flight.registration} top10={top10}")
            return
    raise SystemExit("No live flight with a photo found")


if __name__ == "__main__":
    main()
