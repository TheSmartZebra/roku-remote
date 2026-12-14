# Roku Remote

Control a Roku TV over your local network, two ways:

- **A Claude connector (MCP server)** with 21 tools, so Claude can open apps and titles, play, pause, skip, set exact volume levels, switch inputs, type on the TV keyboard and more.
- **A web remote** at **https://thesmartzebra.github.io/roku-remote/**, with a D-pad, transport controls, a scrubbable progress bar, volume, apps with icons, inputs, live TV, text entry and deep links. It has keyboard shortcuts and a phone-sized layout.

Both use Roku's External Control Protocol (ECP): plain HTTP on port 8060 of the TV. It needs no cloud, account or pairing.

## Turn on control on the TV

Settings → System → Advanced system settings → **Control by mobile apps** → Network access → **Enabled** (use Permissive if Enabled still refuses).
In *Limited* mode the TV answers only status questions. In *Disabled* mode it refuses everything.

## The web remote needs the bridge

A secure web page can't talk to the TV directly. Browsers block plain-HTTP requests from HTTPS pages, and the TV sends no CORS headers. So the page talks to a small **bridge** on your PC, and the bridge talks to the TV:

```
uv run --directory path\to\roku-remote roku-bridge --open
```

- The bridge listens on `http://127.0.0.1:8061` and serves the same remote there.
- The first time, Chrome, Edge and Brave ask whether the site may **access devices on your local network**. Choose Allow, because that's how the page reaches the bridge.
- It finds the TV with SSDP on first use and remembers it. If the TV's IP changes, it looks for the same TV again.
- It only accepts this site and itself. Every API call needs an `X-Roku-Remote` header, and the bridge checks the `Host` header, so other websites (including DNS-rebinding tricks) can't control the TV through it.
- **Use it in a browser on the PC running the bridge.** On a phone, `127.0.0.1` is the phone itself, and a secure page can't call a plain-HTTP LAN address. To use it from a phone, put the bridge behind HTTPS (for example `tailscale serve 8061`) and start it with `--allow-host <that name>`, then set that address as the bridge in Connection.
- `--host 192.168.x.y` picks a TV. `--allow-origin` and `--allow-host` add more sites (for example a Tailscale Serve name, to use it from your phone).

## Claude connector

```
claude mcp add --scope user roku -- uv run --directory path\to\roku-remote roku-mcp
```

Highlights:

| Tool | What it does |
| --- | --- |
| `roku_status` | Power, open app, playing/paused, position/duration, last known volume |
| `roku_launch` | Opens an app by name. With `content_id` + `media_type` it deep-links to a title. If the app is already open it goes Home first, because the TV otherwise answers 503 |
| `roku_playback` | play / pause / toggle / stop. It reads the state first, so "pause" never un-pauses |
| `roku_seek` | `seconds=-60` or `to="45:14"`. It measures the real position after each skip, resumes first if paused (apps ignore skips while paused), and learns each app's skip size |
| `roku_volume` | `set`, `change`, `mute`, `calibrate`. The TV can't report its volume, so this tracks a last-known level. `calibrate=N` records what the screen shows. `set` without a known level drops to 0 and counts up |
| `roku_press`, `roku_hold`, `roku_type` | Any button or sequence, long-press, and on-screen keyboard text |
| `roku_power`, `roku_input`, `roku_tune_channel`, `roku_tv_channels` | TV power (with Wake-on-LAN fallback), HDMI/AV/antenna inputs, live TV |
| `roku_list_apps`, `roku_app_icon`, `roku_exit_app`, `roku_device_info`, `roku_discover`, `roku_set_device`, `roku_search`, `roku_send_input`, `roku_wake` | Everything else |

Nothing in this connector can buy or rent anything. Like the real remote, though, OK on a purchase screen would confirm it.

## Notes from a real TCL Roku TV (Roku OS 16)

- Deep links use `contentId` / `mediaType` (`movie`, `series`, `season`, `episode`, `shortFormVideo`, `tvSpecial`, `live`). Netflix's ID is the number in `netflix.com/title/<id>`. Peacock's is the UUID in its watch URL.
- `/search/browse` returns 200 but does nothing (Roku removed it in OS 12).
- Reading the screen (`/query/app-ui`) needs developer mode.
- On Netflix, InstantReplay skips back about 10 s, and only while playing.

## Development

```
uv sync --group dev
uv run pytest                    # 41 tests against a fake Roku; they refuse to touch a real TV
uv run python tests/mock_roku.py # fake TV on :18060 for manual testing
uv run roku-bridge --host http://127.0.0.1:18060 --port 18061
```

MIT licensed. Not affiliated with Roku, Inc.
