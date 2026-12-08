"""Tests for the admin UI Flask app: auth, probes, modules, proxy, metrics."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import accounts  # noqa: E402
import app as a  # noqa: E402
import backends  # noqa: E402
import registry  # noqa: E402

PASSWORD = "test-password-123"

NGINX_INFO = {"service": "nginx-webui", "type": "nginx", "version": "2.0.0",
              "api_version": 1, "api_versions": [1], "capabilities": ["sites"]}


def _probe(auth="ok", info=None):
    return lambda name: {"auth": auth, "info": info}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    a.WEBUI_PASSWORD = PASSWORD
    a.ALLOW_NO_AUTH = False
    a._login_failures.clear()
    a._login_locked_until.clear()
    a.app.config["TESTING"] = True
    monkeypatch.setattr(registry, "SERVICE_REGISTRY_FILE", str(tmp_path / "services.json"))
    monkeypatch.setattr(accounts, "DB_PATH", str(tmp_path / "webui.db"))
    accounts.reset_cache()
    monkeypatch.setenv("PORTAL_MODULES", "")
    registry.reset()
    backends.sync_modules()
    # Never probe real hosts for the token check.
    monkeypatch.setattr(backends, "inspect", _probe("ok", NGINX_INFO))
    c = a.app.test_client()
    # The frontend sends this on every request (CSRF guard); tests do too.
    c.environ_base["HTTP_X_WEBUI_REQUEST"] = "1"
    yield c
    registry.reset()


def _login(client, password=PASSWORD, remember=False):
    return client.post("/api/login", json={"password": password, "remember": remember})


# ── Auth ───────────────────────────────────────────────────────────────

def test_api_requires_auth(client):
    assert client.get("/api/system").status_code == 401


def test_metrics_requires_auth(client):
    assert client.get("/metrics").status_code == 401


def test_probes_are_open(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200


def test_login_ok_and_session(client):
    assert _login(client).status_code == 200
    assert client.get("/api/session").get_json()["data"]["auth"] is True


def test_login_wrong_password(client):
    assert _login(client, password="wrong").status_code == 401


def test_lockout_after_failures(client):
    for _ in range(5):
        _login(client, password="wrong")
    r = _login(client, password=PASSWORD)
    assert r.status_code == 429


def test_metrics_after_login(client):
    _login(client)
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "process_resident_memory_bytes" in r.get_data(as_text=True)


def test_portal_metrics_parsed(client):
    _login(client)
    r = client.get("/api/metrics/portal")
    assert r.status_code == 200
    assert "process_resident_memory_bytes" in r.get_json()["data"]


# ── Modules / proxy ────────────────────────────────────────────────────

class FakeResp:
    def __init__(self, status=200, data=None, text="", ctype="application/json"):
        self.status_code = status
        self._json = data
        self.content = (text or "").encode()
        self.headers = {"Content-Type": ctype}

    def json(self):
        return self._json


def test_modules_lists_backends(client, monkeypatch):
    monkeypatch.setattr(backends, "entries", lambda: [{
        "name": "x", "type": "other", "url": "http://b:1",
        "enabled": True, "created": 1}])
    monkeypatch.setattr(backends, "health",
                        lambda name: {"ok": True, "online": True, "ready": True, "endpoint": "/healthz"})
    _login(client)
    r = client.get("/api/modules")
    assert r.status_code == 200
    mods = r.get_json()["data"]
    assert mods[0]["name"] == "x"
    assert mods[0]["type"] == "other"
    assert mods[0]["online"] is True


def test_modules_disabled_shows_offline(client, monkeypatch):
    monkeypatch.setattr(backends, "entries", lambda: [{
        "name": "x", "type": "nginx", "url": "http://b:1",
        "enabled": False, "created": 1}])
    _login(client)
    r = client.get("/api/modules")
    mod = r.get_json()["data"][0]
    assert mod["enabled"] is False
    assert mod["online"] is False


# ── Service registry API ─────────────────────────────────────────────────

def test_services_empty(client):
    _login(client)
    assert client.get("/api/services").get_json()["data"] == []


def test_services_add_and_list(client, monkeypatch):
    monkeypatch.setattr(backends, "health",
                        lambda name: {"ok": True, "online": True, "ready": True, "endpoint": "/healthz"})
    _login(client)
    r = client.post("/api/services", json={
        "name": "nginx-us", "type": "nginx", "url": "192.168.1.10:8400"})
    assert r.status_code == 200
    assert r.get_json()["data"]["url"] == "http://192.168.1.10:8400"
    # synced into the module map
    assert "nginx-us" in backends.module_names()
    svcs = client.get("/api/services").get_json()["data"]
    assert svcs[0]["name"] == "nginx-us"
    assert svcs[0]["type"] == "nginx"
    assert svcs[0]["online"] is True


def test_services_add_invalid(client):
    _login(client)
    assert client.post("/api/services", json={"name": "../x", "url": "http://a:1"}).status_code == 400
    assert client.post("/api/services", json={"name": "ok", "url": "ftp://a:1"}).status_code == 400


def test_services_duplicate_name(client):
    _login(client)
    client.post("/api/services", json={"name": "a", "url": "http://x:1"})
    assert client.post("/api/services", json={"name": "a", "url": "http://y:2"}).status_code == 400


def test_services_update_disable(client):
    _login(client)
    client.post("/api/services", json={"name": "a", "type": "nginx", "url": "http://x:1"})
    r = client.put("/api/services/a", json={"enabled": False})
    assert r.status_code == 200
    svc = client.get("/api/services").get_json()["data"][0]
    assert svc["enabled"] is False and svc["name"] == "a"
    assert svc["online"] is False
    assert "a" not in backends.module_names()


def test_services_update_rename(client):
    _login(client)
    client.post("/api/services", json={"name": "old", "url": "http://x:1"})
    r = client.put("/api/services/old", json={"name": "new"})
    assert r.status_code == 200
    assert r.get_json()["data"]["name"] == "new"
    names = [s["name"] for s in client.get("/api/services").get_json()["data"]]
    assert names == ["new"]


def test_services_update_rename_collision(client):
    _login(client)
    client.post("/api/services", json={"name": "a", "url": "http://x:1"})
    client.post("/api/services", json={"name": "b", "url": "http://y:2"})
    assert client.put("/api/services/a", json={"name": "b"}).status_code == 400


def test_services_update_404(client):
    _login(client)
    assert client.put("/api/services/nope", json={"url": "http://x:1"}).status_code == 400


def test_services_delete(client):
    _login(client)
    client.post("/api/services", json={"name": "a", "url": "http://x:1"})
    assert client.delete("/api/services/a").status_code == 200
    assert client.get("/api/services").get_json()["data"] == []


def test_services_never_return_the_token(client, monkeypatch):
    monkeypatch.setattr(backends, "health",
                        lambda name: {"ok": True, "online": True, "ready": True})
    _login(client)
    token = "k" * 64
    r = client.post("/api/services", json={"name": "a", "url": "http://x:1", "token": token})
    assert r.status_code == 200
    assert "token" not in r.get_json()["data"]
    assert r.get_json()["data"]["has_token"] is True
    svc = client.get("/api/services").get_json()["data"][0]
    assert "token" not in svc and svc["has_token"] is True
    assert svc["auth"] == "ok"
    assert token not in client.get("/api/services").get_data(as_text=True)
    assert token not in client.get("/api/modules").get_data(as_text=True)
    r = client.put("/api/services/a", json={"url": "http://y:2"})
    assert token not in r.get_data(as_text=True)
    assert registry.get("a")["token"] == token   # kept when omitted
    assert backends._TOKENS["a"] == token


def test_services_short_token_rejected(client):
    _login(client)
    r = client.post("/api/services", json={"name": "a", "url": "http://x:1", "token": "short"})
    assert r.status_code == 400
    assert "32 characters" in r.get_json()["error"]


def test_services_auth_state_reported(client, monkeypatch):
    monkeypatch.setattr(backends, "health",
                        lambda name: {"ok": True, "online": True, "ready": True})
    monkeypatch.setattr(backends, "inspect", _probe("invalid"))
    _login(client)
    client.post("/api/services", json={"name": "a", "url": "http://x:1"})
    d = client.post("/api/services/a/test", json={}).get_json()["data"]
    assert d["auth"] == "invalid"
    assert "compat" not in d and "backend" not in d


def _online(monkeypatch):
    monkeypatch.setattr(backends, "health",
                        lambda name: {"ok": True, "online": True, "ready": True})


def test_services_show_backend_version_and_compat(client, monkeypatch):
    _online(monkeypatch)
    _login(client)
    client.post("/api/services", json={"name": "a", "type": "nginx", "url": "http://x:1"})
    d = client.post("/api/services/a/test", json={}).get_json()["data"]
    assert d["backend"] == {"service": "nginx-webui", "type": "nginx", "version": "2.0.0", "api_version": 1}
    assert d["compat"] == "ok"


@pytest.mark.parametrize("svc_type,info,compat", [
    ("bind", NGINX_INFO, "type_mismatch"),
    ("other", NGINX_INFO, "ok"),            # "other" accepts any backend
    ("nginx", dict(NGINX_INFO, api_version=2, api_versions=[2]), "unsupported_api"),
    ("nginx", dict(NGINX_INFO, api_versions=[1, 2]), "ok"),
    ("nginx", {k: v for k, v in NGINX_INFO.items() if k != "api_versions"}, "ok"),
    ("nginx", None, "unknown"),
])
def test_services_compat(client, monkeypatch, svc_type, info, compat):
    _online(monkeypatch)
    monkeypatch.setattr(backends, "inspect", _probe("ok", info))
    _login(client)
    client.post("/api/services", json={"name": "a", "type": svc_type, "url": "http://x:1"})
    assert client.post("/api/services/a/test", json={}).get_json()["data"]["compat"] == compat


def test_services_offline_skips_auth_check(client, monkeypatch):
    monkeypatch.setattr(backends, "health",
                        lambda name: {"ok": False, "online": False, "ready": False, "error": "down"})
    def no_auth_check(name):
        raise AssertionError("inspect must not run for offline services")
    monkeypatch.setattr(backends, "inspect", no_auth_check)
    _login(client)
    client.post("/api/services", json={"name": "a", "url": "http://x:1"})
    svc = client.get("/api/services").get_json()["data"][0]
    assert svc["online"] is False and "auth" not in svc


def test_backend_login_routes_are_gone(client):
    _login(client)
    assert client.get("/api/module/x/auth").status_code == 404
    assert client.post("/api/module/x/login", json={}).status_code == 404


def test_services_test_probe(client, monkeypatch):
    monkeypatch.setattr(backends, "health",
                        lambda name: {"ok": True, "online": True, "ready": True})
    _login(client)
    client.post("/api/services", json={"name": "a", "url": "http://x:1"})
    d = client.post("/api/services/a/test", json={}).get_json()["data"]
    assert d["online"] is True
    assert client.post("/api/services/ghost/test", json={}).status_code == 400


def test_proxy_forwards_and_returns_json(client, monkeypatch):
    monkeypatch.setattr(backends, "MODULES", {"x": "http://b:1"})

    def fake_call(name, method, path, **kw):
        assert name == "x"
        assert method == "GET"
        assert path == "api/status"
        return FakeResp(200, data={"ok": True, "data": {"v": 1}})

    monkeypatch.setattr(backends, "call", fake_call)
    _login(client)
    r = client.get("/api/module/x/proxy/api/status")
    assert r.status_code == 200
    assert r.get_json()["data"]["v"] == 1


def test_proxy_passthrough_error_status(client, monkeypatch):
    monkeypatch.setattr(backends, "MODULES", {"x": "http://b:1"})
    monkeypatch.setattr(backends, "call",
                        lambda *a, **k: FakeResp(404, data={"ok": False, "error": "nope"}))
    _login(client)
    r = client.get("/api/module/x/proxy/api/whatever")
    assert r.status_code == 404
    assert r.get_json()["error"] == "nope"


def test_proxy_backend_401_does_not_end_the_portal_session(client, monkeypatch):
    monkeypatch.setattr(backends, "MODULES", {"x": "http://b:1"})
    monkeypatch.setattr(backends, "call",
                        lambda *a, **k: FakeResp(401, data={"ok": False, "error": "Unauthorized"}))
    _login(client)
    r = client.get("/api/module/x/proxy/api/status")
    assert r.status_code == 502
    assert "rejected the API token" in r.get_json()["error"]
    assert client.get("/api/session").get_json()["data"]["auth"] is True


def test_proxy_unknown_module(client, monkeypatch):
    monkeypatch.setattr(backends, "MODULES", {"x": "http://b:1"})
    _login(client)
    r = client.get("/api/module/nope/proxy/api/x")
    assert r.status_code == 400
    assert "Unknown module" in r.get_json()["error"]


def test_module_metrics_parsed_route(client, monkeypatch):
    monkeypatch.setattr(backends, "raw_metrics",
                        lambda name: "# TYPE process_resident_memory_bytes gauge\nprocess_resident_memory_bytes 1234\n")
    _login(client)
    r = client.get("/api/module/x/metrics/parsed")
    assert r.status_code == 200
    assert r.get_json()["data"]["process_resident_memory_bytes"] == 1234.0


def test_modate_requires_valid_module_name(client, monkeypatch):
    monkeypatch.setattr(backends, "MODULES", {"x": "http://b:1"})
    _login(client)
    r = client.post("/api/module/../proxy/x", json={})
    assert r.status_code in (400, 404)

# ── Hardening: CSRF header, no-password mode, secret key, proxy headers ────

def test_state_changing_request_without_csrf_header_is_rejected(client):
    _login(client)
    plain = a.app.test_client()
    with client.session_transaction() as s:
        auth = dict(s)
    with plain.session_transaction() as s:
        s.update(auth)
    r = plain.post("/api/services", json={"name": "x", "url": "http://x:1"})
    assert r.status_code == 403
    assert "X-Webui-Request" in r.get_json()["error"]
    r = plain.post("/api/module/bind/proxy/api/restore", data={"file": "x"})
    assert r.status_code == 403
    assert plain.get("/api/services").status_code == 200   # reads stay allowed


def test_no_password_rejects_api_by_default(client):
    a.WEBUI_PASSWORD = ""
    r = client.get("/api/services")
    assert r.status_code == 503
    assert "WEBUI_PASSWORD" in r.get_json()["error"]
    assert client.get("/api/session").get_json()["data"] == {
        "auth": False, "auth_required": True, "configured": False}
    assert client.post("/api/login", json={"password": ""}).status_code == 503
    assert client.get("/healthz").status_code == 200


def test_no_password_with_explicit_opt_out(client):
    a.WEBUI_PASSWORD = ""
    a.ALLOW_NO_AUTH = True
    assert client.get("/api/services").status_code == 200
    assert client.get("/api/session").get_json()["data"]["auth_required"] is False


def test_secret_key_is_never_a_known_value():
    assert a.app.secret_key not in ("webui-dev-secret-change-me", "change-me-to-a-long-random-string")
    assert len(a.app.secret_key) >= 32
    assert a.app.config["SESSION_COOKIE_SAMESITE"] == "Lax"


def test_spoofed_forwarded_for_does_not_bypass_lockout(client):
    env = {"REMOTE_ADDR": "203.0.113.7"}
    for i in range(5):
        client.post("/api/login", json={"password": "wrong"},
                    headers={"X-Forwarded-For": f"198.51.100.{i}"}, environ_base=env)
    r = client.post("/api/login", json={"password": PASSWORD},
                    headers={"X-Forwarded-For": "198.51.100.99"}, environ_base=env)
    assert r.status_code == 429


def test_client_ip_trusts_forwarded_for_only_from_proxies():
    with a.app.test_request_context("/", environ_base={"REMOTE_ADDR": "172.18.0.5"},
                                    headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.9"}):
        assert a._client_ip() == "203.0.113.9"
    with a.app.test_request_context("/", environ_base={"REMOTE_ADDR": "203.0.113.50"},
                                    headers={"X-Forwarded-For": "1.2.3.4"}):
        assert a._client_ip() == "203.0.113.50"


def test_backend_timeout_default_is_generous(monkeypatch):
    import importlib
    monkeypatch.delenv("BACKEND_TIMEOUT", raising=False)
    mod = importlib.reload(backends)
    assert mod.BACKEND_TIMEOUT == 30


# ── Production server (waitress) ──────────────────────────────────────────

def test_server_options_defaults(monkeypatch):
    for var in ("LISTEN_HOST", "THREADS", "WEBUI_PORT"):
        monkeypatch.delenv(var, raising=False)
    opts = a._server_options()
    assert opts["host"] == "0.0.0.0"
    assert opts["port"] == 8080
    assert opts["threads"] == 8
    assert opts["ident"] == ""
    # Flask enforces the exact limit; waitress only stops far bigger bodies.
    assert opts["max_request_body_size"] > a.app.config["MAX_CONTENT_LENGTH"]


def test_server_options_from_env(monkeypatch):
    monkeypatch.setenv("LISTEN_HOST", "127.0.0.1")
    monkeypatch.setenv("THREADS", "3")
    monkeypatch.setenv("WEBUI_PORT", "9999")
    opts = a._server_options()
    assert (opts["host"], opts["port"], opts["threads"]) == ("127.0.0.1", 9999, 3)


def test_server_options_ignore_bad_numbers(monkeypatch):
    monkeypatch.setenv("THREADS", "lots")
    monkeypatch.setenv("WEBUI_PORT", "")
    opts = a._server_options()
    assert opts["threads"] == 8 and opts["port"] == 8080
    monkeypatch.setenv("THREADS", "0")
    assert a._server_options()["threads"] == 1


def test_main_runs_waitress(monkeypatch, tmp_path):
    monkeypatch.setattr(accounts, "DB_PATH", str(tmp_path / "webui.db"))
    import waitress
    seen = {}
    monkeypatch.setattr(waitress, "serve", lambda app, **kw: seen.update(app=app, **kw))
    a.main()
    assert seen["app"] is a.app
    assert seen["threads"] >= 1


def test_too_large_upload_is_json_413(client, monkeypatch):
    _login(client)
    monkeypatch.setitem(a.app.config, "MAX_CONTENT_LENGTH", 1024)
    r = client.post("/api/services", json={"name": "x" * 4096, "url": "http://a:1"})
    assert r.status_code == 413
    assert r.get_json()["ok"] is False
    assert "too large" in r.get_json()["error"]
