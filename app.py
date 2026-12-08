import hmac
import ipaddress
import logging
import os
import secrets
import time
from collections import defaultdict
from datetime import timedelta

from flask import Flask, jsonify, request, render_template, session, Response
import backends
import metrics
import registry
import system_info

app = Flask(__name__)
log = logging.getLogger("webui")
VERSION = "2.0.0"  # the release workflow checks the git tag against this


def _env_flag(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


# Password gate. Logging in here gives control of every backend (the facade
# holds each backend's API token), so with no WEBUI_PASSWORD the API refuses
# requests unless ALLOW_NO_AUTH=true is set on purpose.
WEBUI_PASSWORD = os.environ.get("WEBUI_PASSWORD", "").strip()
ALLOW_NO_AUTH = _env_flag("ALLOW_NO_AUTH")

# Session-signing key. Never a fixed fallback: whoever knows the key can forge
# a logged-in cookie. Without SECRET_KEY (or with the example placeholder),
# use a random per-process key; logins then reset on restart.
_secret = os.environ.get("SECRET_KEY", "").strip()
if not _secret or _secret == "change-me-to-a-long-random-string":
    log.warning("SECRET_KEY is not set; using a random key, so logins reset on restart.")
    _secret = secrets.token_hex(32)
app.secret_key = _secret
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(minutes=30)
# Lax keeps the cookie off cross-site POSTs (CSRF); HttpOnly keeps it from scripts.
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
# Largest request accepted (backup restores are proxied through the portal).
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_UPLOAD_MB", "32")) * 1024 * 1024


@app.errorhandler(413)
def _too_large(_e):
    mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    return jsonify({"ok": False, "error": f"Upload too large (limit {mb} MB, set MAX_UPLOAD_MB)"}), 413

if not WEBUI_PASSWORD:
    if ALLOW_NO_AUTH:
        log.warning("Authentication is DISABLED (ALLOW_NO_AUTH=true). Anyone who can reach the portal controls every backend.")
    else:
        log.error("WEBUI_PASSWORD is not set: the API will reject requests. "
                  "Set WEBUI_PASSWORD, or ALLOW_NO_AUTH=true to run without a password.")

# Every state-changing request must carry this header. A browser can't add a
# custom header to a cross-site request without a CORS preflight, which this
# app never allows, so a malicious page can't make a logged-in browser POST
# here. The bundled frontend sends it on every call.
CSRF_HEADER = "X-Webui-Request"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

# Brute-force protection: N failed logins per IP within the window = temporary lockout.
MAX_LOGIN_FAILURES = 5
LOGIN_FAIL_WINDOW = 900
LOGIN_LOCKOUT = 900
_login_failures = defaultdict(list)
_login_locked_until = {}

# Health/readiness for probes live outside the auth gate.
OPEN_PATHS = ("/healthz", "/readyz")


def _parse_networks(spec):
    nets = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            log.warning("Ignoring invalid TRUSTED_PROXIES entry: %s", part)
    return nets


# Proxies whose X-Forwarded-For header we believe (e.g. nginx in front of the
# portal). Requests from anywhere else are identified by their own address.
TRUSTED_PROXIES = _parse_networks(os.environ.get(
    "TRUSTED_PROXIES",
    "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
))


def _is_trusted_proxy(addr):
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(ip in net for net in TRUSTED_PROXIES)


def _client_ip():
    """Real client IP for the login lockout.

    X-Forwarded-For is only honoured from a trusted proxy and is read right to
    left: entries a client writes itself are on the left, so the first
    untrusted address from the right is the client.
    """
    remote = request.remote_addr or "unknown"
    if not _is_trusted_proxy(remote):
        return remote
    hops = [h.strip() for h in request.headers.get("X-Forwarded-For", "").split(",") if h.strip()]
    for hop in reversed(hops):
        if not _is_trusted_proxy(hop):
            return hop
    return hops[0] if hops else remote


def _lockout_remaining(ip):
    until = _login_locked_until.get(ip, 0)
    remaining = int(until - time.time())
    if remaining > 0:
        return remaining
    if until:
        _login_locked_until.pop(ip, None)
    return 0


def _record_failure(ip):
    now = time.time()
    _login_failures[ip] = [t for t in _login_failures[ip] if now - t < LOGIN_FAIL_WINDOW]
    _login_failures[ip].append(now)
    if len(_login_failures[ip]) >= MAX_LOGIN_FAILURES:
        _login_locked_until[ip] = now + LOGIN_LOCKOUT
        _login_failures.pop(ip, None)


def _clear_failures(ip):
    _login_failures.pop(ip, None)
    _login_locked_until.pop(ip, None)


def is_authenticated():
    return bool(session.get("auth"))


def _ok(data=None, msg=None):
    r = {"ok": True}
    if data is not None:
        r["data"] = data
    if msg:
        r["message"] = msg
    return jsonify(r)


def _err(msg, code=400):
    return jsonify({"ok": False, "error": str(msg)}), code


@app.before_request
def hooks():
    metrics.record_request_started()


@app.after_request
def record_status(response):
    metrics.record_request_finished(response.status_code)
    return response


@app.before_request
def csrf_guard():
    if request.method in SAFE_METHODS or request.url_rule is None:
        return None
    if request.headers.get(CSRF_HEADER) != "1":
        return _err(f"Missing {CSRF_HEADER} header", code=403)
    return None


@app.before_request
def protect_endpoints():
    if request.path in OPEN_PATHS:
        return None
    if request.endpoint in ("index", "static", "api_login", "api_session"):
        return None
    if not WEBUI_PASSWORD:
        if ALLOW_NO_AUTH:
            return None
        return _err("Authentication is not configured: set WEBUI_PASSWORD "
                    "(or ALLOW_NO_AUTH=true to run without one)", code=503)
    if not is_authenticated():
        return _err("Unauthorized", code=401)
    return None


@app.route("/")
def index():
    return render_template("index.html")


# ── Probes & own metrics ─────────────────────────────────────────────────

@app.route("/healthz")
def healthz():
    return Response("ok\n", mimetype="text/plain")


@app.route("/readyz")
def readyz():
    if metrics.ready():
        return Response("ok\n", mimetype="text/plain")
    return Response("not ready\n", mimetype="text/plain", status=503)


@app.route("/metrics")
def api_metrics():
    return Response(metrics.metrics_text(), mimetype="text/plain; version=0.0.4; charset=utf-8")


@app.route("/api/metrics/portal")
def api_metrics_portal():
    text = metrics.metrics_text()
    s = metrics.summarize(text)
    for line in text.splitlines():
        if line.startswith("http_requests_total{") and 'code="total"' in line:
            try:
                s["http_requests_total"] = float(line.rstrip().split()[-1])
            except (ValueError, IndexError):
                pass
            break
    return _ok(s)


# ── Authentication ──────────────────────────────────────────────────────────

@app.route("/api/session")
def api_session():
    if not WEBUI_PASSWORD:
        if ALLOW_NO_AUTH:
            return _ok({"auth": True, "auth_required": False})
        return _ok({"auth": False, "auth_required": True, "configured": False})
    return _ok({"auth": is_authenticated(), "auth_required": True})


@app.route("/api/login", methods=["POST"])
def api_login():
    if not WEBUI_PASSWORD:
        if ALLOW_NO_AUTH:
            return _err("Authentication is not enabled")
        return _err("Authentication is not configured: set WEBUI_PASSWORD on the portal", code=503)
    ip = _client_ip()
    remaining = _lockout_remaining(ip)
    if remaining > 0:
        return _err(f"Too many failed attempts. Try again in {max(1, -(-remaining // 60))} minute(s).", code=429)
    data = request.get_json(silent=True) or {}
    password = data.get("password", "")
    if not isinstance(password, str) or not hmac.compare_digest(
            password.encode(), WEBUI_PASSWORD.encode()):
        _record_failure(ip)
        return _err("Incorrect password", code=401)
    _clear_failures(ip)
    session["auth"] = True
    session.permanent = bool(data.get("remember", False))
    session.permanent_session_lifetime = app.config["PERMANENT_SESSION_LIFETIME"]
    return _ok({"auth": True, "auth_required": True})


@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.clear()
    return _ok(msg="Logged out")


# ── Dashboard ───────────────────────────────────────────────────────────────

@app.route("/api/system")
def api_system():
    return _ok(system_info.get_system_status())


@app.route("/api/modules")
def api_modules():
    mods = []
    for e in backends.entries():
        entry = {
            "name": e["name"],
            "type": e.get("type", "other"),
            "url": e["url"],
            "enabled": e.get("enabled", True),
        }
        if entry["enabled"]:
            h = backends.health(e["name"])
            entry["online"] = h.get("online", False)
            entry.update({k: v for k, v in h.items() if k not in ("ok",)})
        else:
            entry["online"] = False
            entry["ready"] = False
            entry["endpoint"] = None
        mods.append(entry)
    return _ok(mods)


# ── Service registry ─────────────────────────────────────────────────────────

@app.route("/api/services", methods=["GET", "POST"])
def api_services():
    if request.method == "GET":
        out = []
        for e in backends.entries():
            out.append(_service_status(e))
        return _ok(out)
    body = request.get_json(silent=True) or {}
    if not backends.valid_name(body.get("name", "")):
        return _err("Name must be letters, digits, '-' or '_'")
    try:
        entry = registry.add(
            body["name"], body.get("url", ""),
            type=body.get("type", "other"),
            enabled=body.get("enabled", True),
            token=body.get("token", ""),
        )
    except ValueError as e:
        return _err(str(e))
    backends.sync_modules()
    return _ok(registry.public(entry), msg="Service added")


@app.route("/api/services/<name>", methods=["PUT", "DELETE"])
def api_service(name):
    if not backends.valid_name(name):
        return _err("Invalid service name")
    if request.method == "DELETE":
        try:
            registry.remove(name)
        except (ValueError, OSError) as e:
            return _err(str(e))
        backends.sync_modules()
        return _ok(msg="Service removed")
    body = request.get_json(silent=True) or {}
    try:
        entry = registry.update(
            name,
            url=body.get("url"),
            type=body.get("type"),
            enabled=body.get("enabled"),
            name=body.get("name") or None,
            token=body.get("token"),  # omitted = keep the stored token
        )
    except ValueError as e:
        return _err(str(e))
    backends.sync_modules()
    return _ok(registry.public(entry), msg="Service updated")


@app.route("/api/services/<name>/test", methods=["POST"])
def api_service_test(name):
    entry = registry.get(name)
    if not entry:
        return _err("Unknown service")
    return _ok(_service_status(entry))


# Backend API versions this portal can drive.
SUPPORTED_API_VERSIONS = (1,)


def _compat(entry, info):
    """'ok', 'type_mismatch', 'unsupported_api' or 'unknown' (no usable info)."""
    if not info:
        return "unknown"
    versions = info.get("api_versions") or [info.get("api_version")]
    if not any(v in SUPPORTED_API_VERSIONS for v in versions):
        return "unsupported_api"
    if entry.get("type") in registry.KNOWN_TYPES and info.get("type") != entry["type"]:
        return "type_mismatch"
    return "ok"


def _service_status(entry):
    """A registry entry for the API (no token) with live health and auth state.

    auth is 'ok', 'invalid' (wrong token), 'unconfigured' (the backend has no
    API_TOKEN) or 'error'; only probed when the backend is online. With a
    working token the backend's /api/v1/info adds backend (its service, type,
    version, API version) and compat (see _compat).
    """
    svc = registry.public(entry)
    if not svc["enabled"]:
        svc.update(online=False, ready=False)
        return svc
    h = backends.health(entry["name"])
    svc["online"] = h.get("online", False)
    svc["ready"] = h.get("ready", False)
    if h.get("error"):
        svc["error"] = h["error"]
    if svc["online"]:
        probe = backends.inspect(entry["name"])
        svc["auth"] = probe["auth"]
        if probe["auth"] == "ok":
            info = probe["info"] or {}
            svc["backend"] = {k: info.get(k) for k in ("service", "type", "version", "api_version")}
            svc["compat"] = _compat(entry, probe["info"])
    return svc


@app.route("/api/module/<name>/metrics")
def api_module_metrics(name):
    try:
        return Response(backends.raw_metrics(name),
                        mimetype="text/plain; version=0.0.4; charset=utf-8")
    except backends.BackendError as e:
        return _err(str(e))


@app.route("/api/module/<name>/metrics/parsed")
def api_module_metrics_parsed(name):
    try:
        text = backends.raw_metrics(name)
        s = metrics.summarize(text)
        for line in text.splitlines():
            if line.startswith("http_requests_total{") and 'code="total"' in line:
                try:
                    s["http_requests_total"] = float(line.rstrip().split()[-1])
                except (ValueError, IndexError):
                    pass
                break
        return _ok(s)
    except backends.BackendError as e:
        return _err(str(e))


# ── Backend proxy (all methods) ─────────────────────────────────────────────

@app.route("/api/module/<path:name>/proxy/<path:subpath>", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
def api_module_proxy(name, subpath):
    if not backends.valid_name(name):
        return _err("Invalid module name")
    json_body = None
    if request.is_json:
        json_body = request.get_json(silent=True)
    form = request.form or None
    files = {k: (v.filename, v.stream, v.mimetype) for k, v in request.files.items()} or None
    try:
        resp = backends.call(
            name, request.method, subpath,
            params=request.args, json_body=json_body, form=form, files=files,
        )
    except backends.BackendError as e:
        return _err(str(e))
    # A backend 401 means its token is wrong, not that the portal session
    # ended: passing the 401 on would send the browser back to the login page.
    if resp.status_code == 401:
        return _err(f"{name} rejected the API token; update it on the Services page", code=502)
    ctype = resp.headers.get("Content-Type", "")
    if "application/json" in ctype:
        try:
            return (resp.json(), resp.status_code)
        except ValueError:
            pass
    return Response(resp.content, status=resp.status_code, content_type=ctype or "text/plain")


# ── Production server ───────────────────────────────────────────────────────
# waitress: one process, several threads. One process on purpose: login
# lockouts, the caches and the write lock live in memory, and separate worker
# processes would each keep their own copy.

def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        log.warning("Ignoring invalid %s=%r; using %s", name, os.environ.get(name), default)
        return default


def _server_options():
    """waitress settings, from the environment."""
    return {
        "host": os.environ.get("LISTEN_HOST", "0.0.0.0"),
        "port": _env_int("WEBUI_PORT", 8080),
        "threads": max(1, _env_int("THREADS", 8)),
        # Refuse oversized bodies before buffering them all. The slack leaves
        # the exact limit to Flask, which answers with a JSON error.
        "max_request_body_size": app.config["MAX_CONTENT_LENGTH"] + 1024 * 1024,
        "ident": "",  # no "Server:" header
    }


def main():
    from waitress import serve

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    opts = _server_options()
    log.info("webui portal listening on %s:%s (%s threads)", opts["host"], opts["port"], opts["threads"])
    serve(app, **opts)


if __name__ == "__main__":
    main()
