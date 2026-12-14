import http.client
import json
import threading

import anyio
import pytest

from roku_remote import server
from roku_remote.bridge import PAGES_ORIGIN, serve


@pytest.fixture
def mcp(remote, monkeypatch):
    monkeypatch.setattr(server, "_remote", remote)
    return server.build_server()


def call(mcp, name, args=None):
    async def go():
        return await mcp.call_tool(name, args or {})
    return anyio.run(go)


def text_of(result):
    return "".join(getattr(c, "text", "") for c in result.content)


def test_tools_listed(mcp):
    async def go():
        return await mcp.list_tools()
    tools = anyio.run(go)
    names = {t.name for t in (tools.tools if hasattr(tools, "tools") else tools)}
    for n in ["roku_status", "roku_launch", "roku_press", "roku_volume", "roku_seek", "roku_playback",
              "roku_power", "roku_input", "roku_type", "roku_list_apps", "roku_app_icon"]:
        assert n in names


def test_tool_calls(mcp, mock):
    res = call(mcp, "roku_status")
    assert not res.is_error and "Mock Roku TV" in text_of(res)
    res = call(mcp, "roku_launch", {"app": "netflix", "content_id": "60020686", "media_type": "movie"})
    assert json.loads(text_of(res))["opened"] is True
    res = call(mcp, "roku_volume", {"calibrate": 25})
    assert json.loads(text_of(res))["volume"] == 25
    res = call(mcp, "roku_volume", {"change": 2})
    assert json.loads(text_of(res))["volume"] == 27
    res = call(mcp, "roku_press", {"keys": ["Down", "Select"]})
    assert json.loads(text_of(res))["pressed"] == ["Down", "Select"]
    res = call(mcp, "roku_app_icon", {"app": "Netflix"})
    assert res.content[0].type == "image"


def test_tool_errors_are_readable(mcp, mock):
    mock.tv.mode = "limited"
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError, match="Limited"):
        call(mcp, "roku_list_apps")


@pytest.fixture
def bridge(remote, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<h1>remote</h1>")
    httpd = serve(port=_free_port(), remote=remote, site=site)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def req(port, method, path, body=None, headers=None, host=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"X-Roku-Remote": "1", "Content-Type": "application/json"}
    if host:
        h["Host"] = host
    h.update(headers or {})
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
    r = c.getresponse()
    data = r.read()
    return r.status, dict(r.getheaders()), data


def test_bridge_from_pages_origin(bridge, mock):
    st, hd, data = req(bridge, "GET", "/api/status", headers={"Origin": PAGES_ORIGIN})
    assert st == 200 and hd["Access-Control-Allow-Origin"] == PAGES_ORIGIN
    assert json.loads(data)["device"]["model"]
    st, _, data = req(bridge, "POST", "/api/key", {"key": "Home"}, headers={"Origin": PAGES_ORIGIN})
    assert st == 200 and json.loads(data)["pressed"] == ["Home"]


def test_bridge_preflight_private_network(bridge):
    st, hd, _ = req(bridge, "OPTIONS", "/api/key", headers={
        "Origin": PAGES_ORIGIN, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Private-Network": "true"})
    assert st == 204
    assert hd["Access-Control-Allow-Private-Network"] == "true"
    assert "X-Roku-Remote" in hd["Access-Control-Allow-Headers"]


def test_bridge_blocks_other_sites(bridge, mock):
    st, _, _ = req(bridge, "POST", "/api/key", {"key": "PowerOff"}, headers={"Origin": "https://evil.example"})
    assert st == 403
    st, _, _ = req(bridge, "POST", "/api/key", {"key": "PowerOff"}, headers={"X-Roku-Remote": ""})
    assert st == 403
    # DNS rebinding: right origin pattern but a foreign Host header.
    st, _, _ = req(bridge, "POST", "/api/key", {"key": "PowerOff"}, host="evil.example:8061",
                   headers={"Origin": "http://evil.example:8061"})
    assert st == 403
    assert "PowerOff" not in mock.tv.keys


def test_bridge_serves_site_and_blocks_traversal(bridge):
    st, _, data = req(bridge, "GET", "/")
    assert st == 200 and b"remote" in data
    st, _, _ = req(bridge, "GET", "/../pyproject.toml")
    assert st == 404


def test_bridge_volume_seek_launch(bridge, mock):
    o = {"Origin": f"http://127.0.0.1:{bridge}"}
    assert json.loads(req(bridge, "POST", "/api/volume", {"calibrate": 25}, o)[2])["volume"] == 25
    assert json.loads(req(bridge, "POST", "/api/volume", {"set": 30}, o)[2])["volume"] == 30
    st, _, data = req(bridge, "POST", "/api/launch", {"app": "Netflix", "contentId": "1", "mediaType": "movie"}, o)
    assert st == 200 and json.loads(data)["opened"]
    mock.tv.start_playing("12", 600_000)
    st, _, data = req(bridge, "POST", "/api/seek", {"seconds": -30}, o)
    assert st == 200 and abs(json.loads(data)["off_by_s"]) <= 6


def test_bridge_errors(bridge, mock):
    mock.tv.mode = "disabled"
    st, _, data = req(bridge, "GET", "/api/apps")
    assert st == 502 and "Disabled" in json.loads(data)["error"]
    st, _, data = req(bridge, "POST", "/api/key", {"key": "Nope"})
    assert st == 400


def test_bridge_icon(bridge):
    st, hd, data = req(bridge, "GET", "/api/icon/12")
    assert st == 200 and hd["Content-Type"] == "image/png" and data.startswith(b"\x89PNG")
