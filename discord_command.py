"""Runs one Discord command on GitHub and fills in the bot's "thinking…" message.
Started by .github/workflows/commands.yml, which worker/worker.js wakes up."""
import io
import json
import os
import signal
import time
from urllib.parse import urlparse

import requests
from PIL import Image, ImageOps

import custom
import findflight
import replay
from discord_utils import ask_button, button_rows, send_discord
from working import cancel_button


def cancelled(address):
    """worker/worker.js writes this in the message when Cancel is pressed. GitHub can take a moment to stop us."""
    try:
        return requests.get(address, timeout=10).json().get("content") == "Cancelled."
    except Exception as e:
        print(f"Could not check for a cancel: {type(e).__name__}")
        return False


def reply(target, text, image=None, buttons=()):
    """target is '<application id>/<interaction token>'. Discord accepts it for 15 minutes."""
    address = f"https://discord.com/api/v10/webhooks/{target}/messages/@original"
    if cancelled(address):
        print("Cancelled, so no answer")
        raise SystemExit
    payload = {"content": text, "allowed_mentions": {"parse": []}, "components": button_rows(list(buttons))}
    files = {"payload_json": (None, json.dumps(payload), "application/json")}
    if image:  # or a video
        files["files[0]"] = (image, open(image, "rb"), "video/mp4" if image.endswith(".mp4") else "image/png")
    r = requests.patch(address, files=files, timeout=120)
    if not r.ok:  # don't raise: the error text would contain the address we reply to
        raise SystemExit(f"Discord refused the reply: {r.status_code}")


def without_strip(picture):
    """Cuts off the thin black name strip JetPhotos puts under its photos, because the card writes the name itself."""
    grey = picture.convert("L")
    strip, most = 0, picture.height * 0.05
    while strip <= most and sorted(grey.crop((0, grey.height - strip - 1, grey.width, grey.height - strip)).tobytes())[
            grey.width // 2] < 16:
        strip += 1
    return picture.crop((0, 0, picture.width, picture.height - strip)) if picture.height * 0.015 < strip <= most else picture


def uploaded_photo(address, photographer):
    """(picture, photographer or None) from a picture added to the command, or None without one."""
    if not address:
        return None
    place = urlparse(address)
    if place.scheme != "https" or place.hostname not in ("cdn.discordapp.com", "media.discordapp.net"):
        raise replay.UserError("I can only use a picture uploaded to Discord.")
    try:
        r = requests.get(address, timeout=30, allow_redirects=False)
        r.raise_for_status()
        picture = ImageOps.exif_transpose(Image.open(io.BytesIO(r.content))).convert("RGB")  # phones save photos sideways
    except Exception as e:  # only the type: the full text contains the address
        print(f"Uploaded photo failed: {type(e).__name__}")
        raise replay.UserError("I couldn't open that picture. Try a JPG or PNG.") from None
    photographer = (photographer or "").strip().lstrip("©").strip()
    return (without_strip(picture), photographer) if photographer else (picture, None)  # keep a name that's in the picture


def run(command, flight_id, when, say=print, view=None, photo=None, credit=None, boxes=None):
    """(text, image path or None, buttons) for one command."""
    if command == "findflight":  # here flight_id is a flight number, and when a date with maybe a time
        text, buttons = findflight.find(flight_id, when, say)
        return text, None, buttons
    own_photo = uploaded_photo(photo, credit)
    if command == "customcard":  # everything that can be made up comes in boxes
        flight, moment, top10, battery = custom.prepare(flight_id.lower(), when, boxes or {})
        replay.make_card(flight, moment, "card.png", top10, view == "card", own_photo, (boxes or {}).get("look"), battery)
        based = f", based on `{flight_id.lower()}`" if flight_id else ""
        return f"Custom card{based}, {replay.clock(moment, True)} UTC", "card.png", []
    flight = replay.fetch_flight(flight_id, login=command in ("cardmake", "flightvideo"))
    if command == "flightvideo":
        import flight_video  # only here, because it needs more than the other commands
        part = [replay.pick_moment(flight, (boxes or {}).get(name)) if (boxes or {}).get(name) else None for name in ("from", "to")]
        say("Making the video… that takes about 5 minutes, longer for long flights.")
        start, end, seconds = flight_video.make_video(flight, "video.mp4", *part)
        return (f"`{flight_id.lower()}` from {replay.clock(start, True)} to {replay.clock(end)} UTC in {seconds:.0f} seconds",
                "video.mp4", [])
    if command == "idcheck":
        takeoff, landing = replay.flight_span(flight)
        button = ask_button(flight_id.lower(), (takeoff + landing) / 2 if landing else 0, takeoff, landing or 0)
        return f"{replay.info_text(flight)}\nID: `{flight_id.lower()}` (flight number {int(flight_id, 16):,} on FR24)", None, [button]
    moment, _ = replay.make_card(flight, when, "card.png", only_card=view == "card", own_photo=own_photo)
    return f"`{flight_id.lower()}` at {replay.clock(moment, True)} UTC", "card.png", []


def emergency_card(flight_id, note, when, top10):
    """squawk.py asks for these. Posts the card in the emergency channel. top10 is like '3/4801', or empty."""
    top10 = tuple(int(n) for n in top10.split("/")) if top10 else None
    when = when or "~" + replay.clock(time.time(), True)  # ~ so it still works if it has just landed
    for last_try in (False, True):
        try:
            moment, _ = replay.make_card(replay.fetch_flight(flight_id), when, "card.png", top10)
            break
        except Exception as e:
            print(f"Card failed: {type(e).__name__}")
            if last_try:
                raise SystemExit(1)
            time.sleep(20)
    text = f"{note}\n`{flight_id}` at {replay.clock(moment, True)} UTC"
    if not send_discord(os.environ.get("DISCORD_WEBHOOK_SQUAWK"), content=text, image="card.png"):
        raise SystemExit("Could not post the card")


def main():
    signal.signal(signal.SIGINT, signal.SIG_DFL)  # stop at once when cancelled
    # read from the event file, so the reply address never shows up in the public logs
    with open(os.environ["GITHUB_EVENT_PATH"]) as f:
        inputs = json.load(f)["inputs"]
    if inputs["command"] == "emergencycard":
        return emergency_card(inputs["flight_id"], inputs["note"], inputs.get("time"), inputs.get("top10"))
    target = inputs["reply_to"]
    print(f"::add-mask::{target.split('/')[-1]}")
    try:
        text, image, buttons = run(inputs["command"], inputs.get("flight_id") or "", inputs.get("time"),
                                   lambda message: reply(target, message, buttons=[cancel_button()]), inputs.get("view"),
                                   inputs.get("photo"), inputs.get("credit"), json.loads(inputs.get("boxes") or "{}"))
    except replay.UserError as e:
        text, image, buttons = str(e), None, []
    except Exception as e:
        print(f"Failed: {type(e).__name__}")
        reply(target, "Something went wrong making that. Try again in a minute.")
        raise SystemExit(1)
    reply(target, text, image, buttons)


if __name__ == "__main__":
    main()
