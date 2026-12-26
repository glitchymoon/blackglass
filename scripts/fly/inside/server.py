"""Runs inside a check Sprite: a page with a form, and its own state.

The checks send this file to the Sprite, so it uses only the standard library.
"""

import hashlib
import html
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

# A new value means the process was started again, so nothing in memory survived.
START_ID = uuid.uuid4().hex
LARGEST_GAP = {"wall": 0.0, "monotonic": 0.0}
PAGE = """<!doctype html><title>blackglass-check</title><h1>blackglass-check</h1>
<form method="post"><input name="note"><button>Send</button></form>"""


def tick() -> None:
    wall, monotonic = time.time(), time.monotonic()
    while True:
        time.sleep(1)
        now_wall, now_monotonic = time.time(), time.monotonic()
        LARGEST_GAP["wall"] = max(LARGEST_GAP["wall"], now_wall - wall)
        LARGEST_GAP["monotonic"] = max(LARGEST_GAP["monotonic"], now_monotonic - monotonic)
        wall, monotonic = now_wall, now_monotonic


class Page(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/state":
            self.reply(PAGE, "text/html")
            return
        token = os.environ.get("VAULT_BROKER_TOKEN")
        state = {
            "start_id": START_ID,
            "now": time.time(),
            "largest_wall_gap": LARGEST_GAP["wall"],
            "largest_monotonic_gap": LARGEST_GAP["monotonic"],
            "token_sha256": hashlib.sha256(token.encode()).hexdigest() if token else None,
        }
        self.reply(json.dumps(state), "application/json")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        note = parse_qs(self.rfile.read(length).decode()).get("note", [""])[0]
        given = self.headers.get("Authorization", "").removeprefix("Bearer ")
        bearer = hashlib.sha256(given.encode()).hexdigest() if given else "none"
        self.reply(f"received note={html.escape(note)} bearer={bearer}", "text/plain")

    def reply(self, body: str, content_type: str) -> None:
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


if __name__ == "__main__":
    threading.Thread(target=tick, daemon=True).start()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    ThreadingHTTPServer(("", port), Page).serve_forever()
