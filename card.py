"""
Flight card image maker (Pillow). Not wired into the alerts yet.
Demo: python card.py  ->  picks a live flight and writes card.png
"""

import io
import glob
import logging
from datetime import datetime, timezone, timedelta

import requests
from PIL import Image, ImageDraw, ImageFont, features

log = logging.getLogger(__name__)

W, H = 581, 1040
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
    "ZS-": ("South Africa", "ZA"), "5Y-": ("Kenya", "KE"), "9Q-": ("DR Congo", "CD"),
}


def country_from_reg(reg, country_id=None):
    reg = (reg or "").upper()
    if country_id == 236:  # FR24's ID for the US; military serials have no prefix
        return "United States", "US"
    for prefix in sorted(PREFIXES, key=len, reverse=True):
        if reg.startswith(prefix):
            return PREFIXES[prefix]
    return "-", None


def font(size, bold=False):
    style = "Bold" if bold else "Regular"
    for name in (f"Roboto-{style}.ttf", f"LiberationSans-{style}.ttf",
                 "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"):
        hits = glob.glob(f"/usr/share/fonts/**/{name}", recursive=True)
        if hits:
            return ImageFont.truetype(hits[0], size)
    return ImageFont.load_default(size)


def flag_image(iso):
    """Colour flag from the Noto emoji font, or None if this machine can't draw it."""
    hits = glob.glob("/usr/share/fonts/**/NotoColorEmoji.ttf", recursive=True)
    if not iso or not hits or not features.check("raqm"):
        return None
    emoji = "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in iso)
    canvas = Image.new("RGBA", (180, 160))
    ImageDraw.Draw(canvas).text((10, 10), emoji, font=ImageFont.truetype(hits[0], 109),
                                embedded_color=True)
    box = canvas.getbbox()
    if not box:
        return None
    flag = canvas.crop(box)
    return flag.resize((round(flag.width * 32 / flag.height), 32), Image.LANCZOS)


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


def render_card(flight, details, photo=None, credit=None):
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

    # header
    g.rectangle([0, 0, W, 140], fill=DARK)
    g.line([(52, 50), (24, 50)], fill=WHITE, width=4)
    g.line([(36, 38), (24, 50), (36, 62)], fill=WHITE, width=4, joint="curve")
    g.rounded_rectangle([93, 20, 109 + g.textlength(code, font(18, True)), 46], 4, fill="#0b639c")
    text(101, 24, code, 18, WHITE, True)
    operator = (details.get("airline") or details.get("owner") or {}).get("name") or "Unknown operator"
    text(93, 62, operator, 24, WHITE, max_width=W - 110)
    text(W - 20, 108, "FR24-autospotter", 17, "#d9b23c", True, "ra")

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
    else:
        paste(plane_icon(140, fill="#8795a5"), W // 2 - 70, top + 93)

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
        if tz.get("offsetHours"):
            text(cx, 600, f"UTC{tz['offsetHours']}", 17, "#999999", anchor="ma")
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

    g.rectangle([0, 621, W, 680], fill="#dddddd")
    for line in ([0, 621, W, 621], [290, 621, 290, 680], [0, 680, W, 680]):
        g.line(line, fill=WHITE, width=4)
    text(13, 638, "ACTUAL", 21, LABEL, True)
    text(276, 634, clock("real", "departure", "origin"), 28, anchor="ra")
    text(305, 638, "ESTIMATED", 21, LABEL, True)
    text(566, 634, clock("estimated", "arrival", "destination"), 28, anchor="ra")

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
        paste(flag, 350, 810)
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
    pair(350, 948, "VERTICAL SPEED", f"{flight.vertical_speed:,} fpm", 215)
    return im


def main():
    from FlightRadarAPI import FlightRadar24API
    api = FlightRadar24API()
    for ftype in ["A124", "A3ST", "IL76", "A310", "MD11", "K35R"]:
        flights = [f for f in api.get_flights(aircraft_type=ftype)
                   if f.registration not in ("", "N/A") and f.altitude > 1000]
        for flight in flights[:5]:
            details = api.get_flight_details(flight)
            photo, credit = fetch_photo(details)
            if photo:
                render_card(flight, details, photo, credit).save("card.png")
                print(f"card.png: {flight.aircraft_code} {flight.registration}")
                return
    raise SystemExit("No live flight with a photo found")


if __name__ == "__main__":
    main()
