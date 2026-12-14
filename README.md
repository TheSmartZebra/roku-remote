# Roku Remote

Control a Roku TV over your local network, two ways:

- **A Claude connector (MCP server)** with 21 tools, so Claude can open apps and titles, play, pause, skip, set exact volume levels, switch inputs, type on the TV keyboard and more.
- **A web remote** at **https://thesmartzebra.github.io/roku-remote/**, with a D-pad, transport controls, a scrubbable progress bar, volume, apps with icons, inputs, live TV, text entry and deep links. It has keyboard shortcuts and a phone-sized layout.

Both use Roku's External Control Protocol (ECP): plain HTTP on port 8060 of the TV. It needs no cloud, account or pairing.

## Turn on control on the TV

Settings → System → Advanced system settings → **Control by mobile apps** → Network access → **Enabled** (use Permissive if Enabled still refuses).
In *Limited* mode the TV answers only status questions. In *Disabled* mode it refuses everything.

## Web remote: direct to the TV (no install)

Open the site, enter the TV's IP (or press **Find my TV**), and allow **local network access** when the browser asks. The page then sends ECP commands straight to `http://<tv>:8060`.

- Works in **Chrome, Edge and Brave** (computer and Android), on the TV's network. It relies on Chromium's Local Network Access: a `fetch` with `targetAddressSpace: "local"` is exempt from mixed-content blocking once the user allows it.
- **iPad and iPhone:** Safari blocks HTTPS pages from reaching LAN devices (its Local Network Access support is still off by default). So the site makes an **iPad link**: a tiny `data:` URL with the TV's address baked in that loads the remote from this site (`docs/ipad.js`). A page opened from a `data:` URL has no HTTPS origin, so WebKit's mixed-content check doesn't apply. Paste it into Safari's address bar once and add it to Favorites. Safari can't put a `data:` link on the Home Screen, but a Shortcuts "Open URLs" shortcut with the link can (Share → Add to Home Screen).
- **Firefox** blocks it; use the bridge there.
- The TV sends no CORS headers, so the page can send commands but **can't read replies**. That means no now-playing, no installed-apps list (it shows common apps plus any you add by ID), and skips are about 10 s per press with no measurement. Volume is still exact once you tell it the number the TV shows.
- Browsers attach an `Origin` header to these commands. If a TV refuses requests that carry one, the page still says Connected (the TV answers the check), but buttons do nothing. In that case, use the bridge.
- **Find my TV** can't use SSDP from a browser, so it checks port 8060 across common home subnets.

## Web remote: through the PC bridge (more features)

The bridge relays commands and reads the TV's replies, which adds live status, exact skipping, real app icons and the installed-app list. Pick **Through PC bridge** in Connection.

```
uv run --directory path\to\roku-remote roku-bridge --open
```

- The bridge listens on `http://127.0.0.1:8061` and serves the same remote there.
- It finds the TV with SSDP on first use and remembers it. If the TV's IP changes, it looks for the same TV again.
- It only accepts this site and itself. Every API call needs an `X-Roku-Remote` header, and it checks the `Host` header, so other websites (including DNS-rebinding tricks) can't control the TV through it.
- To use it from a phone, put the bridge behind HTTPS (for example `tailscale serve 8061`), start it with `--allow-host <that name>`, and set that address as the bridge.
- `--host 192.168.x.y` picks a TV. `--allow-origin` and `--allow-host` add more sites.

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
