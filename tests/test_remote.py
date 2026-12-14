import json

import pytest

from roku_remote.ecp import EcpError, normalize_key
from roku_remote.remote import Remote, fmt_ms, parse_time
from conftest import FAST


def test_normalize_key():
    assert normalize_key("ok") == "Select"
    assert normalize_key("volumeup") == "VolumeUp"
    assert normalize_key("HDMI2") == "InputHDMI2"
    assert normalize_key("instant replay") == "InstantReplay"
    assert normalize_key("Lit_a") == "Lit_a"
    with pytest.raises(EcpError):
        normalize_key("Explode")


def test_time_helpers():
    assert parse_time("45:14") == 2_714_000
    assert parse_time("1:02:03") == 3_723_000
    assert parse_time("90") == 90_000
    assert parse_time("2m") == 120_000
    assert fmt_ms(2_714_000) == "45:14"
    assert fmt_ms(3_723_000) == "1:02:03"


def test_status_and_privacy(remote, mock):
    s = remote.status()
    assert s["device"]["is_tv"] and s["device"]["control_mode"] == "enabled"
    info = remote.device_info()
    assert "serial-number" not in info and "wifi-mac" not in info and "network-name" not in info
    assert remote.device_info(include_sensitive=True)["serial-number"] == "MOCKSERIAL0001"
    # No Origin header ever goes to the TV (the mock rejects requests that carry one).
    assert all(r for r in mock.tv.requests)


def test_find_app(remote):
    assert remote.find_app("netflix")["id"] == "12"
    assert remote.find_app("Peacock")["id"] == "593099"
    assert remote.find_app("disney+")["id"] == "291097"
    assert remote.find_app("12")["name"] == "Netflix"
    with pytest.raises(EcpError, match="No installed app"):
        remote.find_app("Max")


def test_launch_deeplink_when_same_app_open_goes_home_first(remote, mock):
    mock.tv.start_playing("12", 1000)
    r = remote.launch("netflix", content_id="60020686", media_type="MOVIE")
    assert r["opened"] is True
    assert r["params"] == {"contentId": "60020686", "mediaType": "movie"}
    assert "Home" in mock.tv.keys
    assert mock.tv.launches[-1] == ("12", {"contentId": "60020686", "mediaType": "movie"})


def test_launch_plain(remote, mock):
    r = remote.launch("Peacock")
    assert r["opened"] and mock.tv.active == "593099" and mock.tv.keys == []


def test_playback_is_idempotent(remote, mock):
    mock.tv.start_playing("12", 5000)
    assert remote.playback("play")["pressed"] == []
    r = remote.playback("pause")
    assert r["pressed"] == ["Play"] and r["after"] == "pause"
    assert remote.playback("pause")["pressed"] == []
    assert remote.playback("play")["after"] == "play"
    assert remote.playback("toggle")["after"] == "pause"


def test_pause_with_nothing_playing(remote):
    assert remote.playback("pause")["pressed"] == []


def test_seek_back_one_minute_from_pause(remote, mock):
    """The real scenario: paused at 46:14, 'back it up one minute' -> ~45:14."""
    mock.tv.start_playing("12", 2_774_585)
    mock.tv.key("Play")  # pause
    r = remote.seek(seconds=-60)
    assert r["resumed_from_pause"] is True
    assert abs(r["off_by_s"]) <= 6
    assert mock.tv.player_state == "play"


def test_seek_absolute_and_forward(remote, mock):
    mock.tv.start_playing("12", 600_000)
    r = remote.seek(to="11:00")
    assert abs(r["off_by_s"]) <= 6
    assert "Right" in mock.tv.keys


def test_seek_adapts_to_bigger_skips(mock, tmp_path):
    mock.tv.skip_back_ms = 15_000
    mock.tv.start_playing("12", 1_000_000)
    r = Remote(mock.host, timing=FAST, state_file=tmp_path / "s.json", allow_discovery=False)
    res = r.seek(seconds=-90)
    assert abs(res["off_by_s"]) <= 8


def test_seek_reports_app_that_ignores_skips(remote, mock):
    mock.tv.ignore_skips = True
    mock.tv.start_playing("12", 1_000_000)
    with pytest.raises(EcpError, match="isn't responding"):
        remote.seek(seconds=-60)


def test_seek_nothing_playing(remote):
    with pytest.raises(EcpError, match="Nothing is playing"):
        remote.seek(seconds=-30)


def test_volume_unknown_resets_then_sets(remote, mock):
    assert remote.volume is None
    r = remote.set_volume(25)
    assert mock.tv.volume == 25 and remote.volume == 25 and "reset" in r["method"]


def test_volume_relative_from_calibration(remote, mock):
    mock.tv.volume = 25
    remote.calibrate_volume(25)
    remote.volume_change(+3)
    assert mock.tv.volume == 28 and remote.volume == 28
    remote.set_volume(31)
    assert mock.tv.volume == 31 and remote.volume == 31
    remote.press("VolumeDown", repeat=2)
    assert mock.tv.volume == 29 and remote.volume == 29
    # Relative set doesn't touch other keys or reset to zero.
    assert mock.tv.keys.count("VolumeDown") == 2


def test_volume_persists_between_instances(remote, mock, tmp_path):
    remote.calibrate_volume(40)
    again = Remote(mock.host, timing=FAST, state_file=tmp_path / "state.json", allow_discovery=False)
    assert again.volume == 40
    data = json.loads((tmp_path / "state.json").read_text())
    assert any(d.get("volume") == 40 for d in data["devices"].values())


def test_volume_bounds(remote):
    with pytest.raises(EcpError):
        remote.set_volume(101)


def test_type_text_encodes(remote, mock):
    remote.type_text("Shrek 2 & co?", enter=True)
    assert mock.tv.typed == "Shrek 2 & co?"
    assert mock.tv.keys[-1] == "Enter"
    assert any(p.endswith("Lit_%26") for _, p in mock.tv.requests)


def test_press_sequence_and_aliases(remote, mock):
    sent = remote.press("down, down right ok")
    assert sent == ["Down", "Down", "Right", "Select"]
    assert remote.press(["Home"], repeat=3) == ["Home"] * 3


def test_hold(remote, mock):
    remote.hold("Fwd", 0.1)
    assert mock.tv.keys[-2:] == ["/keydown/Fwd", "/keyup/Fwd"]


def test_power(remote, mock):
    assert remote.power("on")["note"] == "Already on."
    r = remote.power("off")
    assert r["pressed"] == "PowerOff" and mock.tv.power == "Ready"
    assert remote.power("off")["note"] == "Already off."
    assert remote.power("on")["after"] == "PowerOn"


def test_inputs_and_tune(remote, mock):
    remote.set_input("HDMI 2")
    assert mock.tv.input == "InputHDMI2"
    remote.set_input("antenna")
    assert mock.tv.input == "InputTuner"
    remote.tune("13.1")
    assert mock.tv.channel == "13.1"
    assert remote.channels()["channels"][0]["number"] == "5.1"


def test_exit_app(remote, mock):
    mock.tv.start_playing("12")
    assert remote.exit_app()["method"] == "exit-app"
    mock.tv.exit_app_supported = False
    mock.tv.start_playing("12")
    assert "Home" in remote.exit_app()["method"]
    assert mock.tv.active is None


def test_limited_and_disabled_modes(remote, mock):
    mock.tv.mode = "limited"
    with pytest.raises(EcpError, match="Limited|Enabled"):
        remote.apps()
    mock.tv.mode = "disabled"
    with pytest.raises(EcpError, match="Disabled"):
        remote.press("Home")


def test_unreachable_message(tmp_path):
    r = Remote("http://127.0.0.1:9", timing=FAST, state_file=tmp_path / "s.json", allow_discovery=False)
    with pytest.raises(EcpError, match="Couldn't reach|didn't answer"):
        r.status()


def test_icon(remote):
    data, ctype = remote.icon("Netflix")
    assert data.startswith(b"\x89PNG") and ctype == "image/png"


def test_search_legacy(remote, mock):
    r = remote.search("Shrek", provider_id="593099", launch=True)
    assert r["sent"]["provider-id"] == "593099" and r["sent"]["launch"] == "true"
    assert any("/search/browse?keyword=Shrek" in p for _, p in mock.tv.requests)


def test_volume_shared_between_connector_and_bridge(mock, tmp_path):
    """The MCP connector and the bridge are separate processes on one state file."""
    f = tmp_path / "shared.json"
    a = Remote(mock.host, timing=FAST, state_file=f, allow_discovery=False)
    b = Remote(mock.host, timing=FAST, state_file=f, allow_discovery=False)
    mock.tv.volume = 25
    a.calibrate_volume(25)
    assert b.volume == 25
    b.volume_change(+2)
    assert a.volume == 27
    a.set_volume(30)
    assert b.volume == 30 and mock.tv.volume == 30


def test_raw_keys(remote, mock):
    assert normalize_key("raw:PowerToggle") == "PowerToggle"
    with pytest.raises(EcpError):
        normalize_key("raw:bad/key")
    remote.press("raw:Sleep")
    assert mock.tv.keys[-1] == "Sleep"


def test_seek_refuses_huge_jumps(remote, mock):
    mock.tv.start_playing("12", 60_000)
    with pytest.raises(EcpError, match="15 minutes"):
        remote.seek(to="1:20:00")


def test_discover_saves_wake_mac(remote, monkeypatch, tmp_path):
    from roku_remote import ecp as ecp_mod
    dev = ecp_mod.DiscoveredDevice(host="127.0.0.1", usn="uuid:roku:ecp:TEST", wake_mac="aa:bb:cc:dd:ee:ff")
    monkeypatch.setattr(ecp_mod, "discover", lambda *a, **k: [dev])
    remote.discover()
    data = json.loads((tmp_path / "state.json").read_text())
    assert data["devices"]["127.0.0.1"]["wake_mac"] == "aa:bb:cc:dd:ee:ff"
