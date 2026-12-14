"""High-level Roku control shared by the MCP connector and the web bridge.

Adds what raw ECP lacks: finding the TV, remembering it, launching apps by
name, idempotent play/pause, exact volume levels (ECP can't read volume),
and closed-loop seeking that measures where playback actually landed.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import ecp
from .ecp import EcpClient, EcpError, EcpUnreachable

MEDIA_TYPES = ["movie", "series", "season", "episode", "shortFormVideo", "tvSpecial", "live"]
INPUTS = {
    "hdmi1": "InputHDMI1", "hdmi2": "InputHDMI2", "hdmi3": "InputHDMI3", "hdmi4": "InputHDMI4",
    "av": "InputAV1", "av1": "InputAV1", "tuner": "InputTuner", "antenna": "InputTuner",
    "live tv": "InputTuner", "livetv": "InputTuner",
}
MAX_VOLUME = 100


def state_path() -> Path:
    env = os.environ.get("ROKU_REMOTE_STATE")
    if env:
        return Path(env)
    # The home folder, not %LOCALAPPDATA%: the Claude desktop app virtualizes AppData for
    # processes it starts, which would split state between the connector and the bridge.
    return Path.home() / ".roku-remote" / "state.json"


def fmt_ms(ms: int | None) -> str:
    if ms is None:
        return "?"
    s = max(0, int(round(ms / 1000)))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def parse_time(text: str) -> int:
    """'45:14', '1:02:03', '90', '90s', '2m' -> milliseconds."""
    t = str(text).strip().lower()
    if t.endswith("ms"):
        return int(float(t[:-2]))
    if t.endswith("s") and t[:-1].replace(".", "", 1).isdigit():
        return int(float(t[:-1]) * 1000)
    if t.endswith("m") and t[:-1].replace(".", "", 1).isdigit():
        return int(float(t[:-1]) * 60000)
    parts = t.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError as e:
        raise EcpError(f"'{text}' isn't a time. Use seconds (90) or m:ss (45:14).") from e
    total = 0.0
    for n in nums:
        total = total * 60 + n
    return int(total * 1000)


@dataclass
class Timing:
    """Delays, in seconds. Tests shrink these; the defaults suit real TVs."""
    key_gap: float = 0.17          # between keys in a sequence (menu navigation)
    volume_gap: float = 0.06       # between volume presses
    launch_settle: float = 3.0     # after Home before re-launching / after launch before verifying
    seek_settle: float = 2.2       # after a skip before measuring the new position
    resume_settle: float = 2.0     # after pressing Play before measuring
    state_settle: float = 1.2      # after play/pause before re-checking the state


class Remote:
    def __init__(self, host: str | None = None, *, timing: Timing | None = None,
                 state_file: Path | None = None, allow_discovery: bool = True,
                 sleep: Callable[[float], None] = time.sleep):
        self.timing = timing or Timing()
        self._state_file = state_file or state_path()
        self._state = self._load()
        self._explicit_host = host or os.environ.get("ROKU_HOST") or None
        self._allow_discovery = allow_discovery
        self._client: EcpClient | None = None
        self._lock = threading.RLock()
        self._sleep = sleep

    # -- persisted state -------------------------------------------------
    def _load(self) -> dict:
        try:
            return json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, indent=2), encoding="utf-8")
            tmp.replace(self._state_file)
        except OSError:
            pass

    def _reload(self) -> None:
        """Pick up changes made by the other process (connector vs. bridge)."""
        fresh = self._load()
        if fresh:
            self._state = fresh

    @property
    def volume(self) -> int | None:
        self._reload()
        v = self._dev_state().get("volume")
        return v if isinstance(v, int) else None

    def _dev_state(self) -> dict:
        host = self.host or ""
        return self._state.setdefault("devices", {}).setdefault(host, {}) if host else {}

    def _set_volume_memory(self, level: int | None) -> None:
        self._reload()
        d = self._dev_state()
        if level is None:
            d.pop("volume", None)
        else:
            d["volume"] = max(0, min(MAX_VOLUME, level))
            d["volume_set_at"] = int(time.time())
        self._save()

    # -- connection ------------------------------------------------------
    @property
    def host(self) -> str | None:
        return self._explicit_host or self._state.get("host")

    def client(self) -> EcpClient:
        with self._lock:
            if self._client is not None:
                return self._client
            host = self.host
            if not host:
                if not self._allow_discovery:
                    raise EcpUnreachable("No TV is set. Set one with its IP address.")
                found = ecp.discover()
                if not found:
                    raise EcpUnreachable(
                        "No Roku answered on this network. Check the TV is on and on the same "
                        "network, or set its IP address (Settings > Network > About on the TV).")
                if len(found) > 1:
                    names = ", ".join(d.host for d in found)
                    raise EcpError(f"Found several Rokus ({names}). Pick one with set_device.")
                self._remember(found[0])
                host = found[0].host
            self._client = EcpClient(host)
            return self._client

    def _remember(self, dev: ecp.DiscoveredDevice) -> None:
        self._reload()
        self._state["host"] = dev.host
        d = self._dev_state()
        if dev.usn:
            d["usn"] = dev.usn
        if dev.wake_mac:
            d["wake_mac"] = dev.wake_mac
        self._save()

    def set_device(self, host: str) -> dict:
        host = host.strip()
        for prefix in ("http://", "https://"):
            if host.startswith(prefix):
                host = host[len(prefix):]
        host = host.split("/")[0].removesuffix(f":{ecp.PORT}")
        with self._lock:
            if self._client:
                self._client.close()
            self._explicit_host = None
            self._client = EcpClient(host)
            info = self._client.device_info()   # verify before saving
            self._reload()
            self._state["host"] = host
            self._save()
            return self._summary(info)

    def discover(self, timeout: float = 3.0) -> list[dict]:
        out = []
        found = ecp.discover(timeout)
        self._reload()
        for d in found:
            slot = self._state.setdefault("devices", {}).setdefault(d.host, {})
            if d.usn:
                slot["usn"] = d.usn
            if d.wake_mac:
                slot["wake_mac"] = d.wake_mac
        if found:
            self._save()
        for d in found:
            entry = {"host": d.host, "server": d.server}
            try:
                info = EcpClient(d.host, timeout=2.5).device_info()
                entry.update(self._summary(info))
            except EcpError as e:
                entry["error"] = str(e)
            out.append(entry)
        return out

    def _rediscover(self) -> bool:
        """The saved IP stopped answering: look for the same TV (by USN) at a new address."""
        if not self._allow_discovery or self._explicit_host:
            return False
        usn = self._dev_state().get("usn")
        old = dict(self._dev_state())
        for d in ecp.discover(2.5):
            if usn and d.usn != usn:
                continue
            self._state["host"] = d.host
            self._state.setdefault("devices", {})[d.host] = old
            self._remember(d)
            if self._client:
                self._client.close()
            self._client = EcpClient(d.host)
            return True
        return False

    def call(self, fn: Callable[[EcpClient], object]):
        """Run fn against the TV, retrying once at a rediscovered address if it vanished."""
        # Not serialized: status reads must keep flowing while a long seek or volume
        # reset runs. Only finding/creating the client is locked.
        try:
            return fn(self.client())
        except EcpUnreachable:
            with self._lock:
                found = self._rediscover()
            if found:
                return fn(self.client())
            raise

    @staticmethod
    def _summary(info: dict) -> dict:
        return {
            "model": info.get("friendly-model-name") or info.get("model-name", ""),
            "name": info.get("friendly-device-name", ""),
            "is_tv": info.get("is-tv") == "true",
            "power_mode": info.get("power-mode", ""),
            "software": info.get("software-version", ""),
            "control_mode": info.get("ecp-setting-mode", ""),
        }

    # -- reads -----------------------------------------------------------
    def device_info(self, include_sensitive: bool = False) -> dict:
        info = self.call(lambda c: c.device_info())
        if not include_sensitive:
            info = {k: v for k, v in info.items() if k not in ecp.SENSITIVE_FIELDS}
        return info

    def status(self) -> dict:
        def go(c: EcpClient):
            info = c.device_info()
            out: dict = {"device": self._summary(info), "host": c.host}
            try:
                out["active_app"] = c.active_app()
            except EcpError as e:
                out["active_app_error"] = str(e)
            try:
                mp = c.media_player()
                if "position_ms" in mp:
                    mp["position"] = fmt_ms(mp["position_ms"])
                if "duration_ms" in mp:
                    mp["duration"] = fmt_ms(mp["duration_ms"])
                out["player"] = mp
            except EcpError as e:
                out["player_error"] = str(e)
            out["volume"] = self.volume
            return out
        return self.call(go)

    def apps(self) -> list[dict]:
        return self.call(lambda c: c.apps())

    def find_app(self, app: str) -> dict:
        """Resolve an app by id or (fuzzy) name."""
        apps = self.apps()
        a = app.strip()
        for x in apps:
            if x["id"] == a:
                return x
        low = a.lower()
        exact = [x for x in apps if x["name"].lower() == low]
        if exact:
            return exact[0]
        starts = [x for x in apps if x["name"].lower().startswith(low)]
        if len(starts) == 1:
            return starts[0]
        squash = lambda s: "".join(ch for ch in s.lower() if ch.isalnum())
        contains = [x for x in apps if squash(a) and squash(a) in squash(x["name"])]
        if len(contains) == 1:
            return contains[0]
        if starts or contains:
            names = ", ".join(x["name"] for x in (starts or contains))
            raise EcpError(f"'{app}' matches several apps: {names}. Be more specific.")
        raise EcpError(f"No installed app matches '{app}'. It may need adding from the Roku Channel "
                       "Store first (that has to be done on the TV).")

    def icon(self, app: str) -> tuple[bytes, str]:
        a = self.find_app(app)
        return self.call(lambda c: c.icon(a["id"]))

    def channels(self) -> dict:
        def go(c: EcpClient):
            out = {"channels": c.tv_channels()}
            try:
                out["active"] = c.tv_active_channel()
            except EcpError as e:
                out["active_error"] = str(e)
            return out
        return self.call(go)

    # -- keys ------------------------------------------------------------
    def press(self, keys: list[str] | str, repeat: int = 1, gap: float | None = None) -> list[str]:
        if isinstance(keys, str):
            keys = [k for k in keys.replace(",", " ").split() if k]
        names = [ecp.normalize_key(k) for k in keys]
        repeat = max(1, min(int(repeat), 100))
        gap = self.timing.key_gap if gap is None else gap
        sent: list[str] = []

        def go(c: EcpClient):
            for _ in range(repeat):
                for k in names:
                    if sent:
                        self._sleep(gap)
                    c.keypress(k)
                    sent.append(k)
                    self._track_volume_key(k)
        self.call(go)
        return sent

    def _track_volume_key(self, k: str) -> None:
        v = self.volume
        if v is None:
            return
        if k == "VolumeUp":
            self._set_volume_memory(v + 1)
        elif k == "VolumeDown":
            self._set_volume_memory(v - 1)

    def hold(self, key: str, seconds: float) -> None:
        k = ecp.normalize_key(key)
        seconds = max(0.1, min(float(seconds), 30.0))

        def go(c: EcpClient):
            c.keydown(k)
            try:
                self._sleep(seconds)
            finally:
                c.keyup(k)
        self.call(go)

    def type_text(self, text: str, enter: bool = False) -> int:
        if len(text) > 500:
            raise EcpError("That's a lot of text for an on-screen keyboard; send 500 characters or fewer.")

        def go(c: EcpClient):
            for i, ch in enumerate(text):
                if i:
                    self._sleep(0.08)
                if ch == "\b":
                    c.keypress("Backspace")
                else:
                    c.keypress("Lit_" + ecp.quote(ch, safe=""))
            if enter:
                self._sleep(0.2)
                c.keypress("Enter")
        self.call(go)
        return len(text)

    # -- apps ------------------------------------------------------------
    def launch(self, app: str, content_id: str | None = None, media_type: str | None = None,
               extra: dict | None = None, verify: bool = True) -> dict:
        a = self.find_app(app)
        params: dict = {}
        if content_id:
            params["contentId"] = content_id
        if media_type:
            mt = next((m for m in MEDIA_TYPES if m.lower() == media_type.lower()), media_type)
            params["mediaType"] = mt
        if extra:
            params.update({str(k): str(v) for k, v in extra.items()})

        def go(c: EcpClient):
            notes = []
            active = c.active_app()
            if active.get("id") == a["id"] and params:
                # Deep-linking into the app that's already open returns 503 on Roku TVs.
                c.keypress("Home")
                notes.append("pressed Home first because the app was already open")
                self._sleep(self.timing.launch_settle)
            try:
                c.launch(a["id"], params)
            except EcpError as e:
                if e.status != 503:
                    raise
                c.keypress("Home")
                self._sleep(self.timing.launch_settle)
                c.launch(a["id"], params)
                notes.append("the TV was busy, so it went Home and tried again")
            result = {"app": a, "params": params, "notes": notes}
            if verify:
                self._sleep(self.timing.launch_settle)
                now = c.active_app()
                result["active_app"] = now
                result["opened"] = now.get("id") == a["id"]
            return result
        return self.call(go)

    def exit_app(self, app: str | None = None) -> dict:
        def go(c: EcpClient):
            target = self.find_app(app) if app else c.active_app()
            if not target.get("id"):
                return {"exited": None, "note": "Already on the home screen."}
            try:
                c.exit_app(target["id"])
                how = "exit-app"
            except EcpError as e:
                if e.status not in (404, 405, 501):
                    raise
                c.keypress("Home")   # older firmware: fall back to Home
                how = "Home key (this TV has no exit-app command)"
            return {"exited": target, "method": how}
        return self.call(go)

    # -- playback --------------------------------------------------------
    def player(self) -> dict:
        return self.call(lambda c: c.media_player())

    def playback(self, action: str) -> dict:
        """play | pause | toggle | stop. ECP has one Play key that toggles, so
        play and pause read the player state first and only press when needed."""
        action = action.lower().strip()
        if action not in {"play", "pause", "toggle", "stop"}:
            raise EcpError("Use play, pause, toggle or stop.")

        def go(c: EcpClient):
            before = c.media_player().get("state", "")
            if action == "stop":
                c.keypress("Back")
                return {"before": before, "pressed": ["Back"], "note": "Back exits most players."}
            want = {"play": "play", "pause": "pause"}.get(action)
            if want and before == want:
                return {"before": before, "after": before, "pressed": [], "note": f"Already {before}ing."}
            if want == "pause" and before not in ("play", "buffer"):
                return {"before": before, "pressed": [], "note": "Nothing is playing, so there's nothing to pause."}
            c.keypress("Play")
            self._sleep(self.timing.state_settle)
            after = c.media_player().get("state", "")
            return {"before": before, "after": after, "pressed": ["Play"]}
        return self.call(go)

    def seek(self, seconds: float | None = None, to: str | None = None, tolerance_s: float = 6.0,
             max_presses: int = 40) -> dict:
        """Move playback by `seconds` (negative = back) or to an absolute time `to`.

        Uses InstantReplay to go back and Right to go forward, measuring the real
        position after each round because apps skip different amounts (Netflix ~10 s).
        If paused, it resumes first, because most apps ignore skips while paused.
        """
        if seconds is None and to is None:
            raise EcpError("Give seconds (e.g. -60) or to (e.g. 45:14).")

        def pos(c: EcpClient) -> tuple[str, int | None]:
            mp = c.media_player()
            return mp.get("state", ""), mp.get("position_ms")

        def go(c: EcpClient):
            state, p = pos(c)
            if state in ("close", "", "none", "stop") or p is None:
                raise EcpError("Nothing is playing, so there's nothing to seek.")
            base = p
            resumed = False
            if state == "pause":
                c.keypress("Play")
                resumed = True
                self._sleep(self.timing.resume_settle)
                state, p = pos(c)
            target = parse_time(to) if to is not None else base + int(float(seconds) * 1000)
            target = max(0, target)
            if abs(target - p) > 15 * 60_000:
                raise EcpError(
                    f"That's a jump of {fmt_ms(abs(target - p))}. Skipping works ~10 s per press, so "
                    "jumps over 15 minutes aren't practical; use the app's own scrubber (hold Fwd/Rev).")
            tol = int(tolerance_s * 1000)
            step_est = {"back": 10_000, "fwd": 10_000}
            presses = 0
            log = []
            stalls = 0
            while presses < max_presses:
                if p is None:
                    break
                err = p - target              # >0 means we're past the target -> go back
                if abs(err) <= tol:
                    break
                direction = "back" if err > 0 else "fwd"
                step = max(3_000, step_est[direction])
                n = max(1, min(6, int(round(abs(err) / step))))
                if abs(err) < step * 0.5:
                    break                     # one more press would overshoot more than it helps
                key = "InstantReplay" if direction == "back" else "Right"
                t0 = time.monotonic()
                for i in range(n):
                    if i:
                        self._sleep(0.6)
                    c.keypress(key)
                presses += n
                before = p
                self._sleep(self.timing.seek_settle)
                state, p = pos(c)
                if p is None:
                    break
                # Playback kept running while we waited; take that out to learn the step size.
                elapsed_ms = int((time.monotonic() - t0) * 1000) if state == "play" else 0
                moved = (p - before) - elapsed_ms
                log.append({"key": key, "presses": n, "from": fmt_ms(before), "to": fmt_ms(p)})
                per = abs(moved) / n
                if per < 1_500 or (direction == "back" and moved > 0) or (direction == "fwd" and moved < 0):
                    stalls += 1
                    if stalls >= 2:
                        raise EcpError(
                            f"This app isn't responding to {key} for skipping (position stayed near "
                            f"{fmt_ms(p)}). Seek manually with Rev/Fwd on the remote.")
                else:
                    stalls = 0
                    step_est[direction] = int(0.5 * step_est[direction] + 0.5 * per)
            return {
                "start": fmt_ms(base), "target": fmt_ms(target), "now": fmt_ms(p),
                "off_by_s": None if p is None else round((p - target) / 1000, 1),
                "presses": presses, "resumed_from_pause": resumed, "rounds": log,
            }
        return self.call(go)

    # -- volume ----------------------------------------------------------
    def volume_change(self, steps: int) -> dict:
        steps = int(steps)
        if steps == 0:
            return {"volume": self.volume}
        key = "VolumeUp" if steps > 0 else "VolumeDown"
        n = min(abs(steps), MAX_VOLUME)

        def go(c: EcpClient):
            for i in range(n):
                if i:
                    self._sleep(self.timing.volume_gap)
                c.keypress(key)
        self.call(go)
        v = self.volume
        if v is not None:
            self._set_volume_memory(v + (n if steps > 0 else -n))
        return {"pressed": f"{key} x{n}", "volume": self.volume,
                "note": None if self.volume is not None else
                "The TV can't report its volume. Tell me the number on screen (calibrate) to track it."}

    def set_volume(self, level: int, force_reset: bool = False) -> dict:
        level = int(level)
        if not 0 <= level <= MAX_VOLUME:
            raise EcpError("Volume goes from 0 to 100.")
        known = self.volume
        if known is not None and not force_reset:
            res = self.volume_change(level - known)
            res["method"] = f"relative from last known level {known}"
            return res

        def go(c: EcpClient):
            for i in range(MAX_VOLUME):
                if i:
                    self._sleep(self.timing.volume_gap / 2)
                c.keypress("VolumeDown")
            self._sleep(0.5)
            for i in range(level):
                if i:
                    self._sleep(self.timing.volume_gap * 2)
                c.keypress("VolumeUp")
        self.call(go)
        self._set_volume_memory(level)
        return {"volume": level, "method": "reset to 0 then up (the TV can't report volume)",
                "note": "It goes silent for a moment while it resets."}

    def calibrate_volume(self, level: int | None) -> dict:
        """Record what the TV's on-screen volume reads now, without pressing anything."""
        if level is not None and not 0 <= int(level) <= MAX_VOLUME:
            raise EcpError("Volume goes from 0 to 100.")
        self.client()   # make sure a device (and its state slot) exists
        self._set_volume_memory(None if level is None else int(level))
        return {"volume": self.volume}

    def mute(self) -> dict:
        self.call(lambda c: c.keypress("VolumeMute"))
        return {"pressed": "VolumeMute", "note": "Mute toggles; the TV can't report whether it's muted."}

    # -- power, inputs, channels ----------------------------------------
    def power(self, state: str) -> dict:
        state = state.lower().strip()
        key = {"on": "PowerOn", "off": "PowerOff", "toggle": "Power"}.get(state)
        if not key:
            raise EcpError("Use on, off or toggle.")
        try:
            before = self.call(lambda c: c.device_info()).get("power-mode", "")
        except EcpUnreachable:
            if state != "on":
                raise
            mac = self._dev_state().get("wake_mac")
            if not mac:
                raise EcpUnreachable("The TV isn't answering and I don't know its MAC address for "
                                     "Wake-on-LAN. Run discover once while it's on.")
            ecp.wake_on_lan(mac)
            return {"sent": "Wake-on-LAN", "note": "Sent a wake packet; give it ~10 seconds."}
        if state == "on" and before == "PowerOn":
            return {"before": before, "after": before, "note": "Already on."}
        if state == "off" and before in ("Ready", "DisplayOff", "Standby", "Headless", "Suspend"):
            return {"before": before, "after": before, "note": "Already off."}
        self.call(lambda c: c.keypress(key))
        self._sleep(self.timing.state_settle * 2)
        try:
            after = self.call(lambda c: c.device_info()).get("power-mode", "")
        except EcpError:
            after = "not answering (normal for some TVs in standby)"
        return {"before": before, "pressed": key, "after": after}

    def set_input(self, source: str) -> dict:
        s = source.lower().strip().replace("-", "").replace("_", "")
        key = INPUTS.get(s) or INPUTS.get(s.replace(" ", ""))
        if not key:
            raise EcpError("Inputs: hdmi1, hdmi2, hdmi3, hdmi4, av1, tuner.")
        self.call(lambda c: c.keypress(key))
        return {"pressed": key}

    def tune(self, channel: str) -> dict:
        self.call(lambda c: c.tune(str(channel)))
        return {"tuned": str(channel)}

    # -- extras ----------------------------------------------------------
    def search(self, keyword: str, **kw) -> dict:
        params = {"keyword": keyword}
        for k, v in kw.items():
            if v is None or v == "":
                continue
            key = k.replace("_", "-")
            params[key] = ("true" if v else "false") if isinstance(v, bool) else str(v)
        self.call(lambda c: c.search_browse(params))
        return {"sent": params, "note": "Roku removed this search command in Roku OS 12, so on newer "
                "TVs it's accepted but may do nothing. Opening the app and deep-linking is more reliable."}

    def send_input(self, params: dict, app: str | None = None) -> dict:
        app_id = self.find_app(app)["id"] if app else None
        self.call(lambda c: c.input({str(k): str(v) for k, v in params.items()}, app_id))
        return {"sent": params, "app": app_id}

    def wake(self) -> dict:
        mac = self._dev_state().get("wake_mac")
        if not mac:
            raise EcpError("No MAC address saved for Wake-on-LAN yet. Run discover while the TV is on.")
        ecp.wake_on_lan(mac)
        return {"sent": "Wake-on-LAN"}
