"""A fake Roku TV that speaks ECP, for testing without a real TV.

Models the behaviors seen on a real TCL Roku TV:
- launching (with a deep link) into the app that's already open -> 503
- Play toggles play/pause; InstantReplay skips back ~10 s only while playing
- Right skips ahead ~10 s while playing
- volume can't be read; Lit_ keys type into a buffer
- network-control modes: enabled / limited (403) / disabled (401)

Run standalone for manual UI testing:  python tests/mock_roku.py --port 18060
"""

from __future__ import annotations

import argparse
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e2b1d4f30000000049454e44ae426082"
)

APPS = [
    ("12", "Netflix", "appl"), ("593099", "Peacock TV", "appl"), ("291097", "Disney Plus", "appl"),
    ("2285", "Hulu", "appl"), ("837", "YouTube", "appl"), ("tvinput.hdmi1", "HDMI 1", "tvin"),
    ("tvinput.dtv", "Live TV", "tvin"),
]


class MockTV:
    def __init__(self, skip_back_s: float = 10.0, skip_fwd_s: float = 10.0, duration_s: float = 5400):
        self.lock = threading.RLock()
        self.mode = "enabled"
        self.power = "PowerOn"
        self.active: str | None = None      # app id, None = home
        self.player_state = "close"
        self.pos_ms = 0.0
        self.pos_at = time.monotonic()
        self.duration_ms = int(duration_s * 1000)
        self.volume = 17
        self.muted = False
        self.input = None
        self.typed = ""
        self.keys: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.launches: list[tuple[str, dict]] = []
        self.skip_back_ms = skip_back_s * 1000
        self.skip_fwd_ms = skip_fwd_s * 1000
        self.ignore_skips = False
        self.channel = "5.1"
        self.exit_app_supported = True
        # Real Rokus may or may not refuse browser requests (which carry an Origin header).
        # Tests of the Python client keep this False to prove the client never sends one.
        self.accept_origin = False

    # playback clock
    def position(self) -> int:
        with self.lock:
            if self.player_state == "play":
                now = time.monotonic()
                self.pos_ms += (now - self.pos_at) * 1000
                self.pos_at = now
            return int(min(self.pos_ms, self.duration_ms))

    def _set_pos(self, ms: float):
        self.position()
        self.pos_ms = max(0, min(ms, self.duration_ms))
        self.pos_at = time.monotonic()

    def start_playing(self, app: str, at_ms: float = 0):
        self.active = app
        self.player_state = "play"
        self.pos_ms = at_ms
        self.pos_at = time.monotonic()

    def key(self, k: str):
        with self.lock:
            self.keys.append(k)
            if k == "Play":
                if self.player_state == "play":
                    self.position()
                    self.player_state = "pause"
                elif self.player_state == "pause":
                    self.player_state = "play"
                    self.pos_at = time.monotonic()
            elif k == "InstantReplay":
                if self.player_state == "play" and not self.ignore_skips:
                    self._set_pos(self.position() - self.skip_back_ms)
            elif k == "Right":
                if self.player_state == "play" and not self.ignore_skips:
                    self._set_pos(self.position() + self.skip_fwd_ms)
            elif k == "Home":
                self.active = None
                self.player_state = "close"
            elif k == "Back":
                if self.player_state != "close":
                    self.player_state = "close"
                else:
                    self.active = None
            elif k == "VolumeUp":
                self.volume = min(100, self.volume + 1)
                self.muted = False
            elif k == "VolumeDown":
                self.volume = max(0, self.volume - 1)
            elif k == "VolumeMute":
                self.muted = not self.muted
            elif k in ("PowerOff",):
                self.power = "Ready"
                self.player_state = "close"
            elif k in ("PowerOn",):
                self.power = "PowerOn"
            elif k == "Power":
                self.power = "Ready" if self.power == "PowerOn" else "PowerOn"
            elif k.startswith("Input"):
                self.input = k
            elif k.startswith("Lit_"):
                self.typed += unquote(k[4:])
            elif k == "Backspace":
                self.typed = self.typed[:-1]

    # XML
    def device_info(self) -> str:
        return f"""<?xml version="1.0" encoding="UTF-8" ?>
<device-info>
\t<udn>29a40000-0000-0000-0000-000000000000</udn>
\t<serial-number>MOCKSERIAL0001</serial-number>
\t<device-id>MOCKDEVICEID</device-id>
\t<vendor-name>TCL</vendor-name>
\t<model-name>Mock Roku TV</model-name>
\t<friendly-device-name>Mock Roku TV</friendly-device-name>
\t<friendly-model-name>TCL•Roku TV</friendly-model-name>
\t<wifi-mac>00:11:22:33:44:55</wifi-mac>
\t<network-name>MockWiFi</network-name>
\t<is-tv>true</is-tv>
\t<software-version>16.0.4</software-version>
\t<power-mode>{self.power}</power-mode>
\t<developer-enabled>false</developer-enabled>
\t<ecp-setting-mode>{self.mode}</ecp-setting-mode>
\t<search-enabled>true</search-enabled>
</device-info>
"""

    def apps_xml(self) -> str:
        rows = "".join(f'\t<app id="{i}" type="{t}" version="1.0.0">{n}</app>\n' for i, n, t in APPS)
        return f'<?xml version="1.0" encoding="UTF-8" ?>\n<apps>\n{rows}</apps>\n'

    def active_xml(self) -> str:
        if self.active is None:
            app = '<app id="562859" type="home" version="1.0" ui-location="home">Roku Dynamic Menu</app>'
        else:
            name = next((n for i, n, _ in APPS if i == self.active), "App")
            app = f'<app id="{self.active}" type="appl" version="1.0">{name}</app>'
        return f'<?xml version="1.0" encoding="UTF-8" ?>\n<active-app>\n\t{app}\n</active-app>\n'

    def player_xml(self) -> str:
        if self.player_state == "close":
            return ('<?xml version="1.0" encoding="UTF-8" ?>\n<player state="close" error="false">\n'
                    '\t<plugin id="native-ui" name="Native UI" />\n</player>\n')
        name = next((n for i, n, _ in APPS if i == self.active), "App")
        return f"""<?xml version="1.0" encoding="UTF-8" ?>
<player state="{self.player_state}" error="false">
\t<plugin id="{self.active}" name="{name}" bandwidth="40000000 bps" />
\t<format audio="eac3" video="mpeg4_10b" captions="none" drm="none" />
\t<position>{self.position()} ms</position>
\t<duration>{self.duration_ms} ms</duration>
\t<is_live blocked="false">false</is_live>
</player>
"""


def make_handler(tv: MockTV):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def reply(self, code: int, body: bytes | str = b"", ctype: str = "text/xml; charset=\"utf-8\""):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def gate(self, path: str) -> bool:
            if tv.mode == "disabled":
                self.reply(401)
                return False
            if tv.mode == "limited" and path not in ("/query/device-info", "/query/active-app"):
                self.reply(403, "ECP command not allowed in Limited mode.", "text/plain")
                return False
            return True

        def do_GET(self):
            u = urlparse(self.path)
            path = u.path
            tv.requests.append(("GET", self.path))
            if self.headers.get("Origin") and not tv.accept_origin:
                self.reply(403, "Origin not allowed", "text/plain")
                return
            if path == "/debug/keys":   # test helper, not part of ECP
                import json as _j
                return self.reply(200, _j.dumps({"keys": tv.keys, "launches": tv.launches, "typed": tv.typed,
                                                 "volume": tv.volume, "input": tv.input, "channel": tv.channel}),
                                  "application/json")
            if not self.gate(path):
                return
            with tv.lock:
                if path == "/":
                    return self.reply(200, '<?xml version="1.0" encoding="UTF-8" ?>\n<root xmlns="urn:schemas-upnp-org:device-1-0"><device><friendlyName>Mock Roku TV</friendlyName></device></root>\n')
                if path == "/query/device-info":
                    return self.reply(200, tv.device_info())
                if path == "/query/apps":
                    return self.reply(200, tv.apps_xml())
                if path == "/query/active-app":
                    return self.reply(200, tv.active_xml())
                if path == "/query/media-player":
                    return self.reply(200, tv.player_xml())
                if path.startswith("/query/icon/"):
                    return self.reply(200, PNG_1PX, "image/png")
                if path == "/query/tv-channels":
                    return self.reply(200, '<?xml version="1.0" encoding="UTF-8" ?>\n<tv-channels>\n'
                                      '\t<channel><number>5.1</number><name>WMOCK</name><type>air-digital</type></channel>\n'
                                      '\t<channel><number>13.1</number><name>WTEST</name><type>air-digital</type></channel>\n'
                                      '</tv-channels>\n')
                if path == "/query/tv-active-channel":
                    return self.reply(200, f'<?xml version="1.0" encoding="UTF-8" ?>\n<tv-channel>\n'
                                      f'\t<channel><number>{tv.channel}</number><name>WMOCK</name></channel>\n</tv-channel>\n')
                if path == "/query/app-ui":
                    return self.reply(200, "<app-ui><status>FAILED</status><error>Not developer enabled</error></app-ui>")
            self.reply(404)

        def do_POST(self):
            u = urlparse(self.path)
            path = u.path
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            tv.requests.append(("POST", self.path))
            if self.headers.get("Origin") and not tv.accept_origin:
                self.reply(403, "Origin not allowed", "text/plain")
                return
            if not self.gate(path):
                return
            with tv.lock:
                if path.startswith("/keypress/"):
                    tv.key(unquote(path[len("/keypress/"):]) if not path[10:].startswith("Lit_") else path[10:])
                    return self.reply(200)
                if path.startswith("/keydown/") or path.startswith("/keyup/"):
                    tv.keys.append(path)
                    return self.reply(200)
                if path.startswith("/launch/"):
                    app = unquote(path[len("/launch/"):])
                    if app == "tvinput.dtv" and "ch" in q:
                        tv.channel = q["ch"]
                        tv.active = "tvinput.dtv"
                        return self.reply(200)
                    if app not in {i for i, _, _ in APPS}:
                        return self.reply(404)
                    if tv.active == app and q:
                        return self.reply(503)
                    tv.launches.append((app, q))
                    if q.get("contentId"):
                        tv.start_playing(app)
                    else:
                        tv.active = app
                        tv.player_state = "close"
                    return self.reply(200)
                if path.startswith("/exit-app/"):
                    if not tv.exit_app_supported:
                        return self.reply(404)
                    tv.active = None
                    tv.player_state = "close"
                    return self.reply(200)
                if path.startswith("/input") or path == "/search/browse":
                    return self.reply(200)
            self.reply(404)

    return H


class MockServer:
    def __init__(self, tv: MockTV | None = None, port: int = 0, bind: str = "127.0.0.1"):
        self.tv = tv or MockTV()
        self.httpd = ThreadingHTTPServer((bind, port), make_handler(self.tv))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def host(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18060)
    ap.add_argument("--bind", default="127.0.0.1", help="address to listen on (127.0.0.1 unless testing LAN access)")
    ap.add_argument("--accept-origin", action="store_true", help="accept browser requests (Origin header)")
    args = ap.parse_args()
    s = MockServer(port=args.port, bind=args.bind)
    s.tv.accept_origin = args.accept_origin
    s.tv.start_playing("12", 2_774_585)
    print(f"Mock Roku on http://{args.bind}:{s.port}", flush=True)
    s.httpd.serve_forever()
