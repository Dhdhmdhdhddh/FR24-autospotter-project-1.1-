"""Temporary: draws cards with the real map and prints them, because the key only works here."""
import base64
import io
import sys

from PIL import Image

import replay

flight = replay.fetch_flight(sys.argv[1], login=False)
replay.make_card(flight, sys.argv[2], "x.png", top10=None)
out = io.BytesIO()
Image.open("x.png").convert("RGB").save(out, "JPEG", quality=85)
text = base64.b64encode(out.getvalue()).decode()
for i in range(0, len(text), 4000):
    print(f"@{sys.argv[1]}@{text[i:i + 4000]}")
