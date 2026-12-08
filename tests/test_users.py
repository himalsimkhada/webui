"""Users, roles and the audit log."""
import os
import stat
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import accounts  # noqa: E402
import app as a  # noqa: E402
import backends  # noqa: E402
from test_app import PASSWORD, FakeResp  # noqa: E402

OTHER_PW = "another-password-1"


def _login(c, username="admin", password=PASSWORD):
    return c.post("/api/login", json={"username": username, "password": password})


def _new_client():
    c = a.app.test_client()
    c.environ_base["HTTP_X_WEBUI_REQUEST"] = "1"
    return c


def _make_user(client, username, role, password=OTHER_PW):
    r = client.post("/api/users", json={"username": username, "password": password, "role": role})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["data"]


@pytest.fixture()
def admin(client):
    assert _login(client).status_code == 200
    return client


@pytest.fixture()
def backend(monkeypatch):
    """A fake backend 'x' that records the calls made to it."""
    calls = []
    monkeypatch.setattr(backends, "MODULES", {"x": "http://b:1"})

    def fake_call(name, method, path, **kw):
        calls.append({"method": method, "path": path, **kw})
        return FakeResp(200, data={"ok": True, "data": {}})

    monkeypatch.setattr(backends, "call", fake_call)
    return calls


def _as(role, admin_client, name=None):
    name = name or role
    _make_user(admin_client, name, role)
    c = _new_client()
    assert _login(c, name, OTHER_PW).status_code == 200
    return c


# ── First admin and login ──────────────────────────────────────────────────

def test_first_admin_comes_from_webui_password(client):
    r = _login(client)
    assert r.status_code == 200
    assert r.get_json()["data"]["user"] == {"username": "admin", "role": "admin"}
    assert client.get("/api/me").get_json()["data"] == {"username": "admin", "role": "admin"}


def test_password_only_login_still_means_admin(client):
    # The 2.0 login form sent only a password.
    assert client.post("/api/login", json={"password": PASSWORD}).status_code == 200


def test_webui_password_is_not_used_once_users_exist(admin):
    admin.post("/api/me/password", json={"current": PASSWORD, "new": OTHER_PW})
    c = _new_client()
    assert _login(c).status_code == 401
    assert _login(c, password=OTHER_PW).status_code == 200


def test_unknown_user_and_wrong_password_look_the_same(client):
    a1 = _login(client, "nobody", PASSWORD)
    a2 = _login(client, "admin", "wrong-password")
    assert a1.status_code == a2.status_code == 401
    assert a1.get_json()["error"] == a2.get_json()["error"]


def test_session_reports_the_user(admin):
    d = admin.get("/api/session").get_json()["data"]
    assert d["auth"] is True and d["user"]["role"] == "admin"


def test_no_users_and_no_password_is_refused(client):
    a.WEBUI_PASSWORD = ""
    r = client.get("/api/services")
    assert r.status_code == 503
    assert "WEBUI_PASSWORD" in r.get_json()["error"]


def test_allow_no_auth_is_an_anonymous_admin(client):
    a.WEBUI_PASSWORD = ""
    a.ALLOW_NO_AUTH = True
    d = client.get("/api/session").get_json()["data"]
    assert d["user"] == {"username": "anonymous", "role": "admin"}
    assert client.get("/api/users").status_code == 200


def test_database_is_owner_only(admin):
    mode = stat.S_IMODE(os.stat(accounts.DB_PATH).st_mode)
    assert mode == 0o600


# ── Managing users ────────────────────────────────────────────────────────

def test_create_list_and_validate_users(admin):
    _make_user(admin, "alice", "operator")
    users = admin.get("/api/users").get_json()["data"]["users"]
    assert [u["username"] for u in users] == ["admin", "alice"]
    assert all("password_hash" not in u and "session_version" not in u for u in users)
    bad = [
        {"username": "Bad Name", "password": OTHER_PW, "role": "viewer"},
        {"username": "bob", "password": "short", "role": "viewer"},
        {"username": "bob", "password": OTHER_PW, "role": "root"},
        {"username": "alice", "password": OTHER_PW, "role": "viewer"},  # duplicate
    ]
    for body in bad:
        assert admin.post("/api/users", json=body).status_code == 400, body


def test_usernames_are_case_insensitive(admin):
    _make_user(admin, "Alice", "viewer")
    c = _new_client()
    assert _login(c, "ALICE", OTHER_PW).status_code == 200


def test_disabled_user_cannot_log_in_and_is_logged_out(admin):
    alice = _as("viewer", admin, "alice")
    uid = next(u["id"] for u in admin.get("/api/users").get_json()["data"]["users"] if u["username"] == "alice")
    assert admin.put(f"/api/users/{uid}", json={"disabled": True}).status_code == 200
    assert alice.get("/api/system").status_code == 401
    assert _login(_new_client(), "alice", OTHER_PW).status_code == 401


def test_role_change_ends_the_users_sessions(admin):
    alice = _as("viewer", admin, "alice")
    uid = next(u["id"] for u in admin.get("/api/users").get_json()["data"]["users"] if u["username"] == "alice")
    admin.put(f"/api/users/{uid}", json={"role": "operator"})
    assert alice.get("/api/me").status_code == 401
    assert _login(alice, "alice", OTHER_PW).get_json()["data"]["user"]["role"] == "operator"


def test_password_change_keeps_this_session_and_ends_others(admin):
    other = _new_client()
    assert _login(other).status_code == 200
    r = admin.post("/api/me/password", json={"current": PASSWORD, "new": OTHER_PW})
    assert r.status_code == 200
    assert admin.get("/api/me").status_code == 200
    assert other.get("/api/me").status_code == 401


def test_password_change_needs_the_current_password(admin):
    r = admin.post("/api/me/password", json={"current": "wrong", "new": OTHER_PW})
    assert r.status_code == 403
    r = admin.post("/api/me/password", json={"current": PASSWORD, "new": "short"})
    assert r.status_code == 400


def test_admin_reset_password(admin):
    _make_user(admin, "alice", "viewer")
    uid = next(u["id"] for u in admin.get("/api/users").get_json()["data"]["users"] if u["username"] == "alice")
    admin.put(f"/api/users/{uid}", json={"password": "brand-new-password"})
    assert _login(_new_client(), "alice", "brand-new-password").status_code == 200


def test_last_admin_is_protected(admin):
    me = admin.get("/api/users").get_json()["data"]["users"][0]
    assert admin.put(f"/api/users/{me['id']}", json={"role": "operator"}).status_code == 400
    assert admin.put(f"/api/users/{me['id']}", json={"disabled": True}).status_code == 400
    assert admin.delete(f"/api/users/{me['id']}").status_code == 400
    # With a second admin, the first may step down.
    _make_user(admin, "second", "admin")
    assert admin.put(f"/api/users/{me['id']}", json={"role": "operator"}).status_code == 200


def test_cannot_delete_or_disable_yourself(admin):
    _make_user(admin, "second", "admin")
    me = next(u for u in admin.get("/api/users").get_json()["data"]["users"] if u["username"] == "admin")
    assert admin.delete(f"/api/users/{me['id']}").status_code == 400
    assert admin.put(f"/api/users/{me['id']}", json={"disabled": True}).status_code == 400


def test_delete_user(admin):
    alice = _as("viewer", admin, "alice")
    uid = next(u["id"] for u in admin.get("/api/users").get_json()["data"]["users"] if u["username"] == "alice")
    assert admin.delete(f"/api/users/{uid}").status_code == 200
    assert alice.get("/api/me").status_code == 401
    assert admin.delete(f"/api/users/{uid}").status_code == 404


# ── Roles ───────────────────────────────────────────────────────────────────

def test_viewer_can_read_but_not_change(admin, backend):
    v = _as("viewer", admin)
    assert v.get("/api/services").status_code == 200
    assert v.get("/api/module/x/proxy/api/status").status_code == 200
    assert v.post("/api/module/x/proxy/api/sites", json={}).status_code == 403
    assert v.put("/api/services/x", json={"url": "http://y:1"}).status_code == 403
    assert v.get("/api/module/x/proxy/api/config/file/nginx.conf").status_code == 403
    assert v.get("/api/users").status_code == 403
    assert v.get("/api/audit").status_code == 403
    assert [c["method"] for c in backend] == ["GET"]


def test_operator_can_change_backends_but_not_admin_things(admin, backend):
    o = _as("operator", admin)
    assert o.post("/api/module/x/proxy/api/sites", json={}).status_code == 200
    assert o.get("/api/module/x/proxy/api/config/file/nginx.conf").status_code == 200
    assert o.get("/api/module/x/proxy/api/backup").status_code == 403
    assert o.post("/api/module/x/proxy/api/restore").status_code == 403
    assert o.post("/api/services", json={"name": "y", "type": "nginx", "url": "http://y:1"}).status_code == 403
    assert o.get("/api/users").status_code == 403


def test_viewer_can_run_read_only_posts_unaudited(admin, backend):
    v = _as("viewer", admin, "vic")
    for path in ("api/check", "api/dig", "api/zone/preview"):
        assert v.post(f"/api/module/x/proxy/{path}", json={}).status_code == 200, path
    assert v.post("/api/module/x/proxy/api/map-hosts", json={}).status_code == 403
    assert [e["action"] for e in _audit(admin, user="vic")] == ["POST api/map-hosts", "login"]


def test_admin_can_back_up(admin, backend):
    assert admin.get("/api/module/x/proxy/api/backup").status_code == 200


def test_dot_segments_cannot_dodge_the_role_check(admin, backend):
    o = _as("operator", admin)
    for path in ("api/backup/.", "api/x/../backup", "api//backup"):
        assert o.get(f"/api/module/x/proxy/{path}").status_code in (400, 403), path


def test_backend_is_told_who_acted(admin, backend):
    o = _as("operator", admin, "olivia")
    o.post("/api/module/x/proxy/api/sites", json={})
    assert backend[-1]["user"] == "olivia"


# ── Audit log ───────────────────────────────────────────────────────────────

def _audit(c, **params):
    r = c.get("/api/audit", query_string=params)
    assert r.status_code == 200
    return r.get_json()["data"]


def test_logins_are_audited(admin):
    _login(_new_client(), "admin", "wrong-password")
    entries = _audit(admin)
    assert [(e["action"], e["status"]) for e in entries[:2]] == [("login failed", 401), ("login", 200)]


def test_changes_are_audited_but_reads_are_not(admin, backend):
    o = _as("operator", admin, "olivia")
    o.get("/api/module/x/proxy/api/sites")
    o.post("/api/module/x/proxy/api/sites", json={"name": "a", "ssl_key": "SECRET-KEY"})
    o.post("/api/module/x/proxy/api/sites", json={})
    o.get("/api/module/x/proxy/api/backup")  # forbidden for operators: still recorded
    mine = _audit(admin, user="olivia")
    assert [(e["action"], e["target"], e["status"]) for e in mine] == [
        ("GET api/backup", "x", 403),
        ("POST api/sites", "x", 200),
        ("POST api/sites", "x", 200),
        ("login", "", 200),
    ]
    assert not any("SECRET-KEY" in str(e) for e in _audit(admin))


def test_user_management_is_audited(admin):
    _make_user(admin, "alice", "viewer")
    uid = next(u["id"] for u in admin.get("/api/users").get_json()["data"]["users"] if u["username"] == "alice")
    admin.put(f"/api/users/{uid}", json={"role": "operator", "password": "brand-new-password"})
    admin.delete(f"/api/users/{uid}")
    details = [e["detail"] for e in _audit(admin)[:3]]
    assert details == ["deleted alice", "alice: role=operator, password reset", "created alice (viewer)"]
    assert not any("brand-new-password" in str(e) for e in _audit(admin))


def test_audit_paging_and_search(admin):
    for i in range(5):
        _make_user(admin, f"user{i}", "viewer")
    first = _audit(admin, limit=2)
    assert len(first) == 2
    older = _audit(admin, limit=2, before=first[-1]["id"])
    assert older[0]["id"] < first[-1]["id"]
    assert [e["detail"] for e in _audit(admin, q="user3")] == ["created user3 (viewer)"]


def test_audit_text_is_clipped_and_printable(client):
    accounts.reset_cache()
    accounts.record("a\x1b[31mb", "ip", "x" * 1000, status=200)
    e = accounts.query(limit=1)[0]
    assert e["username"] == "a[31mb"
    assert len(e["action"]) == 200
