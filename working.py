"""Shows "Working on it…" with a Cancel button while commands.yml still installs things.
Only uses what Python comes with, because nothing is installed yet."""
import json
import os
import urllib.request


def cancel_button():
    """worker/worker.js stops this GitHub run when someone presses it."""
    return {"type": 2, "style": 4, "label": "Cancel", "custom_id": f"cancel:{os.environ['GITHUB_RUN_ID']}"}


def main():
    # read from the event file, so the reply address never shows up in the public logs
    with open(os.environ["GITHUB_EVENT_PATH"]) as f:
        target = json.load(f)["inputs"]["reply_to"]
    print(f"::add-mask::{target.split('/')[-1]}")
    message = {"content": "Working on it…", "components": [{"type": 1, "components": [cancel_button()]}]}
    request = urllib.request.Request(
        f"https://discord.com/api/v10/webhooks/{target}/messages/@original", json.dumps(message).encode(),
        {"Content-Type": "application/json", "User-Agent": "DiscordBot (fr24-autospotter, 1)"}, method="PATCH")
    try:
        urllib.request.urlopen(request, timeout=10).close()
    except Exception as e:  # the command itself still works without the button
        print(f"No cancel button: {type(e).__name__} {getattr(e, 'code', '')}")


if __name__ == "__main__":
    main()
