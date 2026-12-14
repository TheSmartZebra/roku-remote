import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))

from mock_roku import MockServer, MockTV  # noqa: E402
from roku_remote import ecp  # noqa: E402
from roku_remote.remote import Remote, Timing  # noqa: E402

FAST = Timing(key_gap=0, volume_gap=0, launch_settle=0.05, seek_settle=0.15,
              resume_settle=0.05, state_settle=0.02)


@pytest.fixture(autouse=True)
def no_real_tv(monkeypatch):
    """Guarantee tests never reach a real device: loopback only, no SSDP."""
    real = httpx.Client.request

    def guarded(self, method, url, *a, **kw):
        host = httpx.URL(str(url)).host
        assert host in ("127.0.0.1", "localhost"), f"test tried to reach {host}"
        return real(self, method, url, *a, **kw)

    monkeypatch.setattr(httpx.Client, "request", guarded)
    monkeypatch.setattr(ecp, "discover", lambda *a, **k: [])
    monkeypatch.setattr(ecp, "wake_on_lan", lambda *a, **k: None)
    monkeypatch.delenv("ROKU_HOST", raising=False)


@pytest.fixture
def mock():
    with MockServer(MockTV()) as m:
        yield m


@pytest.fixture
def remote(mock, tmp_path):
    return Remote(mock.host, timing=FAST, state_file=tmp_path / "state.json", allow_discovery=False)
