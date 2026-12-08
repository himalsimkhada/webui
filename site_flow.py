"""The "new site" flow: one form creates an nginx reverse-proxy site and the
DNS record that points at it, on two different backends.

Order and rollback:
  1. preflight (read only): both services exist, the zone is editable, the
     record and the site don't exist yet, the certificate (if any) is saved
  2. nginx: create the site, enable it, run nginx -t, reload
  3. BIND: add the record (validated by named-checkzone, then reloaded)
DNS comes last so the name never points at a site that isn't served yet. If
any step fails, the steps already done are undone in reverse order, so a
failed run leaves both servers as they were. Each step is reported back.
"""
import ipaddress
import re
from collections import namedtuple

import backends
import registry

RECORD_TYPES = ("A", "AAAA", "CNAME")
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")
_IPV4_RE = re.compile(r"^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$")


class FlowError(Exception):
    """Bad input or a failed preflight: nothing was changed."""


Result = namedtuple("Result", "ok data error status")


def _service(name, kind):
    svc = registry.get(name)
    if svc is None:
        raise FlowError(f"Unknown service '{name}'")
    if svc.get("type") != kind:
        raise FlowError(f"Service '{name}' is not a {kind} service")
    if not svc.get("enabled", True):
        raise FlowError(f"Service '{name}' is disabled")
    return svc


def _call(service, method, path, user, body=None):
    """One backend call on its /api/v1, as a Result."""
    try:
        r = backends.call(service, method, "api/v1/" + path, json_body=body, user=user)
    except backends.BackendError as e:
        return Result(False, None, str(e), 0)
    try:
        payload = r.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    if r.status_code == 401:
        return Result(False, None, f"{service} rejected the API token", 401)
    if r.status_code >= 400 or payload.get("ok") is False:
        return Result(False, payload.get("data"), payload.get("error") or f"HTTP {r.status_code}", r.status_code)
    return Result(True, payload.get("data"), None, r.status_code)


def _record_value_ok(rtype, value):
    if rtype == "A":
        return bool(_IPV4_RE.match(value))
    if rtype == "AAAA":
        try:
            return isinstance(ipaddress.ip_address(value), ipaddress.IPv6Address)
        except ValueError:
            return False
    return bool(_HOST_RE.match(value.rstrip(".")))


def normalize(data):
    """Validate the form. Returns the cleaned request or raises FlowError."""
    host = str(data.get("hostname", "")).strip().lower().rstrip(".")
    zone = str(data.get("zone", "")).strip().lower().rstrip(".")
    if not _HOST_RE.match(host):
        raise FlowError("Hostname must be a full name like app.example.com")
    if not zone or not (host == zone or host.endswith("." + zone)):
        raise FlowError(f"{host} is not inside the zone '{zone}'")
    rtype = str(data.get("record_type", "A")).strip().upper()
    if rtype not in RECORD_TYPES:
        raise FlowError(f"Record type must be one of: {', '.join(RECORD_TYPES)}")
    value = str(data.get("record_value", "")).strip()
    if not _record_value_ok(rtype, value):
        what = {"A": "an IPv4 address", "AAAA": "an IPv6 address", "CNAME": "a host name"}[rtype]
        raise FlowError(f"The {rtype} record needs {what}")
    if rtype == "CNAME":
        if host == zone:
            raise FlowError("A CNAME can't be at the zone apex; use an A or AAAA record")
        value = value.rstrip(".") + "."
    upstream = str(data.get("upstream", "")).strip()
    if not re.match(r"^https?://[^\s;{}'\"]+$", upstream):
        raise FlowError("Upstream must be a URL like http://10.0.0.5:3000")
    site = str(data.get("site_name") or host).strip()
    if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", site):
        raise FlowError("Site name may only contain letters, digits, '.', '-' or '_'")
    return {
        "hostname": host,
        "zone": zone,
        "record_name": "@" if host == zone else host[: -len(zone) - 1],
        "record_type": rtype,
        "record_value": value,
        "upstream": upstream,
        "site_name": site,
        "websocket": bool(data.get("websocket")),
        "certificate": str(data.get("certificate") or "").strip(),
        "redirect_http": bool(data.get("redirect_http")),
        "nginx": str(data.get("nginx", "")).strip(),
        "bind": str(data.get("bind", "")).strip(),
    }


def plan(data, user):
    """Validate and run the read-only preflight. Returns (request, checks)
    where checks is a list of {"check", "ok", "detail"}; raises FlowError on
    bad input."""
    req = normalize(data)
    _service(req["nginx"], "nginx")
    _service(req["bind"], "bind")
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    r = _call(req["bind"], "GET", f"zone/{req['zone']}", user)
    if not r.ok:
        check(f"zone {req['zone']} exists on {req['bind']}", False, r.error)
    else:
        zone = r.data or {}
        problem = ("it is a protected default zone" if zone.get("protected")
                   else zone.get("structured_edit_problem") if not zone.get("structured_edit", True) else "")
        check(f"zone {req['zone']} on {req['bind']} can be edited", not problem, problem or "")
        names = (req["record_name"], req["hostname"] + ".")
        clash = [rec for rec in zone.get("records", [])
                 if str(rec.get("name", "")).lower() in names
                 and (rec.get("type") == req["record_type"] or "CNAME" in (rec.get("type"), req["record_type"]))]
        check(f"no {req['record_type']} record for {req['hostname']} yet", not clash,
              "; ".join(f"{rec.get('name')} {rec.get('type')} {rec.get('value')}" for rec in clash))

    r = _call(req["nginx"], "GET", f"site/{req['site_name']}", user)
    free = r.status == 404
    check(f"no nginx site '{req['site_name']}' on {req['nginx']} yet", free,
          "" if free else ("the site already exists" if r.ok else r.error))

    if req["certificate"]:
        r = _call(req["nginx"], "GET", "ssl", user)
        cert = next((c for c in (r.data or []) if c.get("name") == req["certificate"]), None) if r.ok else None
        check(f"certificate '{req['certificate']}' is saved on {req['nginx']}", cert is not None,
              r.error or ("" if cert else "not found in the certificate store"))
        if cert:
            req["cert_path"], req["key_path"] = cert.get("cert"), cert.get("key")
    return req, checks


def run(data, user):
    """Create the site and the record, undoing everything on failure.

    Returns {"ok", "steps", "request"}; each step is
    {"step", "ok", "detail"} and undo steps are marked "undo": true.
    """
    req, checks = plan(data, user)
    steps = [{"step": "preflight: " + c["check"], "ok": c["ok"], "detail": c["detail"]} for c in checks]
    if not all(c["ok"] for c in checks):
        return {"ok": False, "steps": steps, "request": req}

    nginx, bind, site = req["nginx"], req["bind"], req["site_name"]
    undo = []  # (label, fn) in the order the changes were made

    def step(label, ok, detail=""):
        steps.append({"step": label, "ok": bool(ok), "detail": detail or ""})
        return ok

    def rollback():
        for label, fn in reversed(undo):
            ok, err = fn()
            steps.append({"step": "undo: " + label, "ok": ok, "detail": err or "", "undo": True})
        return {"ok": False, "steps": steps, "request": req}

    tls = bool(req["certificate"])
    body = {
        "name": site, "domain": req["hostname"], "upstream": req["upstream"],
        "websocket": req["websocket"], "port": 443 if tls else 80, "http_port": 80,
        "tls": tls, "cert": req.get("cert_path"), "key": req.get("key_path"),
        "redirect_http": tls and req["redirect_http"],
    }
    r = _call(nginx, "POST", "site", user, body)
    if not step(f"create nginx site '{site}'", r.ok, r.error):
        return rollback()

    def delete_site():
        r = _call(nginx, "DELETE", f"site/{site}", user, {})
        return r.ok, r.error
    undo.append((f"delete nginx site '{site}'", delete_site))

    r = _call(nginx, "POST", f"site/{site}/toggle", user, {})
    if not step(f"enable nginx site '{site}'", r.ok, r.error):
        return rollback()

    def disable_and_reload():
        r1 = _call(nginx, "POST", f"site/{site}/toggle", user, {})
        r2 = _call(nginx, "POST", "control/reload", user, {})
        return r1.ok and r2.ok, r1.error or r2.error
    undo.append((f"disable nginx site '{site}' and reload", disable_and_reload))

    r = _call(nginx, "POST", "check", user, {})
    result = r.data if isinstance(r.data, dict) else {}
    valid = r.ok and bool(result.get("valid"))
    detail = r.error or ("" if valid else (result.get("error") or result.get("output") or "nginx -t failed"))
    if not step("nginx -t accepts the new config", valid, detail):
        return rollback()

    r = _call(nginx, "POST", "control/reload", user, {})
    if not step("reload nginx", r.ok, r.error):
        return rollback()

    record = {"name": req["record_name"], "type": req["record_type"], "value": req["record_value"]}
    r = _call(bind, "POST", f"zone/{req['zone']}/record", user, record)
    if not step(f"add {req['record_type']} {req['hostname']} -> {req['record_value']} in {req['zone']}", r.ok, r.error):
        return rollback()
    return {"ok": True, "steps": steps, "request": req}
