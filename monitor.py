"""
FR24 Rare Plane Monitor — Main Scanner
Queries by type/reg/airline, routes to main or filtered webhook.
Saves seen aircraft registrations and daily log for dedup and summary.
"""

import os
import sys
import json
import time
import asyncio
import logging
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import FlightRadarAPI.api as fr24_library
from FlightRadarAPI import FlightRadar24API
from fr24 import FR24
from fr24.grpc import FlightDetailsParams, flight_details
from fr24.proto import parse_data
from fr24.proto.v1_pb2 import FlightDetailsResponse

from aircraft_names import get_aircraft_name
from discord_utils import card_button, send_discord

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per photo otherwise
log = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────

FR24_USERNAME             = os.environ.get("FR24_USERNAME", "")
FR24_PASSWORD             = os.environ.get("FR24_PASSWORD", "")
DISCORD_WEBHOOK_URL       = os.environ.get("DISCORD_WEBHOOK_URL", "")
DISCORD_WEBHOOK_FILTERED  = os.environ.get("DISCORD_WEBHOOK_FILTERED", "")
DISCORD_MESSAGE_DELAY     = 1.5

# FR24 answers "429 Too Many Requests" if asked too much too fast
TYPES_PER_QUERY   = 10   # types asked for in one lookup
QUERY_DELAY       = 3    # seconds between lookups
RATE_LIMIT_WAIT   = 60   # seconds to wait after a 429
PHOTO_DELAY       = 0.3  # seconds between FR24 photo lookups
PHOTO_CONTACT     = os.environ.get("PHOTO_CONTACT", "").strip()  # Planespotters wants this; without it they aren't asked
PHOTO_CACHE_DAYS  = 7    # then look again, in case FR24 picked a new photo
RATE_LIMIT_WAITS  = 2    # waits allowed per scan before giving up

# The library instantly repeats an empty lookup up to 4 times. Once is enough.
fr24_library.FEED_EMPTY_RETRIES = 1

SEEN_AIRCRAFT_FILE = "seen_aircraft.json"
DAILY_LOG_FILE     = "daily_log.json"

# ── Aircraft type watchlist ───────────────────────────────────
WATCHLIST_TYPES = [
    "L188", "ZZZZ", "B2", "B52",
    "A124", "A148", "A310", "A3ST",
    "AN12", "AN22", "AN26", "AN30", "AN32", "AN72", "AN74",
    "B779", "B74S", "B742", "B741", "B732", "B722", "B703", "B720",
    "B717", "B733", "B734", "B735", "B736",
    "B1",
    "DC6", "DC5", "DC4", "DC3", "DC2", "DC10", "DC1", "DC7", "DC87", "DC91", "DC9",
    "C144", "BSCA", "CONC", "BER2", "BER1", "BALL",
    "F1", "F104", "F11", "F12", "F14", "F2", "F22", "F35", "F4", "F5", "F16", "F15", "F18",
    "IL62", "IL76", "IL18",
    "L101", "L410",
    "MD10", "MD11", "MD81", "MD82", "MD83", "MD87", "MD88", "MD90",
    "NIM", "P3", "SGUP",
    "YK50", "YK42", "YK40",
    "VT23", "WHK2", "VC10",
    "V22", "U2",
    "TRID", "T45", "T204", "T2", "T154", "T134",
    "SLCH", "SHIP",
    "BTB2", "RFAL", "CORS",
    "E6", "E3", "E4", "E8", "VC25",
    "F27", "F28", "F100", "F70",
    "D328", "WB57", "KFIR",
]

WATCHLIST_REGS     = ["N990XB"]
WATCHLIST_AIRLINES = ["IGY"]
SQUAWK_WATCH       = ["7500", "7600", "7700"]
RARE_TYPES         = ["E4", "VC25", "CONC", "BSCA"]

FILTERED_AIRLINES = [
    "AVJ", "HYH", "SHY", "UTA", "AFG", "FJO", "SWT", "DHK", "DHL",
    "EXC", "SJY", "LBZ", "RBW", "ANU", "MJT", "SNK", "ARY", "TGN",
    "XPR", "EID", "CGD", "AZG", "KMF", "EAF", "PCE", "CLY", "AAH",
]

# Common regulars: still posted, but to the filtered channel.
# Picked from the May 24 - Oct 4 2026 history: seen every week and 5,000+ times (2,000+ for single airframes).
# Only that airline's planes of that type are sorted out, never the whole type.
FILTERED_COMBOS = {
    "B733": [
        "AKT", "CSS", "JAV", "JDE", "KGZ", "KRE", "NIG", "OEY", "RGM", "SHI",
        "TYA", "UCG", "VBB", "VRH",
    ],
    "B734": [
        "ABR", "ACL", "AKT", "CGF", "CSS", "DAO", "ESF", "GPX", "HAT", "KMI",
        "KRE", "MYU", "RER", "ROI", "SID", "TWI", "UBD", "XKY",
    ],
    "B735": [
        "ANT", "AXV", "CPN", "LKN", "SHI", "SHS", "SYR", "VSV",
    ],
    "B736": [
        "DAH", "WWW",
    ],
}

# Single airframes that are just as common but have no airline listed
FILTERED_REGS = [
    "ZS-TEY", "ZS-TLY",
]

EXCLUDED_COMBOS = [
    {"type": "F100", "airline": "UTY"},
    {"type": "F100", "airline": "QLK"},
    {"type": "B717", "airline": "DAL"},
    {"type": "B717", "airline": "HAL"},
    {"type": "MD11", "airline": "FDX"},
    {"type": "MD11", "airline": "WGN"},
    {"type": "B733", "airline": "EXS"},
]

# ─────────────────────────────────────────────────────────────
# LOOKUP TABLES
# ─────────────────────────────────────────────────────────────

AIRLINE_NAMES = {
    "IGY": "NASA", "DAL": "Delta Air Lines", "AAL": "American Airlines",
    "UAL": "United Airlines", "SWA": "Southwest Airlines", "BAW": "British Airways",
    "DLH": "Lufthansa", "AFR": "Air France", "KLM": "KLM Royal Dutch Airlines",
    "QFA": "Qantas", "SIA": "Singapore Airlines", "UAE": "Emirates",
    "ETH": "Ethiopian Airlines", "MSR": "EgyptAir", "THY": "Turkish Airlines",
    "FDX": "FedEx Express", "UPS": "UPS Airlines", "WGN": "Western Global Airlines",
    "HAL": "Hawaiian Airlines", "ASA": "Alaska Airlines",
    "UTY": "Alliance Airlines", "QLK": "QantasLink", "EXS": "Jet2",
    "AVJ": "Avia Traffic Company", "UTA": "UTair", "AFG": "Ariana Afghan Airlines",
    "SJY": "Sriwijaya Air", "TGN": "Trigana Air", "AZG": "Silk Way Airlines",
    "KMF": "Kam Air", "SWT": "Swiftair", "DHL": "DHL",
}

# ─────────────────────────────────────────────────────────────
# PERSISTENT STORAGE
# ─────────────────────────────────────────────────────────────

def load_seen_aircraft():
    try:
        with open(SEEN_AIRCRAFT_FILE, "r") as f:
            return json.load(f)
    except Exception:
        return {}


def save_seen_aircraft(data):
    try:
        with open(SEEN_AIRCRAFT_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        log.warning(f"Could not save seen aircraft: {e}")


def get_sighting_status(reg, seen_aircraft):
    if not reg or reg == "N/A":
        return "✈️ Unknown registration"
    if reg not in seen_aircraft:
        return "🆕 First ever sighting!"
    last  = seen_aircraft[reg]["last_seen"]
    count = seen_aircraft[reg]["count"]
    try:
        last_dt  = datetime.fromisoformat(last)
        days_ago = (datetime.now(timezone.utc) - last_dt).days
        if days_ago == 0:
            return f"👀 Seen in the past 24 hours ({count} total sightings)"
        if days_ago == 1:
            return f"🔄 Last seen 1 day ago ({count} total sightings)"
        return f"🔄 Last seen {days_ago} days ago ({count} total sightings)"
    except Exception:
        return f"🔄 Seen before ({count} total sightings)"


def update_seen_aircraft(seen_aircraft, flights):
    """Update last_seen every scan, but only bump count once per flight
    (a new FR24 flight ID), not once per scan the flight appears in."""
    now = datetime.now(timezone.utc).isoformat()
    for flight in flights:
        reg = (getattr(flight, "registration", "") or "").upper()
        if not reg or reg == "N/A":
            continue
        fid = getattr(flight, "id", None)
        if reg not in seen_aircraft:
            seen_aircraft[reg] = {"first_seen": now, "last_seen": now, "count": 1,
                                  "last_flight_id": fid}
        else:
            entry = seen_aircraft[reg]
            entry["last_seen"] = now
            if not fid or entry.get("last_flight_id") != fid:
                entry["count"] += 1
                entry["last_flight_id"] = fid
    return seen_aircraft


def already_alerted(flight, seen_aircraft, daily_log):
    """True if this same flight was posted by an earlier scan.
    A flight that starts squawking an emergency code is posted again."""
    fid = getattr(flight, "id", None)
    if not fid:
        return False
    if (getattr(flight, "squawk", "") or "") in SQUAWK_WATCH:
        return fid in daily_log.get("squawk_ids", [])
    reg = (getattr(flight, "registration", "") or "").upper()
    return (seen_aircraft.get(reg, {}).get("last_flight_id") == fid
            or fid in daily_log.get("flight_ids", []))


def load_daily_log():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        with open(DAILY_LOG_FILE, "r") as f:
            data = json.load(f)
            if data.get("date") == today:
                return data
    except Exception:
        pass
    return {"date": today, "total": 0, "rare": 0, "squawk": 0, "filtered": 0, "types": {}}


def save_daily_log(log_data):
    try:
        with open(DAILY_LOG_FILE, "w") as f:
            json.dump(log_data, f)
    except Exception as e:
        log.warning(f"Could not save daily log: {e}")


def update_daily_log(log_data, matched, filtered):
    """Count each flight once per day (by FR24 flight ID), however many scans it shows up in."""
    counted = set(log_data.get("flight_ids", []))
    squawk_ids = set(log_data.get("squawk_ids", []))
    filtered_objs = {id(f) for f in filtered}

    for flight in matched + filtered:
        fid = getattr(flight, "id", None)
        # Squawks are tracked separately so a flight that starts squawking later still counts
        if (getattr(flight, "squawk", "") or "") in SQUAWK_WATCH and fid:
            squawk_ids.add(fid)
        if fid and fid in counted:
            continue
        if fid:
            counted.add(fid)
        if id(flight) in filtered_objs:
            log_data["filtered"] += 1
            continue
        log_data["total"] += 1
        if get_detection_reason(flight) == "rare":
            log_data["rare"] += 1
        ftype = (getattr(flight, "aircraft_code", "") or "N/A").upper()
        log_data["types"][ftype] = log_data["types"].get(ftype, 0) + 1

    log_data["flight_ids"] = sorted(counted)
    log_data["squawk_ids"] = sorted(squawk_ids)
    log_data["squawk"] = len(squawk_ids)
    return log_data

# ─────────────────────────────────────────────────────────────
# FR24 FETCHING
# ─────────────────────────────────────────────────────────────

FR24_HEADERS = {
    "User-Agent": "FlightRadar24/8.29.0 CFNetwork/1492.0.1 Darwin/23.3.0",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
}


def patch_fr24_headers(fr24):
    for attr in ("_session", "session", "_api"):
        obj = getattr(fr24, attr, None)
        if obj and hasattr(obj, "headers"):
            obj.headers.update(FR24_HEADERS)
            log.info(f"Patched headers on fr24.{attr}")
            return
    log.warning("Could not find session object to patch headers")


def build_queries():
    """(label, get_flights parameter, value) for each lookup. Types are grouped."""
    groups = [",".join(WATCHLIST_TYPES[i:i + TYPES_PER_QUERY])
              for i in range(0, len(WATCHLIST_TYPES), TYPES_PER_QUERY)]
    return (
        [("Types", "aircraft_type", g) for g in groups]
        + [("Reg", "registration", r) for r in WATCHLIST_REGS]
        + [("Airline", "airline", a) for a in WATCHLIST_AIRLINES]
    )


def is_rate_limit(error):
    status = getattr(getattr(error, "response", None), "status_code", None)
    return status == 429 or "429" in str(error)


def fetch_flights():
    """Returns (fr24, flights, failed_queries, total_queries).
    flights is None if FR24 couldn't be reached at all (every query failed)."""
    try:
        fr24 = FlightRadar24API()
        patch_fr24_headers(fr24)
    except Exception as e:
        log.error(f"Failed to start FR24 client: {e}")
        return None, None, 0, 0

    queries    = build_queries()
    found      = {}
    done       = 0
    waits_left = RATE_LIMIT_WAITS
    failed     = 0

    while done < len(queries):
        label, param, value = queries[done]
        try:
            flights = fr24.get_flights(**{param: value})
            for f in flights:
                if getattr(f, "id", None):
                    found.setdefault(f.id, f)
            log.info(f"{label} {value}: {len(flights)} flights")
        except Exception as e:
            if is_rate_limit(e):
                if waits_left == 0:
                    # Asking again only keeps us blocked, so leave the rest for the next scan
                    failed += len(queries) - done
                    log.warning(f"Still rate limited (429), skipping the last {len(queries) - done} lookups")
                    break
                waits_left -= 1
                log.warning(f"Rate limited (429). Waiting {RATE_LIMIT_WAIT}s, then retrying {label} {value}")
                time.sleep(RATE_LIMIT_WAIT)
                continue
            failed += 1
            log.warning(f"{label} {value} failed: {e}")
        done += 1
        if done < len(queries):
            time.sleep(QUERY_DELAY)

    log.info(f"Fetched {len(found)} total unique flights ({failed}/{len(queries)} queries failed)")
    if failed == len(queries):
        log.error("Every FR24 query failed")
        return fr24, None, failed, len(queries)
    return fr24, list(found.values()), failed, len(queries)

# ─────────────────────────────────────────────────────────────
# FILTERING
# ─────────────────────────────────────────────────────────────

def get_detection_reason(flight):
    ftype   = (getattr(flight, "aircraft_code", "") or "").upper()
    reg     = (getattr(flight, "registration",  "") or "").upper()
    airline = (getattr(flight, "airline_icao",  "") or "").upper()
    squawk  = (getattr(flight, "squawk",        "") or "")

    if ftype in [t.upper() for t in RARE_TYPES]:
        return "rare"
    if squawk in SQUAWK_WATCH:
        return "squawk"
    if reg in [r.upper() for r in WATCHLIST_REGS]:
        return "registration"
    if airline in [a.upper() for a in WATCHLIST_AIRLINES]:
        return "airline"
    return "type"


def is_filtered(flight):
    ftype   = (getattr(flight, "aircraft_code", "") or "").upper()
    reg     = (getattr(flight, "registration",  "") or "").upper()
    airline = (getattr(flight, "airline_icao",  "") or "").upper()
    if airline in FILTERED_AIRLINES:
        return True
    if (getattr(flight, "squawk", "") or "") in SQUAWK_WATCH:
        return False  # a common plane with an emergency still belongs in the main channel
    return airline in FILTERED_COMBOS.get(ftype, []) or reg in FILTERED_REGS


def is_excluded(flight):
    ftype   = (getattr(flight, "aircraft_code", "") or "").upper()
    airline = (getattr(flight, "airline_icao",  "") or "").upper()
    for combo in EXCLUDED_COMBOS:
        if ftype == combo["type"].upper() and airline == combo["airline"].upper():
            return True
    return False


def matches_watchlist(flight):
    ftype   = (getattr(flight, "aircraft_code", "") or "").upper()
    reg     = (getattr(flight, "registration",  "") or "").upper()
    airline = (getattr(flight, "airline_icao",  "") or "").upper()
    squawk  = (getattr(flight, "squawk",        "") or "")

    if ftype in [t.upper() for t in WATCHLIST_TYPES]:
        return True
    if reg in [r.upper() for r in WATCHLIST_REGS]:
        return True
    if airline in [a.upper() for a in WATCHLIST_AIRLINES]:
        return True
    if squawk in SQUAWK_WATCH:
        return True
    return False

# ─────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────

def fmt(v):
    return str(v) if v not in [None, "", "None", "N/A"] else "N/A"


def get_airline_name(icao):
    icao = (icao or "").upper()
    return AIRLINE_NAMES.get(icao, icao if icao else "N/A")


def get_planespotters_photo(reg):
    """Their rules: say who is asking with a contact address, name the photographer and link to the photo's page."""
    if not reg or reg == "N/A" or not PHOTO_CONTACT:
        return None
    try:
        r = requests.get(f"https://api.planespotters.net/pub/photos/reg/{reg}", timeout=5,
                         headers={"User-Agent": f"FR24Monitor/1.0 (+{PHOTO_CONTACT})"})
        if r.status_code != 200:
            log.warning(f"Planespotters answered {r.status_code} for {reg}: {r.text[:200]}")
            return None
        for photo in r.json().get("photos", []):
            src = (photo.get("thumbnail_large") or photo.get("thumbnail") or {}).get("src")
            if src and photo.get("photographer") and photo.get("link"):  # never a photo without its credit
                return {"url": src, "credit": photo["photographer"], "link": photo["link"], "site": "Planespotters.net"}
    except Exception as e:
        log.warning(f"Planespotters lookup for {reg} failed: {type(e).__name__}")
    return None


def photo_credit(photo):
    """'© Name / Site', linking to the photo's own page. FR24's photos are from JetPhotos."""
    text = f"© {photo['credit']} / {photo.get('site') or 'JetPhotos'}"
    for character in "\\[]*_`":
        text = text.replace(character, "\\" + character)
    return f"[{text}]({photo['link']})" if photo.get("link") else text


def cached_photo(entry):
    """The photo saved for this plane, if FR24 was asked recently enough."""
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(entry["photo"]["checked"])
        return entry["photo"] if age.days < PHOTO_CACHE_DAYS else None
    except (KeyError, TypeError, ValueError):
        return None


async def fetch_fr24_photos(flights):
    """{registration: photo} with the first photo FR24 shows for each plane (hosted by JetPhotos).
    Uses FR24's newer feed: the old one refuses after about 15 lookups a minute."""
    photos = {}
    async with FR24() as fr24:
        for flight in flights:
            try:
                query = FlightDetailsParams(flight_id=int(flight.id, 16), verbose=False)
                response = await flight_details(fr24.http.client, query, fr24.http.grpc_headers)
                response.raise_for_status()
                images = parse_data(response.content, FlightDetailsResponse).unwrap().aircraft_info.images_list
                photos[flight.registration] = {
                    "url":     images[0].medium if images else None,
                    "credit":  images[0].copyright if images else None,
                    "link":    images[0].url if images else None,
                    "checked": datetime.now(timezone.utc).isoformat(),
                }
            except Exception as e:
                log.warning(f"FR24 photo lookup for {flight.registration} failed: {e!r}")
                if is_rate_limit(e):
                    break  # stop asking, the alerts matter more
            await asyncio.sleep(PHOTO_DELAY)
    return photos


def prefetch_images(flights, seen_aircraft):
    """{registration: photo}. FR24's own photo first, Planespotters if it has none."""
    planes = {f.registration: f for f in flights if fmt(getattr(f, "registration", None)) != "N/A"}
    photos = {reg: cached_photo(seen_aircraft.get(reg.upper(), {})) for reg in planes}
    to_ask = [planes[reg] for reg, photo in photos.items() if not photo]
    if to_ask:
        try:
            photos.update(asyncio.run(fetch_fr24_photos(to_ask)))
        except Exception as e:
            log.warning(f"FR24 photos unavailable: {e!r}")

    from_fr24 = sum(bool(p and p["url"]) for p in photos.values())
    missing   = [reg for reg, p in photos.items() if not (p and p["url"])]
    with ThreadPoolExecutor(max_workers=5) as executor:
        for reg, photo in zip(missing, executor.map(get_planespotters_photo, missing)):
            if photo:
                photos[reg] = photo
    found = sum(bool(p and p["url"]) for p in photos.values())
    log.info(f"Photos: {found}/{len(photos)} planes, {from_fr24} from FR24 ({len(to_ask)} looked up)")
    return photos


def get_fr24_link(flight):
    callsign  = getattr(flight, "callsign", "") or ""
    flight_id = getattr(flight, "id",       "") or ""
    if callsign:
        return f"https://www.flightradar24.com/{callsign}/{flight_id}"
    return f"https://www.flightradar24.com/{flight_id}"


def get_jetphotos_link(reg):
    if not reg or reg == "N/A":
        return None
    clean = reg.replace("-", "").replace(" ", "").upper()
    return f"https://www.jetphotos.com/registration/{clean}"


def get_aviationphoto_link(reg):
    if not reg or reg == "N/A":
        return None
    return f"https://www.aviationphotos.net/search/?reg={reg}"


def discord_timestamp(unix_ts):
    try:
        ts = int(unix_ts)
        if ts > 0:
            return f"<t:{ts}:R>"
    except Exception:
        pass
    return "N/A"

# ─────────────────────────────────────────────────────────────
# EMBED COLORS + LABELS
# ─────────────────────────────────────────────────────────────

COLORS = {
    "rare":         0xFF4500,
    "squawk":       0xFFD700,
    "registration": 0x00FF99,
    "airline":      0x1E90FF,
    "type":         0x7289DA,
    "filtered":     0x99AAB5,
}

REASON_LABELS = {
    "rare":         "🚨 RARE AIRCRAFT",
    "squawk":       "⚠️ EMERGENCY SQUAWK",
    "registration": "📋 WATCHED REGISTRATION",
    "airline":      "🏢 WATCHED AIRLINE",
    "type":         "✈️ WATCHED TYPE",
    "filtered":     "📁 FILTERED AIRLINE",
}

SQUAWK_MEANINGS = {
    "7500": "Hijacking",
    "7600": "Radio Failure",
    "7700": "Emergency",
}

# ─────────────────────────────────────────────────────────────
# DISCORD
# ─────────────────────────────────────────────────────────────

def build_embed(flight, reason, image_cache=None, seen_aircraft=None):
    reg      = fmt(getattr(flight, "registration",              None))
    ftype    = fmt(getattr(flight, "aircraft_code",             None))
    callsign = fmt(getattr(flight, "callsign",                  None))
    airline  = fmt(getattr(flight, "airline_icao",              None))
    origin   = fmt(getattr(flight, "origin_airport_iata",       None))
    dest     = fmt(getattr(flight, "destination_airport_iata",  None))
    squawk   = fmt(getattr(flight, "squawk",                    None))
    ts       = getattr(flight, "time",           None)
    alt      = getattr(flight, "altitude",       None)
    spd      = getattr(flight, "ground_speed",   None)
    vspd     = getattr(flight, "vertical_speed", None)
    heading  = getattr(flight, "heading",        None)
    lat      = getattr(flight, "latitude",       None)
    lon      = getattr(flight, "longitude",      None)
    icao24   = fmt(getattr(flight, "icao_24bit", None))

    aircraft_full = get_aircraft_name(ftype)
    airline_full  = get_airline_name(airline)

    try:
        alt_str = f"{int(alt):,} ft" if alt and int(alt) > 0 else "N/A"
    except Exception:
        alt_str = "N/A"
    try:
        spd_str = f"{int(spd)} kts" if spd and int(spd) > 0 else "N/A"
    except Exception:
        spd_str = "N/A"
    try:
        vspd_str = f"{int(vspd):+,} fpm" if vspd is not None else "N/A"
    except Exception:
        vspd_str = "N/A"
    try:
        heading_str = f"{int(heading)}°" if heading is not None else "N/A"
    except Exception:
        heading_str = "N/A"
    try:
        pos_str = f"{float(lat):.4f}, {float(lon):.4f}" if lat and lon else "N/A"
    except Exception:
        pos_str = "N/A"

    flight_id = getattr(flight, "id", None)
    fr24_link = get_fr24_link(flight)
    jp_link   = get_jetphotos_link(reg)
    ap_link   = get_aviationphoto_link(reg)
    photo     = (image_cache or {}).get(reg) or {}
    ts_str    = discord_timestamp(ts) if ts else "N/A"
    status    = get_sighting_status(reg, seen_aircraft or {})

    color = COLORS.get(reason, 0x7289DA)
    label = REASON_LABELS.get(reason, "✈️ WATCHED TYPE")

    links = []
    if fr24_link:
        links.append(f"[FR24 Live]({fr24_link})")
    if jp_link:
        links.append(f"[JetPhotos]({jp_link})")
    if ap_link:
        links.append(f"[AviationPhoto]({ap_link})")

    description = None
    if reason == "squawk":
        meaning = SQUAWK_MEANINGS.get(squawk, "Emergency")
        description = f"**Squawk {squawk} — {meaning}**"

    embed = {
        "title": f"{label} — {reg}",
        "color": color,
        "fields": [
            {"name": "Aircraft",          "value": f"{aircraft_full}\n`{ftype}`",         "inline": True},
            {"name": "Airline",           "value": f"{airline_full}\n`{airline}`",         "inline": True},
            {"name": "Callsign",          "value": callsign,                               "inline": True},
            {"name": "Route",             "value": f"{origin} → {dest}",                  "inline": True},
            {"name": "Squawk",            "value": squawk,                                 "inline": True},
            {"name": "Hex (ICAO 24-bit)", "value": icao24,                                 "inline": True},
            {"name": "Altitude",          "value": alt_str,                                "inline": True},
            {"name": "Ground Speed",      "value": spd_str,                                "inline": True},
            {"name": "Vertical Speed",    "value": vspd_str,                               "inline": True},
            {"name": "Heading",           "value": heading_str,                            "inline": True},
            {"name": "Position",          "value": pos_str,                                "inline": True},
            {"name": "First Seen",        "value": ts_str,                                 "inline": True},
            {"name": "Status",            "value": status,                                 "inline": True},
            {"name": "Flight ID",         "value": f"`{flight_id}`" if flight_id else "N/A", "inline": True},
            {"name": "Links",             "value": " · ".join(links) if links else "N/A", "inline": False},
        ],
        "footer": {"text": f"FR24 Monitor • {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"},
    }

    if description:
        embed["description"] = description
    if photo.get("url"):
        embed["image"] = {"url": photo["url"]}
        if photo.get("credit"):
            embed["fields"].append({"name": "Photo", "value": photo_credit(photo), "inline": False})

    return embed


def send_flight(flight, reason, webhook_url, image_cache=None, seen_aircraft=None):
    embed   = build_embed(flight, reason, image_cache=image_cache, seen_aircraft=seen_aircraft)
    content = "🚨 Rare aircraft detected!" if reason == "rare" else None
    flight_id = getattr(flight, "id", None)
    sent = send_discord(webhook_url, content=content, embed=embed,
                        buttons=[card_button(flight_id, time.time())] if flight_id else None)
    time.sleep(DISCORD_MESSAGE_DELAY)
    return sent


def failed_queries_field(failed, total_queries):
    return {"name": "⚠️ Failed Queries",
            "value": f"{failed}/{total_queries} FR24 queries failed, so some flights may be missing",
            "inline": False}


def send_summary(total, new_count, rare_count, squawk_count, filtered_count, failed=0, total_queries=0):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    fields = [
        {"name": "✈️ Flights",  "value": f"{total} ({new_count} new)", "inline": True},
        {"name": "🚨 Rare",     "value": str(rare_count),     "inline": True},
        {"name": "⚠️ Squawks",  "value": str(squawk_count),   "inline": True},
        {"name": "📁 Filtered", "value": str(filtered_count), "inline": True},
    ]
    if failed:
        fields.append(failed_queries_field(failed, total_queries))
    send_discord(DISCORD_WEBHOOK_URL, embed={
        "title": "📊 Scan Complete",
        "color": 0x2ECC71 if not failed else 0xE67E22,
        "fields": fields,
        "footer": {"text": f"FR24 Monitor • {now}"},
    })


def send_fetch_error():
    send_discord(DISCORD_WEBHOOK_URL, embed={
        "title": "❌ FR24 Fetch Failed",
        "description": "Every FlightRadar24 request failed. FR24 may be down, or it may be blocking GitHub's servers.",
        "color": 0xFF0000,
        "footer": {"text": f"FR24 Monitor • {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"},
    })


def send_zero_flights(failed=0, total_queries=0):
    embed = {
        "title": "👻 0 Flights Found",
        "description": "Nothing matched this scan.\nConsolation prize: [JetPhotos Latest](https://www.jetphotos.com/latest-photos)",
        "color": 0x95A5A6,
        "footer": {"text": f"FR24 Monitor • {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"},
    }
    if failed:
        embed["fields"] = [failed_queries_field(failed, total_queries)]
    send_discord(DISCORD_WEBHOOK_URL, embed=embed)

# ─────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────

def exit_if_mostly_failed(failed, total_queries):
    """Turn the GitHub run red, so a broken scan doesn't look like a success."""
    if failed * 2 > total_queries:
        log.error(f"{failed}/{total_queries} FR24 lookups failed")
        sys.exit(1)


def main():
    log.info("FR24 Monitor starting...")

    seen_aircraft = load_seen_aircraft()
    daily_log     = load_daily_log()

    fr24, all_flights, failed, total_queries = fetch_flights()
    if all_flights is None:
        send_fetch_error()
        sys.exit(1)

    matched  = []
    filtered = []

    for flight in all_flights:
        if not matches_watchlist(flight):
            continue
        if is_excluded(flight):
            continue
        if is_filtered(flight):
            filtered.append(flight)
        else:
            matched.append(flight)

    log.info(f"{len(matched)} main, {len(filtered)} filtered")

    if not matched and not filtered:
        send_zero_flights(failed, total_queries)
        exit_if_mostly_failed(failed, total_queries)
        return

    new_ids = {id(f) for f in matched + filtered if not already_alerted(f, seen_aircraft, daily_log)}
    all_to_send = [f for f in matched + filtered if id(f) in new_ids]
    log.info(f"{len(all_to_send)} new, {len(matched) + len(filtered) - len(all_to_send)} already posted")

    log.info("Prefetching images...")
    image_cache = prefetch_images(all_to_send, seen_aircraft)

    rare_count   = 0
    squawk_count = 0
    unsent       = set()  # Discord refused these: not recorded, so the next scan retries

    for flight in matched:
        reason = get_detection_reason(flight)
        if reason == "rare":
            rare_count += 1
        # Count squawks on their own, so a rare type squawking 7700 counts as both
        if (getattr(flight, "squawk", "") or "") in SQUAWK_WATCH:
            squawk_count += 1
        if id(flight) not in new_ids:
            continue
        sent = send_flight(flight, reason, DISCORD_WEBHOOK_URL, image_cache=image_cache, seen_aircraft=seen_aircraft)
        if DISCORD_WEBHOOK_URL and not sent:
            unsent.add(id(flight))

    for flight in filtered:
        if id(flight) not in new_ids:
            continue
        sent = send_flight(flight, "filtered", DISCORD_WEBHOOK_FILTERED, image_cache=image_cache, seen_aircraft=seen_aircraft)
        if DISCORD_WEBHOOK_FILTERED and not sent:
            unsent.add(id(flight))

    send_summary(
        total=len(matched),
        new_count=sum(id(f) in new_ids for f in matched),
        rare_count=rare_count,
        squawk_count=squawk_count,
        filtered_count=len(filtered),
        failed=failed,
        total_queries=total_queries,
    )

    matched  = [f for f in matched if id(f) not in unsent]
    filtered = [f for f in filtered if id(f) not in unsent]
    seen_aircraft = update_seen_aircraft(seen_aircraft, matched + filtered)
    for reg, photo in image_cache.items():
        if photo and "checked" in photo and reg.upper() in seen_aircraft:
            seen_aircraft[reg.upper()]["photo"] = photo
    save_seen_aircraft(seen_aircraft)
    daily_log = update_daily_log(daily_log, matched, filtered)
    save_daily_log(daily_log)

    log.info("Done.")
    exit_if_mostly_failed(failed, total_queries)


if __name__ == "__main__":
    main()
