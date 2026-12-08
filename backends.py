"""Port-based backend client for the admin UI.

The admin UI is a facade: it proxies /api requests to each registered module
(nginx-webui, bind9-webui, ...) over HTTP ports. Each backend has its own
API token, stored with the service in the registry and sent as
`Authorization: Bearer <token>` on every request. People log in to the
portal only; the backends have no login of their own.

Modules are defined by the persistent service registry (registry.py), which
is seeded from PORTAL_MODULES on first run.
"""
import os
import re

import requests
import registry

# Zone/config saves validate with named-checkzone / named-checkconf and then
# reload, which can take several seconds. Too short a timeout reports a
# failure for a change that actually went through (and a retry duplicates it).
BACKEND_TIMEOUT = float(os.environ.get("BACKEND_TIMEOUT", "30"))

MODULES = {}   # name -> base url, enabled services only
_TOKENS = {}   # name -> API token ("" = none)
_sessions = {}


def sync_modules(entries=None):
    """Rebuild the enabled module map from registry entries."""
    MODULES.clear()
    _TOKENS.clear()
    for e in (entries if entries is not None else registry.load()):
        if e.get("enabled", True) and e.get("url"):
            MODULES[e["name"]] = e["url"]
            _TOKENS[e["name"]] = e.get("token", "")


def entries():
    """All registry entries (enabled and disabled), with module url."""
    return registry.load()


sync_modules()


class BackendError(Exception):
    """Raised when a backend cannot be reached."""


def module_names():
    return sorted(MODULES)


def base_url(name):
    return MODULES.get(name, "")


def _session(name):
    return _sessions.setdefault(name, requests.Session())


def _auth_headers(name):
    token = _TOKENS.get(name, "")
    return {"Authorization": f"Bearer {token}"} if token else {}


def health(name):
    """Probe a backend's open /healthz endpoint (no token needed)."""
    if name not in MODULES:
        raise BackendError(f"Unknown module '{name}'")
    try:
        r = _session(name).get(MODULES[name] + "/healthz", timeout=2.0)
    except requests.RequestException as e:
        return {"ok": False, "online": False, "ready": False, "error": str(e)}
    online = r.status_code == 200
    out = {"ok": True, "online": online, "ready": online and "not ready" not in r.text.lower(),
           "endpoint": "/healthz", "code": r.status_code}
    if not online:
        out["error"] = f"/healthz returned HTTP {r.status_code}"
    return out


def inspect(name):
    """Ask a backend who it is, which also tests the stored token.

    Returns {"auth": state, "info": dict or None}. auth is 'ok', 'invalid'
    (wrong token), 'unconfigured' (the backend has no API_TOKEN: it answers
    503) or 'error' (anything else, e.g. a backend too old to have
    /api/v1/info). info is the backend's /api/v1/info data when auth is 'ok'.
    """
    if name not in MODULES:
        raise BackendError(f"Unknown module '{name}'")
    try:
        r = _session(name).get(MODULES[name] + "/api/v1/info", headers=_auth_headers(name),
                               timeout=5.0)
    except requests.RequestException:
        return {"auth": "error", "info": None}
    if r.status_code in (401, 403):
        return {"auth": "invalid", "info": None}
    if r.status_code == 503:
        return {"auth": "unconfigured", "info": None}
    if r.status_code != 200:
        return {"auth": "error", "info": None}
    try:
        info = r.json().get("data")
    except (ValueError, AttributeError):
        info = None
    return {"auth": "ok", "info": info if isinstance(info, dict) else None}


def raw_metrics(name):
    """Fetch the Prometheus /metrics text of a backend."""
    if name not in MODULES:
        raise BackendError(f"Unknown module '{name}'")
    try:
        r = _session(name).get(MODULES[name] + "/metrics", headers=_auth_headers(name),
                               timeout=BACKEND_TIMEOUT)
    except requests.RequestException as e:
        raise BackendError(f"{name} unreachable: {e}") from e
    if r.status_code in (401, 403):
        raise BackendError(f"{name} rejected the API token; update it on the Services page")
    if r.status_code != 200:
        raise BackendError(f"{name} /metrics returned HTTP {r.status_code}")
    return r.text


def call(name, method, path, params=None, json_body=None, form=None, files=None, user=None):
    """Proxy a request to a backend with its API token.

    `user` (the portal user acting) goes in X-Webui-User, so the backend's own
    log names who made a change. It is informational: the token is the auth.
    """
    if name not in MODULES:
        raise BackendError(f"Unknown module '{name}'")
    url = MODULES[name] + "/" + path.lstrip("/")
    headers = _auth_headers(name)
    if user:
        headers["X-Webui-User"] = user
    try:
        return _session(name).request(
            method, url, params=params, json=json_body, data=form, files=files,
            headers=headers, timeout=BACKEND_TIMEOUT,
        )
    except requests.RequestException as e:
        raise BackendError(f"{name} unreachable: {e}") from e


_SAFE_NAME = re.compile(r"^[\w-]+$")


def valid_name(name):
    return bool(name) and bool(_SAFE_NAME.match(name))
