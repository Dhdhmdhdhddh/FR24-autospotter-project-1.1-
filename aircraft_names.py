"""
Shared ICAO type code -> display name table.
Used by monitor.py and daily_summary.py. No third-party imports, so any script can use it.
"""

AIRCRAFT_NAMES = {
    "B741": "Boeing 747-100", "B742": "Boeing 747-200", "B743": "Boeing 747-300",
    "B744": "Boeing 747-400", "B74S": "Boeing 747SP", "B748": "Boeing 747-8",
    "B732": "Boeing 737-200", "B733": "Boeing 737-300", "B734": "Boeing 737-400",
    "B735": "Boeing 737-500", "B736": "Boeing 737-600", "B717": "Boeing 717",
    "B722": "Boeing 727-200", "B703": "Boeing 707-300", "B720": "Boeing 720",
    "B779": "Boeing 777-9", "B52": "Boeing B-52 Stratofortress", "B1": "Rockwell B-1 Lancer",
    "B2": "Northrop Grumman B-2 Spirit",
    "BSCA": "Boeing 747 Shuttle Carrier Aircraft",
    "DC1": "Douglas DC-1", "DC2": "Douglas DC-2", "DC3": "Douglas DC-3",
    "DC4": "Douglas DC-4", "DC5": "Douglas DC-5", "DC6": "Douglas DC-6",
    "DC7": "Douglas DC-7", "DC10": "McDonnell Douglas DC-10",
    "DC9": "McDonnell Douglas DC-9", "DC87": "Douglas DC-8-70", "DC91": "Douglas DC-9-10",
    "MD11": "McDonnell Douglas MD-11", "MD81": "McDonnell Douglas MD-81",
    "MD82": "McDonnell Douglas MD-82", "MD83": "McDonnell Douglas MD-83",
    "MD87": "McDonnell Douglas MD-87", "MD88": "McDonnell Douglas MD-88",
    "MD90": "McDonnell Douglas MD-90", "MD10": "McDonnell Douglas MD-10",
    "A124": "Antonov An-124 Ruslan", "A148": "Antonov An-148",
    "A310": "Airbus A310", "A3ST": "Airbus A300-600ST Beluga",
    "AN12": "Antonov An-12", "AN22": "Antonov An-22 Antei",
    "AN26": "Antonov An-26", "AN30": "Antonov An-30",
    "AN32": "Antonov An-32", "AN72": "Antonov An-72", "AN74": "Antonov An-74",
    "IL62": "Ilyushin Il-62", "IL76": "Ilyushin Il-76", "IL18": "Ilyushin Il-18",
    "T154": "Tupolev Tu-154", "T134": "Tupolev Tu-134", "T204": "Tupolev Tu-204",
    "YK42": "Yakovlev Yak-42", "YK40": "Yakovlev Yak-40", "YK50": "Yakovlev Yak-50",
    "L101": "Lockheed L-1011 TriStar", "L188": "Lockheed L-188 Electra",
    "L410": "Let L-410 Turbolet",
    "F22": "Lockheed Martin F-22 Raptor", "F35": "Lockheed Martin F-35 Lightning II",
    "F16": "General Dynamics F-16 Fighting Falcon", "F15": "McDonnell Douglas F-15 Eagle",
    "F18": "McDonnell Douglas F/A-18 Hornet", "F14": "Grumman F-14 Tomcat",
    "F104": "Lockheed F-104 Starfighter", "F4": "McDonnell Douglas F-4 Phantom II",
    "F5": "Northrop F-5",
    "P3": "Lockheed P-3 Orion", "U2": "Lockheed U-2",
    "V22": "Bell Boeing V-22 Osprey", "VC25": "Boeing VC-25 (Air Force One)",
    "E6": "Boeing E-6 Mercury", "E3": "Boeing E-3 Sentry (AWACS)",
    "E4": "Boeing E-4B Nightwatch", "E8": "Boeing E-8 JSTARS",
    "WB57": "Martin WB-57", "VC10": "Vickers VC10",
    "CONC": "Aerospatiale/BAC Concorde",
    "F100": "Fokker 100", "F70": "Fokker 70",
    "F27": "Fokker 27 Friendship", "F28": "Fokker 28 Fellowship",
    "D328": "Dornier 328", "TRID": "Hawker Siddeley Trident",
    "NIM": "Hawker Siddeley Nimrod", "SGUP": "Airbus Super Guppy",
    "VT23": "Vought F4U Corsair", "KFIR": "IAI Kfir",
    "T45": "Boeing T-45 Goshawk", "RFAL": "Dassault Rafale",
    "SLCH": "Scaled Composites Stratolaunch",
    "BALL": "Balloon", "SHIP": "Airship",
    "ZZZZ": "Unknown / unlisted type",
}


def get_aircraft_name(icao):
    icao = (icao or "").upper()
    return AIRCRAFT_NAMES.get(icao, icao if icao else "N/A")
