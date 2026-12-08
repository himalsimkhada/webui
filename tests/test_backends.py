"""Tests for the backend client (facade proxy with per-backend tokens)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backends  # noqa: E402

TOKEN = "k" * 64
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeResponse:
    def __init__(self, status_code, text="", data=None, ctype="application/json"):
        self.status_code = status_code
        self.text = text
        self.content = text.encode()
        self._data = data
        self.headers = {"Content-Type": ctype}

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw.get("headers") or {}))
        return self.responses.pop(0)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)


@pytest.fixture()
def modules(monkeypatch):
    old, old_tokens = dict(backends.MODULES), dict(backends._TOKENS)
    backends.sync_modules([{"name": "fake", "url": "http://backend:8400", "token": TOKEN}])
    yield backends.MODULES
    backends.MODULES.clear()
    backends.MODULES.update(old)
    backends._TOKENS.clear()
    backends._TOKENS.update(old_tokens)


def test_module_names(modules):
    assert backends.module_names() == ["fake"]


def test_health_online(modules, monkeypatch):
    monkeypatch.setattr(backends, "_session", lambda name: FakeSession(
        [FakeResponse(200, "ok\n", ctype="text/plain")]))
    h = backends.health("fake")
    assert h["online"] is True
    assert h["ready"] is True


def test_health_offline(modules, monkeypatch):
    def boom(*a, **k):
        raise backends.requests.RequestException("conn refused")
    sess = FakeSession([])
    monkeypatch.setattr(sess, "get", boom)
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    h = backends.health("fake")
    assert h["online"] is False


def test_health_non_200_is_offline(modules, monkeypatch):
    monkeypatch.setattr(backends, "_session", lambda name: FakeSession(
        [FakeResponse(502, "bad gateway", ctype="text/plain")]))
    h = backends.health("fake")
    assert h["online"] is False
    assert "502" in h["error"]


def test_health_sends_no_token(modules, monkeypatch):
    sess = FakeSession([FakeResponse(200, "ok\n", ctype="text/plain")])
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    backends.health("fake")
    assert sess.calls[0][2] == {}


def test_call_sends_bearer_token(modules, monkeypatch):
    sess = FakeSession([FakeResponse(200, data={"ok": True, "data": {"v": 1}})])
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    resp = backends.call("fake", "GET", "api/status")
    assert resp.status_code == 200
    assert sess.calls == [("GET", "http://backend:8400/api/status", AUTH)]


def test_call_passes_401_through_without_retry(modules, monkeypatch):
    sess = FakeSession([FakeResponse(401, data={"ok": False, "error": "Unauthorized"})])
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    assert backends.call("fake", "GET", "x").status_code == 401
    assert len(sess.calls) == 1


def test_call_without_token_sends_no_header(modules, monkeypatch):
    backends.sync_modules([{"name": "fake", "url": "http://backend:8400", "token": ""}])
    sess = FakeSession([FakeResponse(200, data={"ok": True})])
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    backends.call("fake", "GET", "x")
    assert "Authorization" not in sess.calls[0][2]


def test_disabled_service_is_not_a_module(modules):
    backends.sync_modules([{"name": "off", "url": "http://b:1", "token": TOKEN, "enabled": False}])
    assert backends.module_names() == []
    assert backends._TOKENS == {}


def test_call_unknown_module():
    with pytest.raises(backends.BackendError):
        backends.call("nope", "GET", "x")


def test_raw_metrics_sends_token(modules, monkeypatch):
    sess = FakeSession([FakeResponse(200, "# metric 1", ctype="text/plain")])
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    assert backends.raw_metrics("fake") == "# metric 1"
    assert sess.calls[0][2] == AUTH


def test_raw_metrics_bad_token_is_explained(modules, monkeypatch):
    monkeypatch.setattr(backends, "_session", lambda name: FakeSession([FakeResponse(401)]))
    with pytest.raises(backends.BackendError, match="rejected the API token"):
        backends.raw_metrics("fake")


INFO = {"service": "nginx-webui", "type": "nginx", "version": "2.0.0",
        "api_version": 1, "api_versions": [1], "capabilities": ["sites"]}


@pytest.mark.parametrize("code,state", [
    (401, "invalid"), (403, "invalid"), (503, "unconfigured"), (500, "error"), (404, "error"),
])
def test_inspect_failure_states(modules, monkeypatch, code, state):
    sess = FakeSession([FakeResponse(code, ctype="text/plain")])
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    assert backends.inspect("fake") == {"auth": state, "info": None}
    assert sess.calls[0][1] == "http://backend:8400/api/v1/info"
    assert sess.calls[0][2] == AUTH


def test_inspect_returns_info(modules, monkeypatch):
    sess = FakeSession([FakeResponse(200, data={"ok": True, "data": INFO})])
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    assert backends.inspect("fake") == {"auth": "ok", "info": INFO}


@pytest.mark.parametrize("body", [None, [], {"data": "nope"}, {"ok": True}])
def test_inspect_tolerates_odd_bodies(modules, monkeypatch, body):
    sess = FakeSession([FakeResponse(200, data=body)])
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    assert backends.inspect("fake") == {"auth": "ok", "info": None}


def test_inspect_unreachable(modules, monkeypatch):
    sess = FakeSession([])
    def boom(*a, **k):
        raise backends.requests.RequestException("conn refused")
    monkeypatch.setattr(sess, "get", boom)
    monkeypatch.setattr(backends, "_session", lambda name: sess)
    assert backends.inspect("fake") == {"auth": "error", "info": None}
