"""Runs one Discord command on GitHub and fills in the bot's "thinking…" message.
Started by .github/workflows/commands.yml, which worker/worker.js wakes up."""
import json
import os
import signal
import time

import requests

import findflight
import replay
from discord_utils import button_rows, card_button, send_discord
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
    if image:
        files["files[0]"] = ("card.png", open(image, "rb"), "image/png")
    r = requests.patch(address, files=files, timeout=30)
    if not r.ok:  # don't raise: the error text would contain the address we reply to
        raise SystemExit(f"Discord refused the reply: {r.status_code}")


def run(command, flight_id, when, say=print):
    """(text, image path or None, buttons) for one command."""
    if command == "findflight":  # here flight_id is a flight number, and when a date with maybe a time
        text, buttons = findflight.find(flight_id, when, say)
        return text, None, buttons
    flight = replay.fetch_flight(flight_id, login=command == "cardmake")
    if command == "idcheck":
        takeoff, landing = replay.flight_span(flight)
        button = (card_button(flight_id.lower(), (takeoff + landing) / 2, "Make card (mid-flight)") if landing else
                  card_button(flight_id.lower(), flight["track"][-1]["timestamp"]))
        return f"{replay.info_text(flight)}\nID: `{flight_id.lower()}`", None, [button]
    moment, _ = replay.make_card(flight, when, "card.png")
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
        text, image, buttons = run(inputs["command"], inputs["flight_id"], inputs.get("time"),
                                   lambda message: reply(target, message, buttons=[cancel_button()]))
    except replay.UserError as e:
        text, image, buttons = str(e), None, []
    except Exception as e:
        print(f"Failed: {type(e).__name__}")
        reply(target, "Something went wrong making that. Try again in a minute.")
        raise SystemExit(1)
    reply(target, text, image, buttons)


if __name__ == "__main__":
    main()
