"""Local web bridge between the web remote and the TV.

Browsers can't talk to a Roku directly from an HTTPS page (mixed content, and
ECP sends no CORS headers), so the page calls this small server on the PC,
which forwards to the TV.

Security: listens on 127.0.0.1 only by default, and only answers browsers whose
Origin is allow-listed (the GitHub Pages site and the bridge itself). Every API
call must carry the X-Roku-Remote header, which forces a CORS preflight, so other
websites can't fire commands at it.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .ecp import ALL_KEYS, EcpError, EcpUnreachable
from .remote import MEDIA_TYPES, Remote

DEFAULT_PORT = 8061
PAGES_ORIGIN = "https://thesmartzebra.github.io"


def find_site_dir() -> Path | None:
    env = os.environ.get("ROKU_REMOTE_SITE")
    if env:
        return Path(env)
    here = Path(__file__).resolve()
    for parent in here.parents:
        cand = parent / "docs" / "index.html"
        if cand.exists():
            return cand.parent
    return None


class Bridge:
    def __init__(self, remote: Remote, origins: set[str], hosts: set[str]):
        self.remote = remote
        self.origins = origins
        self.hosts = hosts   # accepted Host headers (blocks DNS-rebinding attacks)
        self.keylock = threading.Lock()

    def route(self, method: str, path: str, body: dict) -> tuple[int, object]:
        r = self.remote
        parts = [unquote(p) for p in path.strip("/").split("/")]
        if parts[:1] != ["api"]:
            return 404, {"error": "Not found"}
        p = parts[1:]
        name = p[0] if p else ""
        if method == "GET":
            if name == "ping":
                return 200, {"ok": True, "host": r.host, "keys": ALL_KEYS, "media_types": MEDIA_TYPES}
            if name == "status":
                return 200, r.status()
            if name == "apps":
                return 200, r.apps()
            if name == "device-info":
                return 200, r.device_info()
            if name == "channels":
                return 200, r.channels()
            if name == "discover":
                return 200, r.discover()
            if name == "icon" and len(p) == 2:
                data, ctype = r.call(lambda c: c.icon(p[1]))
                return 200, (data, ctype)
        if method == "POST":
            if name == "device":
                return 200, r.set_device(str(body.get("host", "")))
            if name == "key":
                # One key at a time keeps rapid D-pad taps in order.
                with self.keylock:
                    return 200, {"pressed": r.press(body.get("keys") or body.get("key", ""),
                                                    int(body.get("repeat", 1)), body.get("gap")),
                                 "volume": r.volume}
            if name in ("keydown", "keyup"):
                from .ecp import normalize_key
                k = normalize_key(str(body.get("key", "")))
                r.call(lambda c: getattr(c, name)(k))
                return 200, {name: k}
            if name == "type":
                return 200, {"typed": r.type_text(str(body.get("text", "")), bool(body.get("enter")))}
            if name == "launch":
                return 200, r.launch(str(body.get("app", "")), body.get("contentId") or None,
                                     body.get("mediaType") or None, verify=bool(body.get("verify", True)))
            if name == "exit":
                return 200, r.exit_app(body.get("app") or None)
            if name == "playback":
                return 200, r.playback(str(body.get("action", "toggle")))
            if name == "seek":
                return 200, r.seek(body.get("seconds"), body.get("to"))
            if name == "volume":
                if "calibrate" in body:
                    c = body["calibrate"]
                    return 200, r.calibrate_volume(None if c is None or int(c) < 0 else int(c))
                if body.get("mute"):
                    return 200, r.mute()
                if "set" in body:
                    return 200, r.set_volume(int(body["set"]), bool(body.get("forceReset")))
                if "change" in body:
                    return 200, r.volume_change(int(body["change"]))
                return 200, {"volume": r.volume}
            if name == "power":
                return 200, r.power(str(body.get("state", "toggle")))
            if name == "input":
                return 200, r.set_input(str(body.get("source", "")))
            if name == "tune":
                return 200, r.tune(str(body.get("channel", "")))
            if name == "search":
                kw = {k: v for k, v in body.items() if k != "keyword"}
                return 200, r.search(str(body.get("keyword", "")), **kw)
            if name == "wake":
                return 200, r.wake()
        return 404, {"error": f"No such endpoint: {method} {path}"}


def make_handler(bridge: Bridge, site: Path | None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "roku-bridge/0.1"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quieter console
            if os.environ.get("ROKU_BRIDGE_VERBOSE"):
                super().log_message(fmt, *args)

        # -- origin policy ----------------------------------------------
        def _origin_ok(self) -> tuple[bool, str | None]:
            origin = self.headers.get("Origin")
            if self.headers.get("Host", "").lower() not in bridge.hosts:
                return False, origin
            if origin is None:
                return True, None          # same-origin GET, curl, etc.
            if origin in bridge.origins:
                return True, origin
            return False, origin

        def _cors(self, origin: str | None):
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Private-Network", "true")

        def _send(self, status: int, payload, origin: str | None = None):
            if isinstance(payload, tuple):
                body, ctype = payload
            else:
                body, ctype = json.dumps(payload).encode(), "application/json"
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._cors(origin)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_OPTIONS(self):
            ok, origin = self._origin_ok()
            if not ok:
                self._send(403, {"error": "Origin not allowed"})
                return
            self.send_response(204)
            self._cors(origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Roku-Remote")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def _handle(self, method: str):
            url = urlparse(self.path)
            ok, origin = self._origin_ok()
            if not ok:
                self._send(403, {"error": f"Origin {origin} is not allowed to control the TV."})
                return
            if not url.path.startswith("/api/"):
                if method == "GET":
                    self._static(url.path)
                else:
                    self._send(404, {"error": "Not found"})
                return
            if self.headers.get("X-Roku-Remote") != "1":
                self._send(403, {"error": "Missing X-Roku-Remote header."}, origin)
                return
            body: dict = {}
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                if n > 65536:
                    self._send(413, {"error": "Too large"}, origin)
                    return
                raw = self.rfile.read(n) if n else b""
                if raw:
                    try:
                        body = json.loads(raw)
                    except ValueError:
                        self._send(400, {"error": "Body must be JSON."}, origin)
                        return
                if not isinstance(body, dict):
                    self._send(400, {"error": "Body must be a JSON object."}, origin)
                    return
            try:
                status, payload = bridge.route(method, url.path, body)
            except EcpUnreachable as e:
                status, payload = 504, {"error": str(e), "unreachable": True}
            except EcpError as e:
                status, payload = 502 if e.status else 400, {"error": str(e), "tv_status": e.status}
            except (ValueError, TypeError) as e:
                status, payload = 400, {"error": f"Bad request: {e}"}
            self._send(status, payload, origin)

        def _static(self, path: str):
            if site is None:
                self._send(404, {"error": "Site files not found"})
                return
            rel = path.lstrip("/") or "index.html"
            target = (site / rel).resolve()
            if site.resolve() not in target.parents and target != site.resolve():
                self._send(404, {"error": "Not found"})
                return
            if target.is_dir():
                target = target / "index.html"
            if not target.is_file():
                self._send(404, {"error": "Not found"})
                return
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript") or ctype.endswith("json"):
                ctype += "; charset=utf-8"
            self._send(200, (target.read_bytes(), ctype))

    return Handler


def serve(port: int = DEFAULT_PORT, bind: str = "127.0.0.1", remote: Remote | None = None,
          extra_origins: list[str] | None = None, site: Path | None = None,
          extra_hosts: list[str] | None = None) -> ThreadingHTTPServer:
    origins = {PAGES_ORIGIN, f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    origins.update(o.rstrip("/") for o in (extra_origins or []))
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if bind not in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "::"):
        hosts.add(f"{bind}:{port}")
        origins.add(f"http://{bind}:{port}")
    hosts.update(h.lower() for h in (extra_hosts or []))
    bridge = Bridge(remote or Remote(), origins, hosts)
    httpd = ThreadingHTTPServer((bind, port), make_handler(bridge, site if site is not None else find_site_dir()))
    httpd.daemon_threads = True
    return httpd


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Local bridge for the Roku web remote.")
    ap.add_argument("--port", type=int, default=int(os.environ.get("ROKU_BRIDGE_PORT", DEFAULT_PORT)))
    ap.add_argument("--host", help="TV IP address (otherwise the saved one, or auto-discovery)")
    ap.add_argument("--bind", default="127.0.0.1",
                    help="Address to listen on. Keep 127.0.0.1 unless you know you need LAN access.")
    ap.add_argument("--allow-origin", action="append", default=[],
                    help="Extra website origin allowed to use the bridge (repeatable)")
    ap.add_argument("--allow-host", action="append", default=[],
                    help="Extra Host header to accept, e.g. mypc.tailnet.ts.net (repeatable)")
    ap.add_argument("--open", action="store_true", help="Open the remote in the browser")
    args = ap.parse_args(argv)
    if args.bind not in ("127.0.0.1", "localhost", "::1"):
        print("WARNING: listening beyond this PC. Anyone on the network who can reach this port "
              "and pass the origin check can control the TV.", file=sys.stderr)
    httpd = serve(args.port, args.bind, Remote(args.host), args.allow_origin,
                  extra_hosts=args.allow_host)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Roku bridge running at {url}  (web remote: {PAGES_ORIGIN}/roku-remote/)", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
