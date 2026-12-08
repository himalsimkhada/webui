"""The "new site" flow against two fake backends kept in memory."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import app as a  # noqa: E402
import backends  # noqa: E402
import registry  # noqa: E402
from test_app import PASSWORD, FakeResp  # noqa: E402

FORM = {
    "hostname": "app.example.com", "zone": "example.com",
    "record_type": "A", "record_value": "192.0.2.10",
    "upstream": "http://10.0.0.5:3000", "nginx": "web", "bind": "dns",
}


class Fakes:
    """nginx and BIND state, plus switches to make a step fail."""

    def __init__(self):
        self.sites = {}           # name -> {"enabled": bool, "body": dict}
        self.records = [{"name": "www", "type": "A", "value": "192.0.2.1"}]
        self.certs = [{"name": "wild", "cert": "/etc/ssl/wild.crt", "key": "/etc/ssl/wild.key"}]
        self.zone_ok = True
        self.fail = set()         # "create", "toggle", "check", "reload", "record", "down"
        self.reloads = 0
        self.calls = []

    def __call__(self, name, method, path, json_body=None, user=None, **_kw):
        self.calls.append((name, method, path, user))
        if "down" in self.fail:
            raise backends.BackendError(f"{name} unreachable: refused")
        sub = path.removeprefix("api/v1/")

        def ok(data=None):
            return FakeResp(200, data={"ok": True, "data": data})

        def err(msg, code=400):
            return FakeResp(code, data={"ok": False, "error": msg})

        if name == "dns":
            if sub == "zone/example.com" and method == "GET":
                return ok({"records": self.records, "protected": False,
                           "structured_edit": self.zone_ok,
                           "structured_edit_problem": None if self.zone_ok else "uses $INCLUDE"})
            if sub.startswith("zone/") and method == "GET":
                return err("Zone not found")
            if sub == "zone/example.com/record" and method == "POST":
                if "record" in self.fail:
                    return err("named-checkzone failed")
                self.records.append(json_body)
                return ok()
        if name == "web":
            if sub.startswith("site/") and sub.endswith("/toggle"):
                site = sub[5:-7]
                if "toggle" in self.fail:
                    return err("permission denied")
                self.sites[site]["enabled"] = not self.sites[site]["enabled"]
                return ok()
            if sub.startswith("site/") and method == "GET":
                site = sub[5:]
                return ok(self.sites[site]) if site in self.sites else err("not found", 404)
            if sub.startswith("site/") and method == "DELETE":
                self.sites.pop(sub[5:], None)
                return ok()
            if sub == "site" and method == "POST":
                if "create" in self.fail:
                    return err("Invalid upstream")
                self.sites[json_body["name"]] = {"enabled": False, "body": json_body}
                return ok()
            if sub == "check":
                bad = "check" in self.fail and any(s["enabled"] for s in self.sites.values())
                return ok({"valid": not bad, "error": "unknown directive" if bad else ""})
            if sub == "control/reload":
                if "reload" in self.fail:
                    self.fail.discard("reload")  # only the first reload fails
                    return err("reload failed", 500)
                self.reloads += 1
                return ok()
            if sub == "ssl":
                return ok(self.certs)
        return err(f"unexpected {method} {sub}", 404)


@pytest.fixture()
def fake(client, monkeypatch):
    registry.add("web", "http://web:8400", type="nginx")
    registry.add("dns", "http://dns:5000", type="bind")
    backends.sync_modules()
    f = Fakes()
    monkeypatch.setattr(backends, "call", f)
    assert client.post("/api/login", json={"password": PASSWORD}).status_code == 200
    return f


def _run(client, **over):
    return client.post("/api/flows/new-site", json={**FORM, **over})


def _steps(r):
    return [(s["step"], s["ok"]) for s in r.get_json()["data"]["steps"] if not s["step"].startswith("preflight")]


# ── Success ──────────────────────────────────────────────────────────────────

def test_creates_site_then_record(client, fake):
    r = _run(client)
    assert r.status_code == 200, r.get_json()
    assert fake.sites["app.example.com"]["enabled"] is True
    assert fake.records[-1] == {"name": "app", "type": "A", "value": "192.0.2.10"}
    assert fake.reloads == 1
    labels = [s for s, _ in _steps(r)]
    assert labels[0].startswith("create nginx site") and labels[-1].startswith("add A app.example.com")
    # DNS is the last change made.
    writes = [c for c in fake.calls if c[1] != "GET" and c[2] != "api/v1/check"]
    assert writes[-1][0] == "dns"


def test_apex_cname_and_aaaa(client, fake):
    assert _run(client, hostname="example.com", site_name="apex").status_code == 200
    assert fake.records[-1]["name"] == "@"
    r = _run(client, hostname="v6.example.com", record_type="AAAA", record_value="2001:db8::5")
    assert r.status_code == 200
    r = _run(client, hostname="alias.example.com", record_type="CNAME", record_value="lb.example.net")
    assert r.status_code == 200
    assert fake.records[-1]["value"] == "lb.example.net."


def test_tls_uses_the_saved_certificate(client, fake):
    assert _run(client, certificate="wild", redirect_http=True).status_code == 200
    body = fake.sites["app.example.com"]["body"]
    assert body["tls"] is True and body["port"] == 443 and body["redirect_http"] is True
    assert (body["cert"], body["key"]) == ("/etc/ssl/wild.crt", "/etc/ssl/wild.key")


def test_backends_are_told_the_user(client, fake):
    _run(client)
    assert {c[3] for c in fake.calls} == {"admin"}


# ── Input and preflight: nothing is changed ──────────────────────────────────

@pytest.mark.parametrize("over, msg", [
    ({"hostname": "app.other.org"}, "not inside the zone"),
    ({"hostname": "not a host"}, "Hostname"),
    ({"record_value": "999.1.1.1"}, "IPv4"),
    ({"record_type": "AAAA"}, "IPv6"),
    ({"record_type": "MX"}, "Record type"),
    ({"hostname": "example.com", "record_type": "CNAME", "record_value": "x.example.net"}, "apex"),
    ({"upstream": "http://x;rm -rf /"}, "Upstream"),
    ({"nginx": "dns"}, "not a nginx service"),
    ({"bind": "nope"}, "Unknown service"),
])
def test_bad_input_is_refused(client, fake, over, msg):
    r = _run(client, **over)
    assert r.status_code == 400
    assert msg in r.get_json()["error"]
    assert [c for c in fake.calls if c[1] != "GET"] == []


@pytest.mark.parametrize("setup, failing", [
    (lambda f: f.records.append({"name": "app", "type": "A", "value": "192.0.2.99"}), "no A record"),
    (lambda f: f.records.append({"name": "app", "type": "CNAME", "value": "x."}), "no A record"),
    (lambda f: f.sites.update({"app.example.com": {"enabled": True, "body": {}}}), "no nginx site"),
    (lambda f: setattr(f, "zone_ok", False), "can be edited"),
])
def test_preflight_stops_before_any_change(client, fake, setup, failing):
    setup(fake)
    before = (dict(fake.sites), list(fake.records))
    r = _run(client)
    assert r.status_code == 409
    bad = [s for s in r.get_json()["data"]["steps"] if not s["ok"]]
    assert bad and failing in bad[0]["step"]
    assert (fake.sites, fake.records) == before
    assert [c for c in fake.calls if c[1] != "GET"] == []


def test_unknown_certificate_fails_preflight(client, fake):
    r = _run(client, certificate="missing")
    assert r.status_code == 409
    assert fake.sites == {}


def test_unreachable_backend_fails_preflight(client, fake):
    fake.fail.add("down")
    r = _run(client)
    assert r.status_code == 409
    details = " ".join(s["detail"] for s in r.get_json()["data"]["steps"])
    assert "unreachable" in details


def test_plan_reports_checks_without_changing_anything(client, fake):
    r = client.post("/api/flows/new-site/plan", json=FORM)
    d = r.get_json()["data"]
    assert r.status_code == 200 and d["ready"] is True
    assert d["request"]["record_name"] == "app"
    assert all(c[1] == "GET" for c in fake.calls)


# ── Failures after changes: everything is undone ─────────────────────────────

@pytest.mark.parametrize("failure, failed_step", [
    ("create", "create nginx site"),
    ("toggle", "enable nginx site"),
    ("check", "nginx -t"),
    ("reload", "reload nginx"),
    ("record", "add A app.example.com"),
])
def test_failure_is_rolled_back(client, fake, failure, failed_step):
    records_before = list(fake.records)
    fake.fail.add(failure)
    r = _run(client)
    assert r.status_code == 409
    steps = _steps(r)
    failed = next(s for s, ok in steps if not ok)
    assert failed.startswith(failed_step)
    undo = [s for s, _ in steps if s.startswith("undo:")]
    assert all(ok for s, ok in steps if s.startswith("undo:"))
    assert fake.sites == {}, "the nginx site must be gone"
    assert fake.records == records_before, "no DNS record may be left"
    if failure in ("check", "reload", "record"):
        assert undo[0].startswith("undo: disable nginx site")


def test_flow_is_audited(client, fake):
    _run(client)
    fake.fail.add("record")
    _run(client, hostname="b.example.com")
    entries = client.get("/api/audit").get_json()["data"]
    flows = [e for e in entries if e["action"] == "POST /api/flows/new-site"]
    assert flows[0]["status"] == 409 and "failed at add A b.example.com" in flows[0]["detail"]
    assert flows[0]["detail"].endswith("undone")
    assert flows[1]["status"] == 200 and flows[1]["detail"].endswith("created")
    assert not any(e["action"].endswith("/plan") for e in entries)


def test_viewers_can_plan_but_not_run(client, fake):
    client.post("/api/users", json={"username": "vic", "password": "viewer-password", "role": "viewer"})
    v = a.app.test_client()
    v.environ_base["HTTP_X_WEBUI_REQUEST"] = "1"
    v.post("/api/login", json={"username": "vic", "password": "viewer-password"})
    assert v.post("/api/flows/new-site", json=FORM).status_code == 403
    assert v.post("/api/flows/new-site/plan", json=FORM).status_code == 403
