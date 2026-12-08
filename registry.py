"""Persistent service registry for the admin UI.

The registry is a plain JSON file (no database). Each entry describes a
backend service the facade talks to over HTTP:

    {"name": "nginx", "type": "nginx", "url": "http://127.0.0.1:8400",
     "enabled": true, "created": 1234567890}

- `name`: unique slug used as the module key (/api/module/<name>/...) and the
  handle for the UI.
- `type`: which management panel a service belongs to ("nginx", "bind", or
  "other"). Several instances may share a type (e.g. an nginx on each server).
- `url`: base URL of the backend (scheme://host:port).
- `token`: the backend's API_TOKEN, sent as `Authorization: Bearer <token>`.
  It is a secret: the file is written with mode 600 and the token is never
  returned by the API (see public()).

On first load the registry is seeded from PORTAL_MODULES for backward
compat with the previous static config, with tokens from PORTAL_TOKEN_<NAME>
(e.g. PORTAL_TOKEN_NGINX; '-' in the name becomes '_'). The file is only written when an
entry is added/updated/removed.
"""
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

SERVICE_REGISTRY_FILE = os.environ.get("SERVICE_REGISTRY_FILE", "services.json")
KNOWN_TYPES = ("nginx", "bind")
MIN_TOKEN_LENGTH = 32
_TOKEN_RE = re.compile(r"^[\x21-\x7e]+$")  # printable ASCII, no spaces
_LOCK = threading.RLock()
_cache = None
_loaded_once = False


def _seed():
    raw = os.environ.get(
        "PORTAL_MODULES",
        "nginx=http://127.0.0.1:8400,bind=http://127.0.0.1:5000",
    )
    out = []
    for part in raw.split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, url = part.split("=", 1)
        name = name.strip()
        url = url.strip().rstrip("/")
        if not url:
            continue
        typ = name if name in KNOWN_TYPES else "other"
        token = os.environ.get(_token_env_name(name), "").strip()
        out.append({"name": name, "type": typ, "url": url, "enabled": True,
                    "token": token, "created": int(time.time())})
    return out


def _token_env_name(name):
    return "PORTAL_TOKEN_" + re.sub(r"[^A-Za-z0-9]", "_", name).upper()


def _normalize(entry):
    name = str(entry.get("name", "")).strip()
    typ = str(entry.get("type", "")).strip() or "other"
    url = str(entry.get("url", "")).strip().rstrip("/")
    enabled = bool(entry.get("enabled", True))
    token = str(entry.get("token") or "").strip()
    created = entry.get("created", int(time.time()))
    return {"name": name, "type": typ, "url": url, "enabled": enabled,
            "token": token, "created": int(created)}


def public(entry):
    """An entry as the API may show it: the token replaced by has_token."""
    out = {k: v for k, v in entry.items() if k != "token"}
    out["has_token"] = bool(entry.get("token"))
    return out


def _load_file():
    path = Path(SERVICE_REGISTRY_FILE)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        entries = data if isinstance(data, list) else data.get("services", [])
        return [_normalize(e) for e in entries if isinstance(e, dict) and e.get("name")]
    except (OSError, ValueError):
        return None


def _persist(entries):
    path = Path(SERVICE_REGISTRY_FILE)
    if path.parent and str(path.parent) != ".":
        path.parent.mkdir(parents=True, exist_ok=True)
    # The file holds every backend's token: write it owner-only, atomically.
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(entries, indent=2))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load():
    """Latest registry entries (in-memory cache, seeded on first call)."""
    global _cache, _loaded_once
    with _LOCK:
        if _loaded_once and _cache is not None:
            return _cache
        entries = _load_file()
        if entries is None:
            entries = _seed()
        _cache = entries
        _loaded_once = True
        return list(_cache)


def reset():
    """Clear the cache (used by tests)."""
    global _cache, _loaded_once
    _cache = None
    _loaded_once = False


def reload():
    """Re-read the registry from disk and invalidate the cache."""
    return _force_reload()


def _force_reload():
    global _cache, _loaded_once
    with _LOCK:
        entries = _load_file()
        if entries is None:
            entries = _seed()
        _cache = entries
        _loaded_once = True
        return list(_cache)


def get(name):
    for e in load():
        if e["name"] == name:
            return e
    return None


def add(name, url, type="other", enabled=True, token=""):
    """Add an entry, persist it, and return the new entry."""
    global _cache
    name = name.strip()
    if not name:
        raise ValueError("Name is required")
    if get(name):
        raise ValueError(f"A service named '{name}' already exists")
    url = _validate_url(url)
    type = (type or "other").strip().lower() or "other"
    token = _validate_token(token)
    entry = {"name": name, "type": type, "url": url, "enabled": bool(enabled),
             "token": token, "created": int(time.time())}
    with _LOCK:
        entries = load()
        entries.append(entry)
        _cache = entries
        _persist(entries)
    return entry


def update(old_name, url=None, type=None, enabled=None, name=None, token=None):
    """Update an entry (optionally renaming it), persist it, and return it.

    token=None keeps the stored token; a string replaces it ("" clears it).
    """
    global _cache
    entry = get(old_name)
    if not entry:
        raise ValueError(f"Unknown service '{old_name}'")
    new_name = name if name is not None else old_name
    new_name = (new_name or "").strip()
    if not new_name:
        raise ValueError("Name is required")
    if new_name != old_name and get(new_name):
        raise ValueError(f"A service named '{new_name}' already exists")
    entry["name"] = new_name
    if url is not None:
        entry["url"] = _validate_url(url)
    if type is not None:
        entry["type"] = (type or "other").strip().lower() or "other"
    if enabled is not None:
        entry["enabled"] = bool(enabled)
    if token is not None:
        entry["token"] = _validate_token(token)
    with _LOCK:
        entries = load()
        entries = [_normalize(e) if e["name"] != old_name else entry for e in entries]
        _cache = entries
        _persist(entries)
    return entry


def remove(name):
    global _cache
    with _LOCK:
        entries = [e for e in load() if e["name"] != name]
        _cache = entries
        _persist(entries)
    return True


def _validate_url(url):
    url = (url or "").strip().rstrip("/")
    if not url:
        raise ValueError("URL is required")
    if "://" not in url:
        url = "http://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid URL: {url}")
    return url


def _validate_token(token):
    if token is None:
        token = ""
    if not isinstance(token, str):
        raise ValueError("Token must be a string")
    token = token.strip()
    if not token:
        return ""  # allowed: a backend running with ALLOW_NO_AUTH=true
    if len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(f"Token must be at least {MIN_TOKEN_LENGTH} characters")
    if not _TOKEN_RE.match(token):
        raise ValueError("Token must be printable ASCII without spaces")
    return token
