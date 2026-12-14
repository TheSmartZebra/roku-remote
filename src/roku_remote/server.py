"""Roku TV connector (MCP, stdio). Every tool talks to the TV over local ECP.

Nothing touches the network at startup: the TV is found (or rediscovered)
on the first tool call.
"""

from __future__ import annotations

import json
from typing import Any, Literal

import anyio
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from .ecp import ALL_KEYS, EcpError
from .remote import MEDIA_TYPES, Remote

INSTRUCTIONS = f"""\
Controls a Roku TV on the local network through Roku's External Control Protocol (ECP).
Start with roku_status (power, open app, what's playing, last known volume).
- Open things: roku_launch(app, content_id, media_type) opens an app by name and can deep-link
  to a title (e.g. Netflix content_id is the number in netflix.com/title/<id>; Peacock's is the
  UUID in its watch URL). media_type: {", ".join(MEDIA_TYPES)}.
- Playback: roku_playback(play|pause|toggle|stop) checks the state first, so 'pause' never
  un-pauses. roku_seek(seconds=-60) or roku_seek(to="45:14") measures where it lands.
- Volume: the TV cannot report its volume. roku_volume tracks a last known level. If the user
  tells you the number on screen, record it with roku_volume(calibrate=N) and base later
  changes on it. set=N with no known level resets to 0 first (briefly silent).
- Remote buttons: roku_press(keys) for any key or sequence, roku_hold for long-press,
  roku_type for on-screen keyboards (only works while a keyboard is showing).
- Nothing here can buy or rent anything by itself, but Select/Enter on a purchase screen would
  confirm it: never press Select/Enter on a buy/rent/subscribe screen without asking the user.
- ECP cannot read the screen (that needs developer mode). Verify results with roku_status.
Keys: {", ".join(ALL_KEYS)}, Lit_<char>.
"""

_remote: Remote | None = None


def remote() -> Remote:
    global _remote
    if _remote is None:
        _remote = Remote()
    return _remote


async def run(fn, *args, **kwargs):
    try:
        return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))
    except EcpError as e:
        raise ToolError(str(e)) from e


def j(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


# ----------------------------------------------------------------- reads
async def roku_status() -> str:
    """What the TV is doing now: power state, open app, playback state/position/duration,
    last known volume, and the network-control mode. Read-only."""
    return j(await run(remote().status))


async def roku_device_info(include_sensitive: bool = False) -> str:
    """Full device-info from the TV (model, software, capabilities, network type...).
    Serial numbers, MAC addresses, Wi-Fi name and device IDs are left out unless
    include_sensitive is true."""
    return j(await run(remote().device_info, include_sensitive))


async def roku_list_apps() -> str:
    """Installed apps/channels with their IDs."""
    apps = await run(remote().apps)
    return j([{"id": a["id"], "name": a["name"]} for a in apps])


async def roku_app_icon(app: str) -> Image:
    """The icon of an installed app (by name or ID), as an image."""
    data, ctype = await run(remote().icon, app)
    fmt = "jpeg" if "jpeg" in ctype or "jpg" in ctype else "png"
    return Image(data=data, format=fmt)


async def roku_discover(timeout_seconds: float = 3.0) -> str:
    """Search the local network for Roku devices (SSDP). Does not change which TV is used;
    call roku_set_device to pick one."""
    return j(await run(remote().discover, max(1.0, min(timeout_seconds, 10.0))))


async def roku_set_device(host: str) -> str:
    """Use the Roku at this IP address (or http://ip:8060) from now on. Checks it answers first."""
    return j(await run(remote().set_device, host))


async def roku_tv_channels() -> str:
    """Live TV (antenna) channel lineup and the current channel. Roku TVs only; empty if no
    antenna scan has been done. (Not in Roku's current docs; may be unsupported.)"""
    return j(await run(remote().channels))


# --------------------------------------------------------------- actions
async def roku_launch(app: str, content_id: str | None = None, media_type: str | None = None,
                      extra_params: dict[str, str] | None = None) -> str:
    """Open an app by name or ID, optionally deep-linking to a title with content_id and
    media_type (movie, series, season, episode, shortFormVideo, tvSpecial, live). If that app
    is already open it goes Home first (otherwise the TV answers 503). Reports whether the app
    actually opened. Opening a title never purchases anything by itself."""
    return j(await run(remote().launch, app, content_id, media_type, extra_params))


async def roku_exit_app(app: str | None = None) -> str:
    """Close an app (the open one by default) and return to the home screen. Uses ECP exit-app
    where supported, otherwise presses Home."""
    return j(await run(remote().exit_app, app))


async def roku_press(keys: list[str] | str, repeat: int = 1, gap_ms: int | None = None) -> str:
    """Press remote buttons. keys is one key or a sequence (list, or space/comma separated),
    e.g. "Down Down Right Select". repeat runs the whole sequence N times (max 100).
    Keys: Home, Back, Select (OK), Up, Down, Left, Right, Play (toggles play/pause), Rev, Fwd,
    InstantReplay, Info (*), Search, Enter, Backspace, FindRemote, VolumeUp, VolumeDown,
    VolumeMute, PowerOn, PowerOff, Power, ChannelUp, ChannelDown, InputHDMI1-4, InputAV1,
    InputTuner, or Lit_<char>. Aliases like ok, mute, hdmi2 work too; raw:<Name> sends an
    unlisted key name as-is.
    CAUTION: Select/Enter on a buy/rent/subscribe screen would confirm a purchase; ask first."""
    gap = None if gap_ms is None else max(0, min(gap_ms, 5000)) / 1000
    sent = await run(remote().press, keys, repeat, gap)
    out: dict = {"pressed": sent}
    vol = remote().volume
    if any(k.startswith("Volume") for k in sent):
        out["volume"] = vol
    return j(out)


async def roku_hold(key: str, seconds: float = 1.0) -> str:
    """Hold a button down for some seconds (keydown/keyup), e.g. hold Fwd to scrub or
    Right to scroll fast. Max 30 s."""
    await run(remote().hold, key, seconds)
    return j({"held": key, "seconds": seconds})


async def roku_type(text: str, press_enter: bool = False) -> str:
    """Type text into the on-screen keyboard that's currently showing (search boxes, sign-in
    fields). Does nothing useful if no keyboard is on screen. Never use it to type passwords."""
    n = await run(remote().type_text, text, press_enter)
    return j({"typed_characters": n, "pressed_enter": press_enter})


async def roku_playback(action: Literal["play", "pause", "toggle", "stop"]) -> str:
    """Play, pause, toggle or stop. play/pause read the player state first, so they never
    flip it the wrong way. stop presses Back (exits most players)."""
    return j(await run(remote().playback, action))


async def roku_seek(seconds: float | None = None, to: str | None = None) -> str:
    """Skip within what's playing. seconds is relative (-60 = back one minute, 30 = ahead
    30 s); to is an absolute time like "45:14" or "1:02:03". Presses InstantReplay (back) or
    Right (ahead) and re-measures the real position after each round, since apps skip
    different amounts. Resumes first if paused (apps ignore skips while paused)."""
    return j(await run(remote().seek, seconds, to))


async def roku_volume(set: int | None = None, change: int | None = None, mute: bool = False,
                      calibrate: int | None = None, force_reset: bool = False) -> str:
    """TV volume (0-100). Use exactly one of:
    - set=N: go to level N (relative from the last known level; if unknown or force_reset,
      it drops to 0 then goes up N, briefly silent).
    - change=+/-N: press volume up/down N times.
    - mute=true: toggle mute.
    - calibrate=N: record that the TV currently shows N (presses nothing). Do this whenever
      the user tells you the on-screen number. calibrate=-1 forgets the level.
    With nothing set, reports the last known level."""
    r = remote()
    if calibrate is not None:
        return j(await run(r.calibrate_volume, None if calibrate < 0 else calibrate))
    if mute:
        return j(await run(r.mute))
    if set is not None:
        return j(await run(r.set_volume, set, force_reset))
    if change is not None:
        return j(await run(r.volume_change, change))
    return j({"volume": r.volume, "note": "Last known level; the TV can't report it directly."})


async def roku_power(state: Literal["on", "off", "toggle"]) -> str:
    """Turn the TV on or off (Roku TVs). Checks the power mode first and after. If the TV
    doesn't answer when turning on, sends Wake-on-LAN when its MAC address is known."""
    return j(await run(remote().power, state))


async def roku_input(source: Literal["hdmi1", "hdmi2", "hdmi3", "hdmi4", "av1", "tuner"]) -> str:
    """Switch the TV's input (Roku TVs only). tuner = antenna/live TV."""
    return j(await run(remote().set_input, source))


async def roku_tune_channel(channel: str) -> str:
    """Tune live TV to an antenna channel number like "5.1" (Roku TVs with a tuner)."""
    return j(await run(remote().tune, channel))


async def roku_search(keyword: str, title: str | None = None,
                      type: Literal["movie", "tv-show", "person", "channel", "game"] | None = None,
                      provider_id: str | None = None, launch: bool = False,
                      season: int | None = None, show_unavailable: bool | None = None) -> str:
    """Roku's legacy universal search (/search/browse). Roku removed it in Roku OS 12, so on
    newer TVs it is accepted but may do nothing; prefer roku_launch with a content_id.
    provider_id is an app ID to restrict to; launch=true asks it to open the match."""
    return j(await run(remote().search, keyword, title=title, type=type, provider_id=provider_id,
                       launch=launch, season=season, show_unavailable=show_unavailable))


async def roku_send_input(params: dict[str, str], app: str | None = None) -> str:
    """Send custom parameters to the running app through ECP /input (apps must support it;
    used by some apps for deep links while already running)."""
    return j(await run(remote().send_input, params, app))


async def roku_wake() -> str:
    """Send a Wake-on-LAN packet to the TV (for deep standby where it stops answering)."""
    return j(await run(remote().wake))


def _ann(title: str, *, ro: bool = False, destructive: bool = False, idem: bool = False) -> ToolAnnotations:
    return ToolAnnotations(title=title, read_only_hint=ro, destructive_hint=destructive,
                           idempotent_hint=idem, open_world_hint=False)


TOOLS = [
    (roku_status, "Roku status", dict(ro=True, idem=True)),
    (roku_device_info, "Roku device info", dict(ro=True, idem=True)),
    (roku_list_apps, "List Roku apps", dict(ro=True, idem=True)),
    (roku_app_icon, "Roku app icon", dict(ro=True, idem=True)),
    (roku_discover, "Find Rokus on the network", dict(ro=True, idem=True)),
    (roku_tv_channels, "Live TV channels", dict(ro=True, idem=True)),
    (roku_set_device, "Choose Roku", dict(idem=True)),
    (roku_launch, "Open app / title", dict()),
    (roku_exit_app, "Close app", dict(idem=True)),
    (roku_press, "Press remote buttons", dict()),
    (roku_hold, "Hold a button", dict()),
    (roku_type, "Type on TV keyboard", dict()),
    (roku_playback, "Play / pause", dict(idem=True)),
    (roku_seek, "Skip back / ahead", dict()),
    (roku_volume, "Volume", dict()),
    (roku_power, "TV power", dict(idem=True)),
    (roku_input, "Switch input", dict(idem=True)),
    (roku_tune_channel, "Tune live TV channel", dict(idem=True)),
    (roku_search, "Roku search (legacy)", dict()),
    (roku_send_input, "Send app input", dict()),
    (roku_wake, "Wake TV (Wake-on-LAN)", dict(idem=True)),
]


def build_server() -> MCPServer:
    mcp: MCPServer = MCPServer(name="roku", title="Roku TV", version="0.1.0", instructions=INSTRUCTIONS)
    for fn, title, flags in TOOLS:
        mcp.add_tool(fn, title=title, annotations=_ann(title, **flags), structured_output=False)
    return mcp


def main() -> None:
    import logging
    logging.getLogger("httpx").setLevel(logging.WARNING)
    build_server().run("stdio")


if __name__ == "__main__":
    main()
