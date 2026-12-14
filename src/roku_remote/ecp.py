"""Low-level Roku External Control Protocol (ECP) client and discovery.

ECP is plain HTTP on port 8060. Reads are GET requests that return XML;
actions are POST requests with an empty body. There is no authentication:
access is governed by the TV's "Control by mobile apps" setting.
"""

from __future__ import annotations

import re
import socket
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode, urlparse

import httpx

PORT = 8060
SSDP_ADDR = ("239.255.255.250", 1900)

# Keys Roku documents for every device.
NAV_KEYS = [
    "Home", "Back", "Select", "Up", "Down", "Left", "Right",
    "Rev", "Play", "Fwd", "InstantReplay", "Info", "Search",
    "Enter", "Backspace", "FindRemote",
]
# Keys that only Roku TVs (not sticks/boxes) accept.
TV_KEYS = [
    "VolumeUp", "VolumeDown", "VolumeMute",
    "PowerOff", "PowerOn", "Power",
    "ChannelUp", "ChannelDown",
    "InputTuner", "InputHDMI1", "InputHDMI2", "InputHDMI3", "InputHDMI4", "InputAV1",
]
ALL_KEYS = NAV_KEYS + TV_KEYS
_KEY_LOOKUP = {k.lower(): k for k in ALL_KEYS}
# Friendly aliases people (and models) tend to use.
_KEY_ALIASES = {
    "ok": "Select", "enter": "Enter", "options": "Info", "star": "Info", "*": "Info",
    "replay": "InstantReplay", "instant_replay": "InstantReplay", "rewind": "Rev",
    "fastforward": "Fwd", "fast_forward": "Fwd", "ff": "Fwd", "playpause": "Play",
    "play_pause": "Play", "pause": "Play", "mute": "VolumeMute", "volup": "VolumeUp",
    "voldown": "VolumeDown", "volume_up": "VolumeUp", "volume_down": "VolumeDown",
    "on": "PowerOn", "off": "PowerOff", "power_on": "PowerOn", "power_off": "PowerOff",
    "chup": "ChannelUp", "chdown": "ChannelDown", "channel_up": "ChannelUp",
    "channel_down": "ChannelDown", "hdmi1": "InputHDMI1", "hdmi2": "InputHDMI2",
    "hdmi3": "InputHDMI3", "hdmi4": "InputHDMI4", "av": "InputAV1", "av1": "InputAV1",
    "tuner": "InputTuner", "antenna": "InputTuner", "live_tv": "InputTuner",
    "find_remote": "FindRemote", "del": "Backspace", "delete": "Backspace",
}

# device-info fields that identify the device or the home network.
SENSITIVE_FIELDS = {
    "serial-number", "device-id", "advertising-id", "wifi-mac", "ethernet-mac",
    "bluetooth-mac", "user-device-name", "default-device-name", "network-name",
    "user-device-location", "keyed-developer-id", "udn", "vendor-device-id",
    "grandcentral-version", "davinci-version",
}


class EcpError(Exception):
    """An ECP request failed. The message is written for the user."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class EcpUnreachable(EcpError):
    pass


def normalize_key(key: str) -> str:
    """Map a user-supplied key name onto ECP's exact spelling.

    Accepts exact names (case-insensitive), common aliases and Lit_ literals.
    """
    raw = key.strip()
    if raw.startswith("Lit_") or raw.startswith("lit_"):
        return "Lit_" + raw[4:]
    if raw.lower().startswith("raw:"):
        # Pass-through for keys this list doesn't know (firmware adds keys over time).
        name = raw[4:].strip()
        if name and re.fullmatch(r"[A-Za-z0-9_]+", name):
            return name
        raise EcpError(f"'{key}' isn't a valid raw key name.")
    low = raw.lower().replace(" ", "_").replace("-", "_")
    if low in _KEY_LOOKUP:
        return _KEY_LOOKUP[low]
    if low in _KEY_ALIASES:
        return _KEY_ALIASES[low]
    squashed = low.replace("_", "")
    if squashed in _KEY_LOOKUP:
        return _KEY_LOOKUP[squashed]
    if squashed in _KEY_ALIASES:
        return _KEY_ALIASES[squashed]
    raise EcpError(
        f"Unknown key '{key}'. Valid keys: {', '.join(ALL_KEYS)}, Lit_<character> to type, "
        "or raw:<Name> to send an unlisted key as-is."
    )


def literal_path(ch: str) -> str:
    """Path segment for typing one character: Lit_ + UTF-8 percent-encoding."""
    return "Lit_" + quote(ch, safe="")


def _xml(text: str) -> ET.Element:
    try:
        return ET.fromstring(text.strip())
    except ET.ParseError as e:  # pragma: no cover - device returned junk
        raise EcpError(f"The TV sent a reply that isn't valid XML: {e}") from e


def _flat(el: ET.Element) -> dict[str, str]:
    return {child.tag: (child.text or "").strip() for child in el}


@dataclass
class DiscoveredDevice:
    host: str
    usn: str = ""
    server: str = ""
    wake_mac: str = ""
    raw_headers: dict[str, str] = field(default_factory=dict)

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{PORT}"


def discover(timeout: float = 3.0, local_ip: str | None = None) -> list[DiscoveredDevice]:
    """Find Rokus on the LAN with an SSDP M-SEARCH for ST roku:ecp."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        "Host: 239.255.255.250:1900\r\n"
        'Man: "ssdp:discover"\r\n'
        "ST: roku:ecp\r\n"
        "MX: 2\r\n\r\n"
    ).encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    if local_ip:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
    sock.settimeout(0.5)
    found: dict[str, DiscoveredDevice] = {}
    try:
        sock.sendto(msg, SSDP_ADDR)
        time.sleep(0.05)
        sock.sendto(msg, SSDP_ADDR)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                data, _addr = sock.recvfrom(4096)
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                break
            headers: dict[str, str] = {}
            for line in data.decode(errors="replace").split("\r\n")[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            loc = headers.get("location", "")
            if "roku" not in (headers.get("st", "") + headers.get("server", "")).lower() or not loc:
                continue
            host = urlparse(loc).hostname or ""
            if not host:
                continue
            mac = ""
            m = re.search(r"MAC=([0-9a-fA-F:]{17})", headers.get("wakeup", ""))
            if m:
                mac = m.group(1)
            found[host] = DiscoveredDevice(
                host=host, usn=headers.get("usn", ""), server=headers.get("server", ""),
                wake_mac=mac, raw_headers=headers,
            )
    finally:
        sock.close()
    return list(found.values())


def wake_on_lan(mac: str, broadcast: str = "255.255.255.255") -> None:
    """Send a Wake-on-LAN magic packet (for TVs in deep standby that ignore ECP)."""
    hexmac = mac.replace(":", "").replace("-", "")
    if len(hexmac) != 12:
        raise EcpError(f"'{mac}' isn't a MAC address.")
    payload = bytes.fromhex("ff" * 6 + hexmac * 16)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for port in (9, 7):
            s.sendto(payload, (broadcast, port))


class EcpClient:
    """Thin, synchronous ECP client for one device."""

    def __init__(self, host: str, timeout: float = 5.0, transport: httpx.BaseTransport | None = None):
        self.host = host
        base = host if host.startswith("http") else f"http://{host}:{PORT}"
        self.base = base.rstrip("/")
        # No Origin/Referer headers: plain client requests, exactly like the Roku mobile app.
        self._http = httpx.Client(
            timeout=timeout, transport=transport,
            headers={"User-Agent": "roku-remote/0.1", "Accept": "*/*"},
        )

    def close(self) -> None:
        self._http.close()

    # -- transport -------------------------------------------------------
    def _request(self, method: str, path: str, params: dict | None = None) -> httpx.Response:
        url = self.base + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += ("&" if "?" in url else "?") + urlencode(clean, quote_via=quote)
        try:
            r = self._http.request(method, url, content=b"" if method == "POST" else None)
        except httpx.TimeoutException as e:
            raise EcpUnreachable(f"The TV at {self.host} didn't answer in time ({path}).") from e
        except httpx.TransportError as e:
            raise EcpUnreachable(
                f"Couldn't reach the TV at {self.host} ({type(e).__name__}). "
                "It may be off, asleep, or on a new IP address."
            ) from e
        if r.status_code == 401:
            raise EcpError(
                "The TV refused the command (401): network control is Disabled. On the TV go to "
                "Settings > System > Advanced system settings > Control by mobile apps > Network access "
                "and choose Enabled.", 401)
        if r.status_code == 403:
            detail = r.text.strip()[:200].rstrip(".")
            raise EcpError(
                "The TV refused the command (403)"
                + (f": {detail}" if detail else "")
                + ". If it says Limited mode, set Settings > System > Advanced system settings > "
                "Control by mobile apps > Network access to Enabled (or Permissive).", 403)
        if r.status_code == 503:
            raise EcpError("The TV said it's busy (503). This happens when launching into an app "
                           "that's already open, or while it's switching apps.", 503)
        if r.status_code == 404:
            raise EcpError(f"The TV doesn't support {path.split('?')[0]} (404).", 404)
        if r.status_code >= 400:
            raise EcpError(f"The TV returned HTTP {r.status_code} for {path}.", r.status_code)
        return r

    def get(self, path: str, params: dict | None = None) -> httpx.Response:
        return self._request("GET", path, params)

    def post(self, path: str, params: dict | None = None) -> httpx.Response:
        return self._request("POST", path, params)

    # -- queries ---------------------------------------------------------
    def device_info(self) -> dict[str, str]:
        return _flat(_xml(self.get("/query/device-info").text))

    def apps(self) -> list[dict[str, str]]:
        root = _xml(self.get("/query/apps").text)
        return [
            {"id": a.get("id", ""), "name": (a.text or "").strip(), "type": a.get("type", ""),
             "version": a.get("version", "")}
            for a in root.findall("app")
        ]

    def active_app(self) -> dict[str, str]:
        root = _xml(self.get("/query/active-app").text)
        app = root.find("app")
        out = {"id": "", "name": "", "type": ""}
        if app is not None:
            out = {"id": app.get("id", ""), "name": (app.text or "").strip(), "type": app.get("type", "")}
        ss = root.find("screensaver")
        if ss is not None:
            out["screensaver"] = (ss.text or "").strip()
        return out

    def media_player(self) -> dict:
        root = _xml(self.get("/query/media-player").text)
        out: dict = {"state": root.get("state", ""), "error": root.get("error", "false") == "true"}
        plugin = root.find("plugin")
        if plugin is not None:
            out["app_id"] = plugin.get("id", "")
            out["app_name"] = plugin.get("name", "")
        for tag in ("position", "duration", "runtime"):
            el = root.find(tag)
            if el is not None and el.text:
                m = re.match(r"(\d+)", el.text.strip())
                if m:
                    out[f"{tag}_ms"] = int(m.group(1))
        live = root.find("is_live")
        if live is not None:
            out["is_live"] = (live.text or "").strip() == "true"
        fmt = root.find("format")
        if fmt is not None:
            out["format"] = dict(fmt.attrib)
        return out

    def icon(self, app_id: str) -> tuple[bytes, str]:
        r = self.get(f"/query/icon/{quote(app_id, safe='')}")
        return r.content, r.headers.get("content-type", "image/png")

    def tv_channels(self) -> list[dict[str, str]]:
        root = _xml(self.get("/query/tv-channels").text)
        return [_flat(c) for c in root.findall("channel")]

    def tv_active_channel(self) -> dict[str, str]:
        root = _xml(self.get("/query/tv-active-channel").text)
        ch = root.find("channel")
        return _flat(ch) if ch is not None else {}

    # -- actions ---------------------------------------------------------
    def keypress(self, key: str) -> None:
        self.post(f"/keypress/{self._key_path(key)}")

    def keydown(self, key: str) -> None:
        self.post(f"/keydown/{self._key_path(key)}")

    def keyup(self, key: str) -> None:
        self.post(f"/keyup/{self._key_path(key)}")

    @staticmethod
    def _key_path(key: str) -> str:
        if key.startswith("Lit_"):
            rest = key[4:]
            return key if "%" in rest else literal_path(rest)
        return quote(key, safe="")

    def launch(self, app_id: str, params: dict | None = None) -> None:
        self.post(f"/launch/{quote(app_id, safe='.')}", params)

    def exit_app(self, app_id: str) -> None:
        self.post(f"/exit-app/{quote(app_id, safe='')}")

    def input(self, params: dict, app_id: str | None = None) -> None:
        self.post("/input" + (f"/{quote(app_id, safe='')}" if app_id else ""), params)

    def search_browse(self, params: dict) -> None:
        self.post("/search/browse", params)

    def tune(self, channel: str) -> None:
        self.post("/launch/tvinput.dtv", {"ch": channel})
