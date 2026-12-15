"""Tiny stand-in for the Codex images backend, for tests. Stdlib only.

    srv = MockServer(); srv.start(); ... srv.url ...; srv.stop()

Modes (set `srv.mode`): ok, 401, 429, policy, 500, 502, 503, flaky503 (first request 503, then ok), reset (connection
dropped after the request was read), alt_policy (every 2nd request refused), redirect (302 to `srv.redirect_to`).  `srv.png_size` = (w, h) of the returned PNG.
An empty `{}` POST (the doctor/usage probe) gets a 400 with the quota headers, like the real backend.
"""
import base64
import json
import socket
import struct
import threading
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer


def make_png(w, h, rgb=(200, 80, 40)):
    row = b"\x00" + bytes(rgb) * w
    raw = zlib.compress(row * h)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


class MockServer:
    def __init__(self):
        self.mode = "ok"
        self.png_size = (16, 9)
        self.used_percent = 11
        self.requests = []  # (path, body dict)
        self.redirect_to = "http://127.0.0.1:9/elsewhere"
        self.auth_headers = []  # Authorization header of every request
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _quota(self):
                return {"x-codex-plan-type": "prolite", "x-codex-active-limit": "premium",
                        "x-codex-primary-used-percent": str(outer.used_percent),
                        "x-codex-primary-window-minutes": "10080",
                        "x-codex-primary-reset-after-seconds": "273600",
                        "x-codex-primary-reset-at": "4102444800",
                        "x-codex-secondary-used-percent": "0", "x-codex-secondary-window-minutes": "0",
                        "x-codex-credits-has-credits": "False", "x-codex-credits-balance": "0",
                        "x-codex-credits-unlimited": "False"}

            def _send(self, code, obj, extra=None):
                body = json.dumps(obj).encode()
                self.send_response(code)
                for k, v in {**self._quota(), **(extra or {})}.items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    body = {}
                if not body.get("prompt"):
                    return self._send(400, {"error": {"message": "missing prompt"}})
                outer.requests.append((self.path, body))
                outer.auth_headers.append(self.headers.get("Authorization"))
                m = outer.mode
                if m == "redirect":
                    self.send_response(302)
                    self.send_header("Location", outer.redirect_to)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if m == "reset":
                    self.close_connection = True
                    self.request.shutdown(socket.SHUT_RDWR)
                    return
                if m in ("502", "503") or (m == "flaky503" and len(outer.requests) == 1):
                    return self._send(int(m[-3:]), {"error": {"message": "unavailable"}})
                if m == "401":
                    return self._send(401, {"error": {"message": "unauthorized"}})
                if m == "429":
                    return self._send(429, {"error": {"message": "You have hit your usage limit"}})
                if m == "policy":
                    return self._send(400, {"error": {"message": "Your request was rejected by the safety system "
                                                                 "(content_policy_violation)."}})
                if m == "alt_policy" and len(outer.requests) % 2 == 0:  # every 2nd request is refused
                    return self._send(400, {"error": {"message": "rejected by the safety system"}})
                if m == "500":
                    return self._send(500, {"error": {"message": "boom"}})
                w, h = outer.png_size
                png = base64.b64encode(make_png(w, h)).decode()
                self._send(200, {"data": [{"b64_json": png}], "quality": "high"},
                           {"x-codex-imagegen-request-id": "req-test-1"})

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def start(self):
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
