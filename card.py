"""
Flight card image maker (Pillow). Not wired into the alerts yet.
To make one from a flight ID, see replay.py.
"""

import io
import glob
import logging
import random
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)

W, H = 581, 1040
MAP_W = 1419  # map area right of the panel; 581 + 1419 = 2000, same as the app
FLAG_DIR = "/usr/share/iso-flags-svg/country-4x3"  # flat vector flags
LOGO = Path(__file__).with_name("fr24_wordmark.png")  # header wordmark
SCREEN_H, TOOLBAR_Y, NAV_Y = 1250, 1083, 1170  # whole tablet screen, app toolbar, navigation bar
MILITARY = re.compile(r"\b(Air Force|Navy|Army|Marines?|Marine Corps|Coast Guard|Military|Luftwaffe)\b", re.I)
TABLET_TZ = "America/Chicago"  # the clock on the tablet: UTC-6, or UTC-5 in summer
TABLET_ICONS = Path(__file__).with_name("tablet_icons.png")  # status and toolbar icons
INFO_ICON = Path(__file__).with_name("flight_info_icon.png")  # on the "More ... information" bar
NO_PHOTO = Path(__file__).with_name("no_photo.png")  # the app's "Aircraft photo not available" panel
NOTIFICATION_ICONS = Path(__file__).with_name("notification_icons")  # the catalog: drop in a 33x28 PNG to add one
MAP_LOGO = Path(__file__).with_name("fr24_logo.png")  # radar icon + wordmark, over the map
GREY, WHITE, LABEL, DARK, YELLOW = "#ececec", "#ffffff", "#666666", "#333333", "#f5b81c"
EMERGENCY_SQUAWKS = ("7500", "7600", "7700")  # get a red badge
RED = "#de5656"  # the diverting bar
DELAY_COLORS = {"green": "#6cc878", "yellow": YELLOW, "red": "#e95c0c"}  # the dot by the arrival time

# registration prefix -> (country, ISO code). Longest matching prefix wins.
PREFIXES = {
    "AP-": ("Pakistan", "PK"), "A2-": ("Botswana", "BW"), "A3-": ("Tonga", "TO"), "A40-": ("Oman", "OM"),
    "A4O-": ("Oman", "OM"), "A5-": ("Bhutan", "BT"), "A6-": ("UAE", "AE"), "A7-": ("Qatar", "QA"),
    "A8-": ("Liberia", "LR"), "A9C-": ("Bahrain", "BH"), "B-": ("China", "CN"), "C-": ("Canada", "CA"),
    "C2-": ("Nauru", "NR"), "C3-": ("Andorra", "AD"), "C5-": ("Gambia", "GM"), "C6-": ("Bahamas", "BS"),
    "C9-": ("Mozambique", "MZ"), "CC-": ("Chile", "CL"), "CN-": ("Morocco", "MA"), "CP-": ("Bolivia", "BO"),
    "CS-": ("Portugal", "PT"), "CR-": ("Portugal", "PT"), "CU-": ("Cuba", "CU"), "CX-": ("Uruguay", "UY"),
    "D-": ("Germany", "DE"), "D2-": ("Angola", "AO"), "D4-": ("Cape Verde", "CV"), "D6-": ("Comoros", "KM"),
    "DQ-": ("Fiji", "FJ"), "E3-": ("Eritrea", "ER"), "E5-": ("Cook Islands", "CK"), "E7-": ("Bosnia", "BA"),
    "EC-": ("Spain", "ES"), "EI-": ("Ireland", "IE"), "EJ-": ("Ireland", "IE"), "EK": ("Armenia", "AM"),
    "EP-": ("Iran", "IR"), "ER-": ("Moldova", "MD"), "ES-": ("Estonia", "EE"), "ET-": ("Ethiopia", "ET"),
    "EW-": ("Belarus", "BY"), "EX-": ("Kyrgyzstan", "KG"), "EY-": ("Tajikistan", "TJ"),
    "EZ-": ("Turkmenistan", "TM"), "F-": ("France", "FR"), "G-": ("United Kingdom", "GB"),
    "H4-": ("Solomon Islands", "SB"), "HA-": ("Hungary", "HU"), "HB-": ("Switzerland", "CH"),
    "HC-": ("Ecuador", "EC"), "HH-": ("Haiti", "HT"), "HI": ("Dominican Republic", "DO"),
    "HK-": ("Colombia", "CO"), "HL": ("South Korea", "KR"), "HP-": ("Panama", "PA"),
    "HR-": ("Honduras", "HN"), "HS-": ("Thailand", "TH"), "HZ-": ("Saudi Arabia", "SA"),
    "I-": ("Italy", "IT"), "J2-": ("Djibouti", "DJ"), "J3-": ("Grenada", "GD"),
    "J5-": ("Guinea-Bissau", "GW"), "J6-": ("St Lucia", "LC"), "J7-": ("Dominica", "DM"),
    "J8-": ("St Vincent", "VC"), "JA": ("Japan", "JP"), "JU-": ("Mongolia", "MN"), "JY-": ("Jordan", "JO"),
    "LN-": ("Norway", "NO"), "LQ-": ("Argentina", "AR"), "LV-": ("Argentina", "AR"),
    "LX-": ("Luxembourg", "LU"), "LY-": ("Lithuania", "LT"), "LZ-": ("Bulgaria", "BG"),
    "M-": ("Isle of Man", "IM"), "N": ("United States", "US"), "OB-": ("Peru", "PE"),
    "OD-": ("Lebanon", "LB"), "OE-": ("Austria", "AT"), "OH-": ("Finland", "FI"), "OK-": ("Czechia", "CZ"),
    "OM-": ("Slovakia", "SK"), "OO-": ("Belgium", "BE"), "OY-": ("Denmark", "DK"),
    "P-": ("North Korea", "KP"), "P2-": ("Papua New Guinea", "PG"), "P4-": ("Aruba", "AW"),
    "PH-": ("Netherlands", "NL"), "PJ-": ("Curacao", "CW"), "PK-": ("Indonesia", "ID"),
    "PP-": ("Brazil", "BR"), "PR-": ("Brazil", "BR"), "PS-": ("Brazil", "BR"), "PT-": ("Brazil", "BR"),
    "PU-": ("Brazil", "BR"), "PZ-": ("Suriname", "SR"), "RA-": ("Russia", "RU"), "RF-": ("Russia", "RU"),
    "RDPL-": ("Laos", "LA"), "RP-": ("Philippines", "PH"), "S2-": ("Bangladesh", "BD"),
    "S5-": ("Slovenia", "SI"), "S7-": ("Seychelles", "SC"), "S9-": ("Sao Tome", "ST"),
    "SE-": ("Sweden", "SE"), "SP-": ("Poland", "PL"), "SN-": ("Poland", "PL"), "ST-": ("Sudan", "SD"),
    "SU-": ("Egypt", "EG"), "SX-": ("Greece", "GR"), "T7-": ("San Marino", "SM"), "T8-": ("Palau", "PW"),
    "TC-": ("Turkey", "TR"), "TF-": ("Iceland", "IS"), "TG-": ("Guatemala", "GT"),
    "TI-": ("Costa Rica", "CR"), "TJ-": ("Cameroon", "CM"), "TL-": ("Central African Rep.", "CF"),
    "TN-": ("Congo", "CG"), "TR-": ("Gabon", "GA"), "TS-": ("Tunisia", "TN"), "TT-": ("Chad", "TD"),
    "TU-": ("Ivory Coast", "CI"), "TY-": ("Benin", "BJ"), "TZ-": ("Mali", "ML"), "UK": ("Uzbekistan", "UZ"),
    "UP-": ("Kazakhstan", "KZ"), "UR-": ("Ukraine", "UA"), "V2-": ("Antigua", "AG"), "V3-": ("Belize", "BZ"),
    "V4-": ("St Kitts", "KN"), "V5-": ("Namibia", "NA"), "V6-": ("Micronesia", "FM"),
    "V7-": ("Marshall Islands", "MH"), "V8-": ("Brunei", "BN"), "VH-": ("Australia", "AU"),
    "VN-": ("Vietnam", "VN"), "VP-A": ("Anguilla", "AI"), "VP-B": ("Bermuda", "BM"),
    "VQ-B": ("Bermuda", "BM"), "VP-C": ("Cayman Islands", "KY"), "VP-F": ("Falkland Islands", "FK"),
    "VP-G": ("Gibraltar", "GI"), "VP-L": ("British Virgin Is.", "VG"), "VP-M": ("Montserrat", "MS"),
    "VQ-T": ("Turks and Caicos", "TC"), "VT-": ("India", "IN"), "XA-": ("Mexico", "MX"),
    "XB-": ("Mexico", "MX"), "XC-": ("Mexico", "MX"), "XT-": ("Burkina Faso", "BF"),
    "XU-": ("Cambodia", "KH"), "XY-": ("Myanmar", "MM"), "YA-": ("Afghanistan", "AF"), "YI-": ("Iraq", "IQ"),
    "YJ-": ("Vanuatu", "VU"), "YK-": ("Syria", "SY"), "YL-": ("Latvia", "LV"), "YN-": ("Nicaragua", "NI"),
    "YR-": ("Romania", "RO"), "YS-": ("El Salvador", "SV"), "YU-": ("Serbia", "RS"),
    "YV": ("Venezuela", "VE"), "Z-": ("Zimbabwe", "ZW"), "Z3-": ("North Macedonia", "MK"),
    "Z8-": ("South Sudan", "SS"), "ZA-": ("Albania", "AL"), "ZK-": ("New Zealand", "NZ"),
    "ZP-": ("Paraguay", "PY"), "ZS-": ("South Africa", "ZA"), "ZT-": ("South Africa", "ZA"),
    "ZU-": ("South Africa", "ZA"), "2-": ("Guernsey", "GG"), "3A-": ("Monaco", "MC"),
    "3B-": ("Mauritius", "MU"), "3C-": ("Equatorial Guinea", "GQ"), "3D-": ("Eswatini", "SZ"),
    "3DC-": ("Eswatini", "SZ"), "3X-": ("Guinea", "GN"), "4K-": ("Azerbaijan", "AZ"),
    "4L-": ("Georgia", "GE"), "4O-": ("Montenegro", "ME"), "4R-": ("Sri Lanka", "LK"),
    "4W-": ("Timor-Leste", "TL"), "4X-": ("Israel", "IL"), "5A-": ("Libya", "LY"), "5B-": ("Cyprus", "CY"),
    "5H-": ("Tanzania", "TZ"), "5N-": ("Nigeria", "NG"), "5R-": ("Madagascar", "MG"),
    "5T-": ("Mauritania", "MR"), "5U-": ("Niger", "NE"), "5V-": ("Togo", "TG"), "5W-": ("Samoa", "WS"),
    "5X-": ("Uganda", "UG"), "5Y-": ("Kenya", "KE"), "6O-": ("Somalia", "SO"), "6V-": ("Senegal", "SN"),
    "6W-": ("Senegal", "SN"), "6Y-": ("Jamaica", "JM"), "7O-": ("Yemen", "YE"), "7P-": ("Lesotho", "LS"),
    "7Q-": ("Malawi", "MW"), "7T-": ("Algeria", "DZ"), "8P-": ("Barbados", "BB"), "8Q-": ("Maldives", "MV"),
    "8R-": ("Guyana", "GY"), "9A-": ("Croatia", "HR"), "9G-": ("Ghana", "GH"), "9H-": ("Malta", "MT"),
    "9J-": ("Zambia", "ZM"), "9K-": ("Kuwait", "KW"), "9L-": ("Sierra Leone", "SL"),
    "9M-": ("Malaysia", "MY"), "9N-": ("Nepal", "NP"), "9Q-": ("DR Congo", "CD"), "9S-": ("DR Congo", "CD"),
    "9T-": ("DR Congo", "CD"), "9U-": ("Burundi", "BI"), "9V-": ("Singapore", "SG"), "9XR-": ("Rwanda", "RW"),
    "9Y-": ("Trinidad and Tobago", "TT"), "ZJ-": ("Jersey", "JE"),
}


# every plane's 24-bit radio code comes from a block owned by one country, military planes included
HEX_BLOCKS = [
    (0x004000, 0x0043FF, "ZW"), (0x006000, 0x006FFF, "MZ"), (0x008000, 0x00FFFF, "ZA"),
    (0x010000, 0x017FFF, "EG"), (0x018000, 0x01FFFF, "LY"), (0x020000, 0x027FFF, "MA"),
    (0x028000, 0x02FFFF, "TN"), (0x034000, 0x034FFF, "CM"), (0x038000, 0x038FFF, "CI"),
    (0x03E000, 0x03EFFF, "GA"), (0x040000, 0x040FFF, "ET"), (0x044000, 0x044FFF, "GH"),
    (0x04C000, 0x04CFFF, "KE"), (0x054000, 0x054FFF, "MG"), (0x062000, 0x062FFF, "NE"),
    (0x064000, 0x064FFF, "NG"), (0x068000, 0x068FFF, "UG"), (0x06A000, 0x06AFFF, "QA"),
    (0x06E000, 0x06EFFF, "RW"), (0x070000, 0x070FFF, "SN"), (0x07C000, 0x07CFFF, "SD"),
    (0x080000, 0x080FFF, "TZ"), (0x084000, 0x084FFF, "TD"), (0x08A000, 0x08AFFF, "ZM"),
    (0x08C000, 0x08CFFF, "CD"), (0x090000, 0x090FFF, "AO"), (0x0A0000, 0x0A7FFF, "DZ"),
    (0x0AC000, 0x0ACFFF, "CO"), (0x0AE000, 0x0AEFFF, "CR"), (0x0B0000, 0x0B0FFF, "CU"),
    (0x0B2000, 0x0B2FFF, "SV"), (0x0B4000, 0x0B4FFF, "GT"), (0x0BA000, 0x0BAFFF, "HN"),
    (0x0BE000, 0x0BEFFF, "JM"), (0x0C0000, 0x0C0FFF, "NI"), (0x0C2000, 0x0C2FFF, "PA"),
    (0x0C4000, 0x0C4FFF, "DO"), (0x0C6000, 0x0C6FFF, "TT"), (0x0D0000, 0x0D7FFF, "MX"),
    (0x0D8000, 0x0DFFFF, "VE"), (0x100000, 0x1FFFFF, "RU"), (0x300000, 0x33FFFF, "IT"),
    (0x340000, 0x37FFFF, "ES"), (0x380000, 0x3BFFFF, "FR"), (0x3C0000, 0x3FFFFF, "DE"),
    (0x400000, 0x43FFFF, "GB"), (0x440000, 0x447FFF, "AT"), (0x448000, 0x44FFFF, "BE"),
    (0x450000, 0x457FFF, "BG"), (0x458000, 0x45FFFF, "DK"), (0x460000, 0x467FFF, "FI"),
    (0x468000, 0x46FFFF, "GR"), (0x470000, 0x477FFF, "HU"), (0x478000, 0x47FFFF, "NO"),
    (0x480000, 0x487FFF, "NL"), (0x488000, 0x48FFFF, "PL"), (0x490000, 0x497FFF, "PT"),
    (0x498000, 0x49FFFF, "CZ"), (0x4A0000, 0x4A7FFF, "RO"), (0x4A8000, 0x4AFFFF, "SE"),
    (0x4B0000, 0x4B7FFF, "CH"), (0x4B8000, 0x4BFFFF, "TR"), (0x4C0000, 0x4C7FFF, "RS"),
    (0x4C8000, 0x4C83FF, "CY"), (0x4CA000, 0x4CAFFF, "IE"), (0x4CC000, 0x4CCFFF, "IS"),
    (0x4D0000, 0x4D03FF, "LU"), (0x4D2000, 0x4D2FFF, "MT"), (0x508000, 0x50FFFF, "UA"),
    (0x501C00, 0x501FFF, "HR"), (0x502C00, 0x502FFF, "LV"), (0x503C00, 0x503FFF, "LT"),
    (0x505C00, 0x505FFF, "SK"), (0x506C00, 0x506FFF, "SI"), (0x507C00, 0x507FFF, "UZ"),
    (0x510000, 0x5103FF, "BY"), (0x511000, 0x5113FF, "EE"), (0x514000, 0x5143FF, "GE"),
    (0x600000, 0x6003FF, "AM"), (0x600800, 0x600BFF, "AZ"), (0x683000, 0x6833FF, "KZ"),
    (0x700000, 0x700FFF, "AF"), (0x702000, 0x702FFF, "BD"), (0x704000, 0x704FFF, "MM"),
    (0x706000, 0x706FFF, "KW"), (0x708000, 0x708FFF, "LA"), (0x70A000, 0x70AFFF, "NP"),
    (0x70C000, 0x70C3FF, "OM"), (0x70E000, 0x70EFFF, "KH"), (0x710000, 0x717FFF, "SA"),
    (0x718000, 0x71FFFF, "KR"), (0x720000, 0x727FFF, "KP"), (0x728000, 0x72FFFF, "IQ"),
    (0x730000, 0x737FFF, "IR"), (0x738000, 0x73FFFF, "IL"), (0x740000, 0x747FFF, "JO"),
    (0x748000, 0x74FFFF, "LB"), (0x750000, 0x757FFF, "MY"), (0x758000, 0x75FFFF, "PH"),
    (0x760000, 0x767FFF, "PK"), (0x768000, 0x76FFFF, "SG"), (0x770000, 0x777FFF, "LK"),
    (0x778000, 0x77FFFF, "SY"), (0x780000, 0x7BFFFF, "CN"), (0x7C0000, 0x7FFFFF, "AU"),
    (0x800000, 0x83FFFF, "IN"), (0x840000, 0x87FFFF, "JP"), (0x880000, 0x887FFF, "TH"),
    (0x888000, 0x88FFFF, "VN"), (0x890000, 0x890FFF, "YE"), (0x894000, 0x894FFF, "BH"),
    (0x895000, 0x8953FF, "BN"), (0x896000, 0x896FFF, "AE"), (0x899000, 0x8993FF, "TW"),
    (0x8A0000, 0x8A7FFF, "ID"), (0xA00000, 0xAFFFFF, "US"), (0xC00000, 0xC3FFFF, "CA"),
    (0xC80000, 0xC87FFF, "NZ"), (0xE00000, 0xE3FFFF, "AR"), (0xE40000, 0xE7FFFF, "BR"),
    (0xE80000, 0xE80FFF, "CL"), (0xE84000, 0xE84FFF, "EC"), (0xE88000, 0xE88FFF, "PY"),
    (0xE8C000, 0xE8CFFF, "PE"), (0xE90000, 0xE90FFF, "UY"), (0xE94000, 0xE94FFF, "BO"),
]


def country_from_hex(code):
    """'AE0384' -> ('United States', 'US'). Used when the registration doesn't tell."""
    try:
        number = int(code or "", 16)
    except ValueError:
        return "-", None
    iso = next((c for low, high, c in HEX_BLOCKS if low <= number <= high), None)
    names = {c: name for name, c in PREFIXES.values()} | {"TW": "Taiwan"}
    return (names[iso], iso) if iso else ("-", None)


def country_from_reg(reg, country_id=None):
    reg = (reg or "").upper()
    if country_id == 236:  # FR24's ID for the US; military serials have no prefix
        return "United States", "US"
    if reg.startswith("B-"):  # shared by four places, told apart by what follows
        if reg[2:].isdigit() and len(reg) == 7:
            return "Taiwan", "TW"
        if reg[2:3] in ("H", "K", "L") and reg[2:].isalpha():
            return "Hong Kong", "HK"
        if reg[2:3] == "M" and reg[2:].isalpha():
            return "Macau", "MO"
    for prefix in sorted(PREFIXES, key=len, reverse=True):
        if reg.startswith(prefix):
            return PREFIXES[prefix]
    return "-", None


def tablet_zone(ts):
    """The app shows every airport's times in the tablet's own time zone."""
    local = datetime.fromtimestamp(ts, ZoneInfo(TABLET_TZ))
    return {"offset": int(local.utcoffset().total_seconds()), "abbr": local.strftime("%Z")}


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


# flags keep their own shape: width for each height of 1, when it isn't the usual 1.5
FLAG_SHAPES = {
    "GB": 2, "CA": 2, "AU": 2, "NZ": 2, "IE": 2, "HU": 2, "BY": 2, "ET": 2, "PH": 2, "CU": 2, "JO": 2, "KW": 2, "AE": 2,
    "KZ": 2, "UZ": 2, "BA": 2, "ME": 2, "MK": 2, "MD": 2, "AZ": 2, "JM": 2, "BS": 2, "LK": 2, "NG": 2, "ZW": 2, "FJ": 1.9,
    "QA": 2.55, "IR": 1.75, "MX": 1.75, "DE": 1.67, "LU": 1.67, "BG": 1.67, "LT": 1.67, "CR": 1.67, "FI": 1.64, "AR": 1.6,
    "PL": 1.6, "SE": 1.6, "EE": 1.57, "BR": 1.43, "IL": 1.38, "NO": 1.38, "IS": 1.39, "DK": 1.32, "BE": 1.15, "CH": 1,
}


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


# colours that are off in the flag files, and what the app shows
FLAG_FIXES = {"UZ": {"#94acd4": "#0099b5", "#00a900": "#1eb53a", "#b73000": "#ce1126"}}


def flag_image(iso):
    """Flat flag like the app's, 26 high, or None if it isn't available."""
    if not iso:
        return None
    if iso == "US":
        return us_flag()
    try:
        width = round(26 * FLAG_SHAPES.get(iso, 1.5))
        drawing = Path(FLAG_DIR, f"{iso.lower()}.svg").read_text()
        for wrong, right in FLAG_FIXES.get(iso, {}).items():
            drawing = drawing.replace(wrong, right)
        png = subprocess.run(["rsvg-convert", "-w", str(width), "-h", "26"], input=drawing.encode(),
                             capture_output=True, check=True, timeout=10).stdout
        flag = Image.open(io.BytesIO(png)).convert("RGBA")
        edge = Image.new("RGBA", flag.size)  # a thin line around it, so white flags don't vanish
        ImageDraw.Draw(edge).rectangle([0, 0, flag.width - 1, 25], outline=(0, 0, 0, 32))
        return Image.alpha_composite(flag, edge)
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


def altitude_icon():
    """Side-on plane above an up/down arrow, traced from the app. Drawn 8x then shrunk."""
    big = Image.new("RGBA", (760, 576))
    d = ImageDraw.Draw(big)
    plane = [(150, 143), (230, 192), (327, 192), (267, 101), (276, 92), (290, 95), (425, 189), (500, 193),
             (540, 202), (565, 217), (567, 232), (545, 249), (200, 249), (150, 143)]
    arrow = [[(358, 302), (358, 490)], [(308, 350), (358, 300), (408, 350)], [(308, 440), (358, 490), (408, 440)]]
    for path in [plane] + arrow:
        d.line(path, fill="#3a3a3a", width=21, joint="curve")
        for x, y in path:
            d.ellipse([x - 10, y - 10, x + 10, y + 10], fill="#3a3a3a")
    return big.resize((95, 72), Image.LANCZOS)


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
    """See-through dark strip that fades evenly from the left edge to nothing."""
    mask = Image.new("L", (width, 1))
    mask.putdata([round(alpha * (1 - x / width)) for x in range(width)])
    strip = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    strip.putalpha(mask.resize((width, height)))
    return strip


def add_top10_strip(card, rank, viewers, start=140):
    """Lay the see-through '#1 Worldwide / Tracked by' strip over the top of the photo."""
    gold = "#e8bd45"
    out = card.convert("RGBA")
    out.alpha_composite(Image.new("RGBA", (W, 51), (64, 64, 64, 201)), (0, start))
    out = out.convert("RGB")
    g = ImageDraw.Draw(out)
    mid, bold, plain = start + 26, font(24, True), font(24)

    g.text((16, mid), f"#{rank}", font=bold, fill=gold, anchor="lm")
    g.text((16 + g.textlength(f"#{rank} ", bold), mid), "Worldwide", font=plain, fill=gold, anchor="lm")

    g.rounded_rectangle([512, start + 14, 565, start + 37], 4, fill=gold)
    g.text((538, mid), "LIVE", font=font(18, medium=True), fill="#5c4814", anchor="mm")
    # people icon, drawn large then shrunk for smooth edges
    k = 8
    people = Image.new("L", (32 * k, 20 * k))
    p = ImageDraw.Draw(people)
    for cx, head, r, half, top, bottom in ((6.7, 5.1, 2.9, 5.8, 8.7, 16.5), (25.5, 5.1, 2.9, 5.8, 8.7, 16.5),
                                           (16.2, 4.5, 3.5, 6.4, 8.7, 19)):
        if cx == 16.2:  # a thin gap around the one in front
            p.rounded_rectangle([(cx - half - 1.1) * k, (top - 1) * k, (cx + half + 1.1) * k, 20 * k], 5 * k, fill=0)
        p.ellipse([(cx - r) * k, (head - r) * k, (cx + r) * k, (head + r) * k], fill=255)
        p.rounded_rectangle([(cx - half) * k, top * k, (cx + half) * k, bottom * k], 4 * k, fill=255)
        p.rectangle([(cx - half) * k, (bottom - 4) * k, (cx + half) * k, bottom * k], fill=255)
    out.paste(gold, (468, start + 16), people.resize((32, 20), Image.LANCZOS))

    count = f"{viewers:,}"
    g.text((456, mid), count, font=bold, fill=gold, anchor="rm")
    g.text((456 - g.textlength(count, bold), mid), "Tracked by ", font=plain, fill=gold, anchor="rm")
    return out


def blue_bar(label, x):
    bar = Image.new("RGB", (W, 67), "#327cb7")
    g = ImageDraw.Draw(bar)
    g.text((x, 34), label, font=font(26, True), fill=WHITE, anchor="lm")
    g.line([(541, 27), (551, 37), (561, 27)], fill=WHITE, width=2, joint="curve")
    return bar


def recent_flights_bar(reg):
    bar = blue_bar(f"Recent {reg} flights", 124)
    g = ImageDraw.Draw(bar)
    g.rectangle([60, 18, 95, 50], outline=WHITE, width=2)  # calendar
    g.line([(60, 26), (95, 26)], fill=WHITE, width=2)
    for x in (69, 86):
        g.line([(x, 13), (x, 21)], fill=WHITE, width=2)
    for x in (67, 76, 85):
        for y in (32, 41):
            g.rectangle([x, y, x + 3, y + 3], fill=WHITE)
    return bar


def draw_times(g, y, labels, values, dot=None):
    """One grey row with a departure and an arrival time, its top line at y."""
    g.rectangle([0, y, W, y + 59], fill="#dddddd")
    for line in ([0, y, W, y], [290, y, 290, y + 59], [0, y + 59, W, y + 59]):
        g.line(line, fill=WHITE, width=4)
    for x, right, label, ts in zip((13, 305), (276, 566), labels, values):
        g.text((x, y + 17), label, font=font(22, medium=True), fill=LABEL)
        clock = datetime.fromtimestamp(ts, ZoneInfo(TABLET_TZ)).strftime("%I:%M %p") if ts else "-"
        clock, _, half = clock.partition(" ")
        if half:
            g.text((right, y + 40), half, font=font(15), fill=DARK, anchor="rs")
            right -= g.textlength(half, font(15)) + 3
        g.text((right, y + 40), clock, font=font(30), fill=DARK, anchor="rs")
        if dot and ts and x > 290:
            left = right - g.textlength(clock, font(30)) - 19
            g.ellipse([left, y + 22, left + 13, y + 35], fill=dot)


def diverting_arrow():
    """The red arrow bending away from the grey one, 80 x 80, traced from the app."""
    big = Image.new("RGBA", (640, 640), (0, 0, 0, 0))
    g = ImageDraw.Draw(big)
    for left, right in ((297, 323), (335, 358), (370, 440)):
        g.rectangle([left, 213, right, 266], fill="#a3a29f")
    g.polygon([(435, 163), (516, 240), (435, 316)], fill="#a3a29f")
    curve = [(135, 240)]
    for i in range(41):
        k = i / 40
        curve.append(tuple((1 - k) ** 3 * a + 3 * (1 - k) ** 2 * k * b + 3 * (1 - k) * k ** 2 * c + k ** 3 * d
                           for a, b, c, d in ((200, 290, 270, 370), (240, 240, 430, 430))))
    g.line(curve + [(440, 430)], fill=RED, width=54, joint="curve")
    g.polygon([(435, 353), (516, 430), (435, 506)], fill=RED)
    return big.resize((80, 80), Image.LANCZOS)


def diverting_bar(airport):
    """The red bar under the route that names the new airport."""
    k = 4  # drawn large then shrunk for smooth edges
    bar = Image.new("RGB", (W * k, 56 * k), WHITE)
    g = ImageDraw.Draw(bar)
    g.rounded_rectangle([0, 3 * k, W * k - 1, 56 * k - 1], 6 * k, fill=RED)
    city = ((airport.get("position") or {}).get("region") or {}).get("city") or airport.get("name") or "Unknown"
    iata = (airport.get("code") or {}).get("iata")
    label = f"DIVERTING TO — {city}".upper() + (f" ({iata})" if iata else "")
    size = 20
    while size > 14 and g.textlength(label, font(size * k, True)) > (W - 90) * k:
        size -= 0.5
    face = font(size * k, True)
    left = (W * k - g.textlength(label, face) - 42 * k) / 2
    g.ellipse([left, 14 * k, left + 31 * k, 45 * k], outline=WHITE, width=2 * k)
    g.line([(left + 15.5 * k, 21 * k), (left + 15.5 * k, 32 * k)], fill=WHITE, width=round(2.4 * k))
    g.ellipse([left + 14 * k, 35.5 * k, left + 17 * k, 38.5 * k], fill=WHITE)
    g.text((left + 42 * k, 30 * k), label, font=face, fill=WHITE, anchor="lm")
    return bar.resize((W, 56), Image.LANCZOS)


LEVEL = 250  # feet a minute: FR24 calls 128 level, and 512 a climb or a descent


def stage_icon(vertical_speed):
    """(picture, how far its corner is from the middle of the route's circle): climbing, level or coming down."""
    if abs(vertical_speed or 0) < LEVEL:
        return plane_icon(52, fill=YELLOW), 26
    return Image.open(Path(__file__).with_name("takeoff_icon.png" if vertical_speed > 0 else "landing_icon.png")), 30


def hours_minutes(seconds):
    hours, minutes = divmod(max(0, int(seconds)) // 60, 60)
    return f"{hours:02}:{minutes:02}"


def schedule_block(times, number, moment):
    """Scheduled and real times, how far along it is, and the 'More' bar. Without a timetable the first row is left out."""
    planned, real = times.get("scheduled") or {}, (times.get("real") or {}).get("departure")
    eta, (flown, to_go) = (times.get("estimated") or {}).get("arrival"), times.get("distances") or (None, None)
    block = Image.new("RGB", (W, 295), GREY)  # its top is at 619 on the card
    g = ImageDraw.Draw(block)
    draw_times(g, 2, ("SCHEDULED", "SCHEDULED"), (planned.get("departure"), planned.get("arrival")))
    draw_times(g, 61, ("ACTUAL", "ESTIMATED"), (real, eta), DELAY_COLORS.get(times.get("delay_color")))
    done = None
    if real and eta and eta > real:
        done = (moment - real) / (eta - real)
    elif flown is not None and flown + to_go:
        done = flown / (flown + to_go)
    if done is not None:
        x = round(13 + 554 * min(max(done, 0.037), 0.963))  # the plane stays on the line
        g.rectangle([13, 153, 567, 156], fill="#cecece")
        g.rectangle([13, 152, x - 20, 156], fill="#f8c126")
        plane = plane_icon(44, fill="#6a6a6a")
        block.paste(plane, (x - 22, 133), plane)
    left = [f"{flown:,.0f} NM"] if flown is not None else []
    right = [f"{to_go:,.0f} NM"] if to_go is not None else []
    if real:
        left.append(f"{hours_minutes(moment - real)} ago")
    if eta:
        right.append(f"in {hours_minutes(eta - moment)}")
    g.text((13, 201), ", ".join(left), font=font(20, medium=True), fill=LABEL, anchor="lm")
    g.text((567, 201), ", ".join(right), font=font(20, medium=True), fill=LABEL, anchor="rm")
    bar = blue_bar(f"More {number} information", 133)
    icon = Image.open(INFO_ICON).convert("RGBA")
    bar.paste(icon, (50, 2), icon)
    block.paste(bar, (0, 228))
    return block if planned.get("departure") and planned.get("arrival") else block.crop((0, 59, W, 295))


def assemble(card, header, flight, has_photo, schedule=None, diverted_to=None):
    """Stack header, photo area, route, red bar if it diverts, details, 'Recent flights' bar and altitude."""
    photo_part = card.crop((0, 140, W, 467)) if has_photo else Image.open(NO_PHOTO).convert("RGB")
    middle = [card.crop((0, 467, W, 619))]
    if diverted_to:
        middle.append(diverting_bar(diverted_to))
    middle += [schedule, card.crop((0, 681, W, 930))] if schedule else [card.crop((0, 619, W, 930))]
    parts = [header, photo_part, *middle,
             recent_flights_bar(flight.registration or "N/A"), card.crop((0, 930, W, H))]
    out = Image.new("RGB", (W, sum(p.height for p in parts)), GREY)
    y = 0
    for part in parts:
        out.paste(part, (0, y))
        y += part.height
    return out


def add_map_area(card, map_picture=None):
    """The full tablet screen, with the map area on the right (plain grey without a map)."""
    out = Image.new("RGB", (W + MAP_W, SCREEN_H), "#808080")
    if map_picture:
        out.paste(map_picture, (W, 0))
    # the app darkens the top of the map, so the logo and status icons stand out
    fade = Image.new("L", (1, 170))
    fade.putdata([round(143 * (1 - y / 170)) for y in range(170)])
    out.paste((0, 0, 0), (W, 0), fade.resize((MAP_W, 170)))
    out.paste(card.crop((0, 0, W, min(card.height, TOOLBAR_Y))), (0, 0))
    logo = Image.open(MAP_LOGO).convert("RGBA")
    logo = logo.resize((298, round(298 * logo.height / logo.width)), Image.LANCZOS)
    out.paste(logo, (851, 60), logo)  # same spot as the app
    return out


ICON_HOURS = {"gmail": (6, 19)}  # icons that only arrive between these hours on the tablet's clock


def tablet_day(date):
    """One made-up but fixed day: (unplugged at, plugged in at, lowest charge, how busy each half hour is)."""
    dice = random.Random(f"battery {date}")
    zone = ZoneInfo(TABLET_TZ)
    wake = datetime(date.year, date.month, date.day, 10, tzinfo=zone).timestamp() + dice.randint(-20, 20) * 60
    night = date + timedelta(days=1)
    bed = datetime(night.year, night.month, night.day, 2, 15, tzinfo=zone).timestamp() + dice.randint(-60, 60) * 60
    return wake, bed, dice.randint(3, 15), [dice.uniform(0.5, 1.5) for _ in range(40)]


def tablet_battery(moment):
    """(percent, charging): full at about 10 AM, down all day, on the charger from late at night."""
    date = datetime.fromtimestamp(moment, ZoneInfo(TABLET_TZ)).date()
    if moment < tablet_day(date)[0]:
        date -= timedelta(days=1)  # still last night
    wake, bed, low, busy = tablet_day(date)
    if moment < bed:
        def used(until):
            halves, part = divmod((until - wake) / 1800, 1)
            return sum(busy[:int(halves)]) + busy[int(halves)] * part
        return round(100 - (100 - low) * used(moment) / used(bed)), False
    hours = (moment - bed) / 3600  # quick up to 80%, then slower, like a real charger
    to_80 = (80 - low) / 50
    return int(min(low + 50 * hours if hours < to_80 else 80 + 20 * (hours - to_80), 100)), True


def tablet_notifications(moment, catalog):
    """(icons, whether there are more). A new one comes in at the front every half hour, until they get cleared.

    Two icons are always there and come last, so they only show when there's room."""
    def hour(half_hour):
        return datetime.fromtimestamp(half_hour * 1800, ZoneInfo(TABLET_TZ)).hour

    def arrived(half_hour):
        possible = [p for p in catalog if ICON_HOURS.get(p.stem, (0, 24))[0] <= hour(half_hour) < ICON_HOURS.get(p.stem, (0, 24))[1]]
        return random.Random(f"icon {half_hour}").choice(possible)

    def cleared(half_hour):  # not while asleep
        return not 4 <= hour(half_hour) < 10 and random.Random(f"clear {half_hour}").random() < 0.12

    now, new = int(moment // 1800), []
    while len(new) < 3 and not cleared(now - len(new)):
        new.append(arrived(now - len(new)))
    icons = new + sorted((NOTIFICATION_ICONS / "always").glob("*.png"))
    return icons[:3], len(icons) > 3


def add_tablet_bars(screen, moment, level=None):
    """The tablet's status bar, the app's bottom toolbar and the tablet's navigation bar."""
    local = datetime.fromtimestamp(moment, ZoneInfo(TABLET_TZ))
    battery, charging = tablet_battery(moment)  # made up, but always the same for the same moment
    if level is not None:
        battery, charging = level, False
    icons = Image.open(TABLET_ICONS).convert("RGBA")
    g = ImageDraw.Draw(screen)
    light = "#f0f0f0"

    def icon(box, x, y):
        part = icons.crop(box)
        screen.paste(part, (x, y), part)

    # status bar, left: time, date, notifications
    clock, day = local.strftime("%I:%M").lstrip("0"), f"{local:%a, %b} {local.day}"
    x = 35
    g.text((x, 28), clock, font=font(25), fill=light, anchor="ls")
    x += g.textlength(clock, font(25)) + 18
    g.text((x, 28), day, font=font(25), fill=light, anchor="ls")
    x = round(x + g.textlength(day, font(25)) + 14)
    # up to three, repeats allowed like on the real tablet, then a dot for "more"
    notifications, more = tablet_notifications(moment, sorted(NOTIFICATION_ICONS.glob("*.png")))
    for path in notifications:
        part = Image.open(path).convert("RGBA")
        screen.paste(part, (x, 6), part)
        x += 33
    if more:
        g.ellipse([x + 11, 16, x + 17, 22], fill=light)

    # status bar, right: sound off, location, wifi, battery
    level = f"{battery}%"
    g.text((1949, 28), level, font=font(25), fill=light, anchor="rs")
    icon((130, 81, 217, 109), round(1949 - g.textlength(level, font(25)) - 92), 6)
    scale = 4  # drawn large then shrunk for smooth edges
    shape = Image.new("L", (14 * scale, 21 * scale))
    b = ImageDraw.Draw(shape)
    b.rounded_rectangle([3.5 * scale, 0, 10.5 * scale, 8 * scale], 1.5 * scale, fill=90)
    b.rounded_rectangle([0, 3 * scale, 14 * scale - 1, 21 * scale - 1], 3 * scale, fill=90)
    charged = shape.point(lambda v: 240 if v else 0)
    empty = 0 if battery >= 100 else round((20.5 - 0.16 * min(max(battery, 0), 100)) * scale)  # all white when full, tip included
    shape.paste(charged.crop((0, empty, shape.width, shape.height)), (0, empty))
    if charging and battery < 100:  # a bolt: white over the empty part, cut out of the full part
        bolt = Image.new("L", shape.size)
        corners = [(5.5, 6.3), (8.6, 6.3), (7.7, 9.6), (10.6, 10.1), (4.7, 17), (5.9, 12.7), (3.1, 11.8)]
        ImageDraw.Draw(bolt).polygon([(x * scale, y * scale) for x, y in corners], fill=255)
        colors = Image.new("L", shape.size, 250)
        colors.paste(0, (0, empty, shape.width, shape.height))
        shape.paste(colors, (0, 0), bolt)
    screen.paste((255, 255, 255), (1952, 9), shape.resize((14, 21), Image.LANCZOS))

    # app toolbar, with the soft shadow it casts on the panel
    for i in range(6):
        row = screen.crop((0, TOOLBAR_Y - 6 + i, W, TOOLBAR_Y - 5 + i))
        screen.paste(row.point(lambda v, i=i: round(v * (1 - 0.035 * (i + 1)))), (0, TOOLBAR_Y - 6 + i))
    g.rectangle([0, TOOLBAR_Y, W - 1, NAV_Y - 1], fill="#303030")
    icon((0, 0, 578, 81), 0, TOOLBAR_Y + 4)

    # navigation bar: solid under the panel, see-through over the map
    g.rectangle([0, NAV_Y, W - 1, SCREEN_H], fill="#262626")
    strip = screen.crop((W, NAV_Y, W + MAP_W, SCREEN_H))
    screen.paste(strip.point(lambda v: round(v * 0.63)), (W, NAV_Y))
    buttons = Image.new("L", (930 * scale, 32 * scale))
    b = ImageDraw.Draw(buttons)
    line = 2 * scale
    for cx in (12, 22.5, 33):  # recent apps
        b.rounded_rectangle([(cx - 1) * scale, 3 * scale, (cx + 1) * scale, 28 * scale], scale, fill=185)
    b.rounded_rectangle([449 * scale, 3 * scale, 475 * scale, 29 * scale], 8 * scale, outline=200, width=line)  # home
    b.line([(p * scale, q * scale) for p, q in ((909, 3), (896, 16), (909, 29))], fill=200, width=line, joint="curve")
    screen.paste((255, 255, 255), (538, 1193), buttons.resize((930, 32), Image.LANCZOS))
    return screen


def render_card(flight, details, photo=None, credit=None, top10=None, moment=None, map_picture=None,
                only_card=False, battery=None):
    """The whole tablet screen, or with only_card just the panel without the map and the tablet's bars."""
    im = Image.new("RGB", (W, H), GREY)
    g = ImageDraw.Draw(im)

    def text(x, y, s, size, color=DARK, bold=False, anchor="la", max_width=None, medium=False):
        s, f = str(s), font(size, bold, medium)
        if max_width and g.textlength(s, f) > max_width:
            while s and g.textlength(s + "…", f) > max_width:
                s = s[:-1]
            s += "…"
        g.text((x, y), s, font=f, fill=color, anchor=anchor)

    def paste(icon, x, y):
        im.paste(icon, (x, y), icon)

    def pair(x, y, label, value, max_width):
        text(x, y, label, 18, LABEL, medium=True)
        text(x, y + 26, value, 25, max_width=max_width)

    def label_note(x, y, label, note):
        """Dark '(note)' after a label, e.g. AGE (Feb 1960)."""
        text(x + g.textlength(label, font(18, medium=True)) + 11, y, f"({note})", 18, DARK, medium=True)

    aircraft = details.get("aircraft") or {}
    airport = details.get("airport") or {}
    times = details.get("time") or {}
    code = flight.aircraft_code or "N/A"

    # header (positions measured from the app)
    company, flown_by = details.get("airline") or {}, (details.get("owner") or {}).get("name")
    flown_by = flown_by if company.get("name") and flown_by != company["name"] else None
    header_h, up, middle = (155, 8, 93) if flown_by else (140, 0, 86)  # an extra line makes the header taller
    g.rectangle([0, 0, W, header_h], fill=DARK)
    g.line([(58, middle), (36, middle)], fill=WHITE, width=3)
    g.line([(46, middle - 11), (35, middle), (46, middle + 11)], fill=WHITE, width=3, joint="curve")
    operator = (details.get("airline") or details.get("owner") or {}).get("name") or "Private owner"
    identification = details.get("identification") or {}
    title = identification.get("callsign") or flight.callsign
    title = None if title in ("", "N/A") else title
    number = (identification.get("number") or {}).get("default")

    def badge(x, label, color, ink=WHITE):
        width = g.textlength(label, font(18, medium=True)) + 14
        g.rounded_rectangle([x, 59 - up, x + width, 86 - up], 5, fill=color)
        text(x + 7, 73 - up, label, 18, ink, anchor="lm", medium=True)
        return x + width + 7

    x = 93 if title else 100
    if title:
        size = 34.5
        while g.textlength(title, font(size, True)) > 260 and size > 8:  # only made-up ones are this long
            size -= 1
        text(x, 74 - up, title, size, "#f5b81c", True, "lm")
        x += g.textlength(title, font(size, True)) + 9
        if number and number != title:
            x = badge(x, number, "#d5d3d4", "#4f4f4f")
    x = badge(x, code, "#0b639c")
    if details.get("squawk") in EMERGENCY_SQUAWKS:
        badge(x, details["squawk"], "#d73737")
    text(93, 110 - up, operator, 23.3, WHITE, anchor="lm", max_width=335)
    if flown_by:
        text(93, 132, f"Operated by {flown_by}", 23.3, "#dadada", anchor="lm", max_width=345)
    logo = Image.open(LOGO).convert("RGBA")
    logo = logo.resize((114, round(114 * logo.height / logo.width)), Image.LANCZOS)
    paste(logo, 446, header_h - 42)
    # star (decoration only, the app hides it for the military and when there is no callsign)
    star = [(545, 55), (550, 65), (562, 66), (553, 74), (556, 86), (545, 80), (534, 86), (537, 74),
            (528, 66), (540, 65)]
    if title and not MILITARY.search(operator or ""):
        g.line(star + star[:2], fill=YELLOW, width=3, joint="curve")
    header = im.crop((0, 0, W, header_h))

    # photo: fill the box, centre-cropped
    top, box_h = 140, 327
    g.rectangle([0, top, W, top + box_h], fill="#b7c3d0")
    if photo:
        scale = max(W / photo.width, box_h / photo.height)
        p = photo.resize((round(photo.width * scale), round(photo.height * scale)), Image.LANCZOS)
        left, upper = (p.width - W) // 2, (p.height - box_h) // 2
        im.paste(p.crop((left, upper, left + W, upper + box_h)), (0, top))
        if credit:
            paste(fade_strip(290, 47, 62), 0, top + box_h - 47)
            text(13, top + box_h - 24, f"© {credit}", 18, WHITE, anchor="lm", max_width=W - 30)

        add_photo_dots(im, photo_dots(details) or 2)  # your own photo on a plane without any: that one + the upload page

    # "open photo" button, bottom right of the photo (decoration only)
    bx, by = 532, top + box_h - 49
    g.line([(bx + 14, by + 3), (bx, by + 3), (bx, by + 33), (bx + 31, by + 33), (bx + 31, by + 19)],
           fill=WHITE, width=3, joint="curve")
    g.line([(bx + 14, by + 19), (bx + 31, by + 2)], fill=WHITE, width=3)
    g.line([(bx + 20, by + 2), (bx + 32, by + 2), (bx + 32, by + 14)], fill=WHITE, width=3)

    # route
    diverted_to = airport.get("diverted_to")
    for cx, key in ((145, "origin"), (437, "destination")):
        a = airport.get(key) or {}
        iata = (a.get("code") or {}).get("iata") or "N/A"
        city = ((a.get("position") or {}).get("region") or {}).get("city") or "Not available"
        tz = a.get("timezone") or {}
        color = "#999999" if diverted_to and key == "destination" else DARK  # it isn't going there anymore
        size = 74
        while len(iata) > 3 and g.textlength(iata, font(size)) > 205 and size > 8:  # made-up codes can be long
            size -= 1
        text(cx, 474 + (74 - size) * 0.6, iata, size, color, anchor="ma")
        text(cx, 555, city.upper(), 23, color, anchor="ma", max_width=270)
        leg_time = (times.get("real") or {}).get("departure") if key == "origin" else \
            (times.get("estimated") or {}).get("arrival")
        if tz.get("offset") is not None or leg_time:
            text(cx, 587, timezone_label(tablet_zone(leg_time or moment or time.time())), 18, "#999999", anchor="ma", medium=True)
    g.line([290, 467, 290, 620], fill=WHITE, width=4)
    g.ellipse([254, 481, 326, 553], fill=WHITE)
    if diverted_to:
        paste(diverting_arrow(), 250, 477)
    else:
        icon, half = stage_icon(flight.vertical_speed)
        paste(icon, 290 - half, 517 - half)

    # times
    planned = times.get("scheduled") or {}
    schedule = schedule_block(times, number or title or "flight", moment or time.time()) \
        if planned.get("departure") and planned.get("arrival") \
        or number and (times.get("real") or {}).get("departure") and (times.get("estimated") or {}).get("arrival") else None
    draw_times(g, 621, ("ACTUAL", "ESTIMATED"), ((times.get("real") or {}).get("departure"),
                                                 (times.get("estimated") or {}).get("arrival")))

    # aircraft block
    g.rectangle([0, 683, 89, H], fill="#dcdcdc")
    g.line([91, 682, 91, H], fill=WHITE, width=4)
    paste(plane_icon(52, outline="#444444").rotate(90), 20, 704)
    model = (aircraft.get("model") or {}).get("text") or code
    pair(118, 700, "AIRCRAFT TYPE", model, W - 140)
    label_note(118, 700, "AIRCRAFT TYPE", code)
    g.line([118, 768, 556, 768], fill=WHITE, width=3)
    pair(118, 782, "REGISTRATION", flight.registration or "N/A", 220)
    country, iso = country_from_reg(flight.registration, aircraft.get("countryId"))
    if not iso:
        country, iso = country_from_hex(aircraft.get("hex"))
    flag = flag_image(iso)
    if flag:
        text(350, 782, "COUNTRY OF REG.", 18, LABEL, medium=True)
        paste(flag, 350, 806)
    else:
        pair(350, 782, "COUNTRY OF REG.", country, 215)
    pair(118, 857, "SERIAL NUMBER (MSN)", aircraft.get("msn") or "-", 220)
    pair(350, 857, "AGE", aircraft.get("age") or "-", 215)
    built = aircraft.get("built")
    if built:
        label_note(350, 857, "AGE", built)

    # altitude block
    g.line([0, 930, W, 930], fill=WHITE, width=4)
    paste(altitude_icon(), 0, 943)
    pair(118, 948, "BAROMETRIC ALTITUDE", f"{flight.altitude:,} ft", 220)
    pair(350, 948, "VERTICAL SPEED", f"{flight.vertical_speed:+,} fpm" if flight.vertical_speed else "0 fpm", 215)
    out = assemble(im, header, flight, photo is not None, schedule, diverted_to)
    if top10:
        out = add_top10_strip(out, *top10, start=header_h)
    if only_card:
        return out.crop((0, 38, W, out.height - 17))  # the status bar's space at the top isn't needed
    return add_tablet_bars(add_map_area(out, map_picture), moment or time.time(), battery)
