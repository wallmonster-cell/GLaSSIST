import json
import hmac
import logging
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from urllib.parse import urlparse

from openrgb import OpenRGBClient
from openrgb.utils import RGBColor

BASE = Path(__file__).resolve().parent
TOKEN = (BASE / "openrgb_status.token").read_text().strip()
LOG = BASE / "openrgb_status.log"

HOST = "0.0.0.0"
PORT = 8766
SDK_HOST = "127.0.0.1"
SDK_PORT = 6742
DEVICE_NAME = "Thermaltake Riing"

STATES = {
    "listening": (0, 80, 255),
    "thinking": (255, 100, 0),
    "speaking": (160, 0, 255),
    "paused": (255, 0, 0),
}

logging.basicConfig(
    handlers=[RotatingFileHandler(
        LOG, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )],
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

lock = threading.Lock()
current_state = "unknown"


def apply_state(state):
    global current_state

    with lock:
        client = OpenRGBClient(SDK_HOST, SDK_PORT, "GLaSSIST Status Service")
        try:
            device = next(d for d in client.devices if d.name == DEVICE_NAME)

            if state in ("idle", "paused"):
                mode = next(m for m in device.modes if m.name.lower() == "direct")
                device.set_mode(mode)

                base_color = (0, 255, 0) if state == "idle" else STATES["paused"]
                brightness = 5 if state == "idle" else 5
                color = tuple(channel * brightness // 100 for channel in base_color)

                led_count = sum(len(zone.leds) for zone in device.zones)
                device.set_colors([RGBColor(*color) for _ in range(led_count)])
            else:
                mode = next(m for m in device.modes if m.name.lower() == "ripple")
                device.set_mode(mode)
                device.set_color(RGBColor(*STATES[state]))

            current_state = state
            logging.info("Applied state: %s", state)
        finally:
            client.disconnect()


class Handler(BaseHTTPRequestHandler):

    def allowed_origin(self):
        origin = self.headers.get("Origin")

        if not origin:
            return None

        if origin == "null":
            return origin

        parsed = urlparse(origin)
        if parsed.scheme in ("http", "https") and parsed.hostname in (
            "localhost", "127.0.0.1", "::1"
        ):
            return origin

        return False

    def send_json(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))

        origin = self.allowed_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        origin = self.allowed_origin()

        if origin is False:
            self.send_json(403, {"error": "Origin not allowed"})
            return

        self.send_response(204)

        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, X-Auth-Token"
        )
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.allowed_origin() is False:
            self.send_json(403, {"error": "Origin not allowed"})
            return

        if self.path == "/health":
            self.send_json(200, {
                "ok": True,
                "service": "GLaSSIST OpenRGB",
                "state": current_state
            })
        else:
            self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        if self.allowed_origin() is False:
            self.send_json(403, {"error": "Origin not allowed"})
            return

        if self.path != "/state":
            self.send_json(404, {"error": "Not found"})
            return

        supplied = self.headers.get("X-Auth-Token", "")
        if not hmac.compare_digest(supplied, TOKEN):
            self.send_json(401, {"error": "Unauthorized"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 4096:
                raise ValueError("Invalid request size")

            payload = json.loads(self.rfile.read(length))
            logging.info("Received state request: %s", payload)
            state = payload.get("state")

            message = str(payload.get("message", ""))

            # Translate GLaSSIST's existing pause notification.
            if state == "error" and "wake word paused" in message.lower():
                state = "paused"

            if state not in (*STATES.keys(), "idle"):
                self.send_json(400, {
                    "error": "State must be listening, thinking, speaking, paused, or idle"
                })
                return

            apply_state(state)
            self.send_json(200, {"ok": True, "state": state})

        except Exception as exc:
            logging.exception("State command failed")
            self.send_json(500, {"ok": False, "error": str(exc)})

    def log_message(self, fmt, *args):
        logging.info("HTTP " + fmt, *args)


if __name__ == "__main__":
    logging.info("Starting GLaSSIST OpenRGB service on port %s", PORT)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    server.serve_forever()