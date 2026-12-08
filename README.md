<div align="center">

```
 /$$      /$$ /$$$$$$$$ /$$$$$$$  /$$   /$$ /$$$$$$
| $$  /$ | $$| $$_____/| $$__  $$| $$  | $$|_  $$_/
| $$ /$$$| $$| $$      | $$  \ $$| $$  | $$  | $$  
| $$/$$ $$ $$| $$$$$   | $$$$$$$ | $$  | $$  | $$  
| $$$$_  $$$$| $$__/   | $$__  $$| $$  | $$  | $$  
| $$$/ \  $$$| $$      | $$  \ $$| $$  | $$  | $$  
| $$/   \  $$| $$$$$$$$| $$$$$$$/|  $$$$$$/ /$$$$$$
|__/     \__/|________/|_______/  \______/ |______/
                                                   
                                                   
                                                   
```

### One admin console for your self-hosted services

**A lightweight web facade (Flask, requests and the waitress server)** that gives you a single login and a
single dashboard for your web services — it proxies the APIs of `nginx-webui`,
`bind9-webui`, and any other backend you register, and renders every one of them
in one place. No database, no build step, ~35 MB RAM.

<!-- badges (static, no network lookups) -->
![Python](https://img.shields.io/badge/Python-3.10+-blue?logo=python&logoColor=white)
![Stack](https://img.shields.io/badge/Flask-Docker-Vanilla%20JS-green)
![Docker](https://img.shields.io/badge/Docker-24273D?logo=docker&logoColor=white)
![Style](https://img.shields.io/badge/dark%20%2F%20light-mode-blueviolet)
![License](https://img.shields.io/badge/license-MIT-orange)
![maintained](https://img.shields.io/badge/maintained-yes-2ea44f)
![PRs](https://img.shields.io/badge/PRs-welcome-2ea44f)

This is the **portal frontend**. The backends it manages — nginx and BIND9 —
are pure JSON APIs with no UI of their own. Point this facade at them over plain
HTTP and the full management dashboards appear here, in your browser.

</div>

---

## Install — one line

Copy-paste this. The installer clones the repo into `~/webui` (needs `git`),
then asks which deployment you want:

```bash
curl -fsSL https://raw.githubusercontent.com/himalsimkhada/webui/main/install.sh | bash
```

> The **nginx-webui** and **bind9-webui** installers detect when this portal is
> not running and offer to install it for you — so a typical stack is still one
> command plus a couple of *"want the dashboard too?"* prompts.
>
> Not ready yet? `./install.sh --check` does a safe dry run and reports what the
> installer would detect on your machine without changing anything.

---

> **Upgrading from 1.x:** backends no longer share `WEBUI_PASSWORD`. Each
> one has its own API token. Update the portal and the backends, re-run each
> backend's `install.sh` (it prints the token), and paste each token into the
> service under *Services → Edit*. Until you do, those services show
> `token rejected` or `backend has no token`. `WEBUI_PASSWORD` remains the
> password for logging in to the portal itself. The backend images moved to
> `ghcr.io/himalsimkhada/nginx-webui` and `ghcr.io/himalsimkhada/bind9-webui`;
> all compose files now use the `:2` tag.

> **Upgrading to 2.1 (users):** nothing to do. On first start the portal
> creates user `admin` with your current `WEBUI_PASSWORD`; log in with that
> username and password. Add more people on the *Users* page. From then on
> passwords live in the portal's database, so changing `WEBUI_PASSWORD` no
> longer changes the admin password (change it under your name in the header).

---

## Table of Contents

- [Why webui?](#why-webui)
- [Features](#features)
- [Quick start](#quick-start)
- [Requirements](#requirements)
- [Deployment options](#deployment-options)
  - [1. Docker](#option-1--docker)
  - [2. Manual (bare-metal)](#option-2--manual-bare-metal)
- [Configuration](#configuration)
- [Adding backends](#adding-backends)
- [Security notes](#security-notes)
- [API reference](#api-reference)
- [Development](#development)
- [Project structure](#project-structure)
- [How it works](#how-it-works)
- [License](#license)

---

## Why webui?

Self-hosting usually means one dashboard per service, each with its own port,
its own login and its own look. This project collapses that into **one portal**:
register your backend services (nginx, BIND9, anything with the same API shape),
and the facade proxies them into a single UI behind one login.

The backends stay yours — this portal just makes logging into and browsing them
pleasant.

---

## Features

| | |
|---|---|
| **Single admin console** | One login, one dashboard, one port. A *Services* page shows every registered backend with live health/ready probes and working proxy links. |
| **Service registry (UI-managed)** | Add/remove/enable backends from the *Services* page (name + type + URL + port + API token). Multiple instances of the same type are supported (e.g. one nginx per server). Stored in a small owner-only JSON file, seeded from `PORTAL_MODULES`. |
| **Port-based facade** | `/api/module/<name>/proxy/<path>` forwards to a backend with that backend's own API token (`Authorization: Bearer`). Tokens stay on the server and are never sent to the browser. |
| **Full nginx dashboard** | The *Nginx* page browses/edits config files, manages sites (create reverse-proxy sites, edit, enable/disable, delete), runs `nginx -t` and reload — fed by the `nginx-webui` backend. |
| **Full BIND9 dashboard** | The *BIND* page manages zones (add/edit/index zones, records, raw zone files, dig, host mapper, config files), rndc controls and logs — fed by the `bind9-webui` backend. |
| **Built-in metrics** | `/metrics`, `/healthz`, `/readyz` (Prometheus text, dependency-free) for this portal, plus aggregated backend metrics on the dashboard. |
| **System status** | Host uptime, load, CPU cores, memory/swap/disk usage. |
| **Users and roles** | Personal accounts as *viewer* (read only), *operator* (also change nginx and BIND) or *admin* (also services, users, backups). |
| **New site in one step** | One form creates the nginx reverse-proxy site (optionally with a saved certificate), checks and reloads nginx, then adds the DNS record in BIND. If any step fails, the earlier ones are undone. |
| **Audit log** | Every change, login and backup download with user, address, time and result; filterable in the UI. |
| **Access protection** | Per-backend API tokens kept server-side, 30-min *remember me* auto-logout, brute-force lockout (5 failures → 15 min), dark/light mode. |

---

## Quick start

Install in one command — when streamed, the installer clones the repo into
`~/webui` (needs `git`) and runs from there:

```bash
curl -fsSL https://raw.githubusercontent.com/himalsimkhada/webui/main/install.sh | bash
```

Or clone and run directly:

```bash
git clone https://github.com/himalsimkhada/webui.git
cd webui
./install.sh
```

You'll be asked which deployment you want:

```
  1) Docker   - admin facade in a container (recommended)
  2) Manual   - admin facade installed directly on this machine
```

Open http://localhost:8080 and log in as `admin` with the password you chose
(`WEBUI_PASSWORD`). Add accounts for other people on the *Users* page. Then, on
the *Services* page, paste each backend's API token (its installer prints it).
When a backend installer launches this one, that backend is connected already.

> **Dry run first:** `./install.sh --check` reports what the installer detects
> on your machine (distro, Docker + compose, python3) without changing a thing.

---

## Requirements

- Linux (Docker mode) or Linux + Python 3.10+ (manual mode)
- `sudo` access
- `git` for the one-line install
- Docker is **optional** — needed only for the containerized deployment
- Backend services (`nginx-webui`, `bind9-webui`) are **optional** — install any
  that you want this portal to manage. The installer of each backend offers to
  install this portal when it is not running.

Supported distros: Debian/Ubuntu (apt), RHEL/Fedora (dnf), Arch (pacman).

---

## Deployment options

| Option | What runs where | When to pick it |
|---|---|---|
| **1. Docker** | The portal in a container (pulls the published image) | Recommended: nothing to install on the host besides Docker |
| **2. Manual** | Everything on this machine, systemd service | Minimal footprint, single server |

### Option 1 — Docker

The compose file pulls the published image (`ghcr.io/himalsimkhada/webui:2`, which follows 2.x releases)
and publishes the portal on **8080**. It reaches backends on the Docker host via
`host.docker.internal` (added automatically with `extra_hosts`):

```bash
./install.sh    # choose 1) Docker
```

By hand:

```bash
cp .env.example .env
# edit .env: set WEBUI_PASSWORD (for logging in to the portal), a random
# SECRET_KEY (openssl rand -hex 32) and PORTAL_MODULES (your backend URLs);
# then add each backend's API token on the Services page
chmod 600 .env
docker compose up -d
```

### Option 2 — Manual (bare-metal)

Everything on this one machine, managed as a systemd service. Portal at
`http://localhost:8080`.

```bash
./install.sh    # choose 2) Manual
```

By hand:

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
WEBUI_PASSWORD='your-password' SECRET_KEY='a-long-random-string' \
PORTAL_MODULES='nginx=http://127.0.0.1:8400,bind=http://127.0.0.1:5000' \
./venv/bin/python app.py
```

As a boot-starting service:

```bash
sudo cp webui.service /etc/systemd/system/
# edit /path/to/webui and add your env as an EnvironmentFile (or the installer does it)
sudo systemctl daemon-reload
sudo systemctl enable --now webui
```

---

## Configuration

All container settings live in `.env` (see `.env.example`); bare-metal uses
environment variables or the systemd `EnvironmentFile` (`/etc/webui.env` when
installed via `install.sh`):

| Variable | Default | Purpose |
|----------|---------|---------|
| `PORTAL_MODULES` | `nginx=http://host.docker.internal:8400,bind=http://host.docker.internal:5000` | Comma-separated `name=base_url` list that **seeds** the service registry on first run |
| `SERVICE_REGISTRY_FILE` | `services.json` | Where registered services persist (a named volume `/data/services.json` in Docker) |
| `WEBUI_PASSWORD` | *(empty)* | Password of the first admin (user `admin`), created when there are no users yet. Ignored afterwards. With no users and no password the API refuses requests |
| `WEBUI_DB` | `webui.db` next to `SERVICE_REGISTRY_FILE` | SQLite file with users and the audit log (`/data/webui.db` in Docker, mode 600) |
| `AUDIT_RETENTION_DAYS` | `365` | Audit entries older than this are deleted |
| `PORTAL_TOKEN_<NAME>` | *(empty)* | API token of a module seeded from `PORTAL_MODULES` (e.g. `PORTAL_TOKEN_NGINX`); first run only |
| `ALLOW_NO_AUTH` | `false` | With no users, `true` lets everyone in as an anonymous admin (trusted networks only) |
| `SECRET_KEY` | *(random per process)* | Secret used to sign the session cookie. Set a long random value so logins survive restarts |
| `TRUSTED_PROXIES` | loopback + private ranges | Comma-separated CIDRs whose `X-Forwarded-For` header is trusted for the login lockout |
| `WEBUI_PORT` | `8080` | Port the portal listens on (and is published on in Docker) |
| `LISTEN_HOST` | `0.0.0.0` | Address the server listens on (`127.0.0.1` = this machine only) |
| `THREADS` | `8` | Worker threads of the waitress server (one process; requests run in parallel) |
| `MAX_UPLOAD_MB` | `32` | Largest request accepted (backup restores pass through the portal); bigger ones get a 413 |
| `BACKEND_TIMEOUT` | `30` | Seconds to wait for backend responses. Zone/config saves validate and reload BIND, so keep it generous |

---

## Adding backends

The facade expects each backend to expose:

- `/healthz`, `/readyz` — liveness/readiness probes (unauthenticated)
- `/metrics` — Prometheus text metrics, behind the token
- `/api/v1/*` — JSON API, behind the token (the portal calls the versioned paths)
- `/api/v1/info` — `{service, type, version, api_version, api_versions, capabilities}`,
  behind the token. The Services page shows the backend's version and warns
  when the token is wrong, the backend's type differs from the registered type
  (`wrong type`), its API version isn't supported (`incompatible version`), or
  it doesn't answer `/info` (`unknown backend`, usually a backend that is too old)

Every request except the probes must carry `Authorization: Bearer <API_TOKEN>`;
the facade adds it from the service's registry entry.

The bundled backends match this out of the box:

| Module | Repo | Expected URL |
|---|---|---|
| `nginx` | [`himalsimkhada/nginx-webui`](https://github.com/himalsimkhada/nginx-webui) (backend-only) | `http://127.0.0.1:8400` |
| `bind` | [`himalsimkhada/bind9-webui`](https://github.com/himalsimkhada/bind9-webui) | `http://127.0.0.1:5000` |

`PORTAL_MODULES` e.g. `nginx=http://127.0.0.1:8400,bind=http://127.0.0.1:5000`
**only seeds the registry on first run** — after that, add services from the
*Services* page in the UI, which persists them to `SERVICE_REGISTRY_FILE`.

> **API tokens:** each backend has its own `API_TOKEN`. Its installer generates
> it, keeps it on re-runs and prints it. Paste it into the service's *API
> token* field. The Services page flags a service whose token is rejected
> (`token rejected`) or whose backend has no token set (`backend has no token`).
> To rotate a token, change `API_TOKEN` on the backend, restart it and paste
> the new value under *Edit*.

---

## Security notes

- **Limit who can reach the portal.** Port 8080 is published on every
  interface by default, and logging in gives control of every backend. Allow
  only your admin network in the firewall, or put the portal behind a VPN or a
  TLS reverse proxy.
- **Users and roles.** Each person logs in with their own account; passwords are stored as scrypt hashes in `webui.db` (mode 600). Roles are enforced by the server: *viewer* reads; *operator* also changes nginx/BIND and reads their config files (which can hold secrets); *admin* also manages services, users, backups and restores, and reads the audit log. The last active admin can't be removed, demoted or disabled. Changing a user's password, role or disabled state logs out their sessions.
- **Audit log.** Every change (allowed or refused), login, failed login and backup download is recorded with user, address, time and HTTP status. Request bodies are never stored, since they can hold keys and tokens. The portal also tells each backend who acted (`X-Webui-User`), so the backends' own logs name the user.
- Logins take as long for unknown usernames as for wrong passwords, so usernames can't be probed by timing.
- Each backend has its own API token, stored in `SERVICE_REGISTRY_FILE` (mode 600) and sent only server-to-server. The API never returns it (services show `has_token` instead). A leaked token unlocks one backend, not all of them.
- Tokens travel over plain HTTP unless the service URL is `https://`. For backends on other machines, use TLS or a private network.
- With no users and no `WEBUI_PASSWORD`, the portal refuses API requests (unless `ALLOW_NO_AUTH=true`).
- Sessions use a signed `HttpOnly`, `SameSite=Lax` cookie. There is no fixed fallback `SECRET_KEY`: without one, a random key is used. **Brute-force lockout** (5 failed logins → 15 min block) uses the real client IP; `X-Forwarded-For` is only trusted from `TRUSTED_PROXIES`.
- **CSRF protection:** every `POST`/`PUT`/`DELETE`/`PATCH` must send the header `X-Webui-Request: 1` (the bundled frontend always does). A malicious page can't add that header to a cross-site request, so it can't make a logged-in browser change anything. Scripts calling the API directly must send it too.
- Backend access goes through `host.docker.internal` / explicit URLs only — the portal never exposes or proxies arbitrary external hosts beyond the registered services (path-traversal safe).
- `/healthz` and `/readyz` are open (probes); `/metrics` and every `/api/*` endpoint require auth.
- Served by **waitress** (a production WSGI server), not Flask's development server: oversized requests are refused before they are buffered, and there is no `Server:` header.
- No build step, no runtime downloads, no telemetry, no analytics.

---

## API reference

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/session` | Auth state |
| POST | `/api/login` | Login (`username`, `password`, `remember`) |
| POST | `/api/logout` | Logout |
| GET | `/api/me` | The logged-in user and role |
| POST | `/api/me/password` | Change your password (`current`, `new`) |
| GET · POST | `/api/users` | List / create users (admin; POST body: `username`, `password`, `role`) |
| PUT · DELETE | `/api/users/<id>` | Change `role`, `disabled` or `password` / delete a user (admin) |
| GET | `/api/audit` | Audit log, newest first (admin; `limit`, `before`, `user`, `q`) |
| POST | `/api/flows/new-site/plan` | Check a new site without changing anything (operator) |
| POST | `/api/flows/new-site` | Create an nginx site and its DNS record, undone on failure (operator; body: `hostname`, `zone`, `record_type` A/AAAA/CNAME, `record_value`, `upstream`, `nginx`, `bind`, optional `certificate`, `websocket`, `redirect_http`, `site_name`) |
| GET | `/api/system` | Host status (uptime/load/mem/disk) |
| GET · POST | `/api/services` | List / register backend services (POST body: `name`, `type`, `url`, `token`) |
| PUT · DELETE | `/api/services/<name>` | Update / remove a service (omit `token` to keep it, `""` to remove it) |
| POST | `/api/services/<name>/test` | Probe a service |
| GET | `/api/modules` | Service health overview (with type + enabled) |
| GET | `/api/module/<name>/metrics` | Backend metrics (raw Prometheus) |
| GET | `/api/module/<name>/metrics/parsed` | Backend metrics (JSON gauges) |
| *any* | `/api/module/<name>/proxy/<path>` | Reverse proxy to the backend |
| GET | `/healthz` `/readyz` | Probes (open) |
| GET | `/metrics` | This service's metrics (auth-gated) |
| GET | `/api/metrics/portal` | This service's metrics (JSON gauges) |

---

## Development

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt   # app dependencies + pytest + ruff

pytest                      # full suite (registry, proxy, auth, probes)
ruff check .                # lint (CI fails on findings)
shellcheck -S warning install.sh tests/integration/*.sh
node --check static/app.js  # frontend syntax check (optional)
tests/integration/run.sh  # build the image, run it, drive it like a browser (needs Docker)
```

The suite covers users, roles and the audit log, the service registry, per-backend tokens, auth + lockout,
system info, and the metrics/health probes.

**CI** (GitHub Actions, every push and PR) runs ruff and shellcheck, the test
suite on Python 3.10, 3.12 and 3.13, and the integration test.

**Dependencies** are pinned in `requirements.txt`, generated from
`requirements.in` (`uv pip compile --python-version 3.10 requirements.in -o requirements.txt`).
Dependabot opens weekly update PRs for Python packages, GitHub Actions and the
Docker base image.

### Releasing

1. Set `VERSION` in `app.py` (e.g. `2.1.0`) and commit.
2. Tag and push: `git tag -a v2.1.0 -m v2.1.0 && git push origin v2.1.0`.

The *Release* workflow checks that the tag matches `VERSION`, runs CI, builds
the image for `linux/amd64` and `linux/arm64`, pushes it to
`ghcr.io/himalsimkhada/webui` as `2.1.0`, `2.1`, `2` and `latest`, and
creates the GitHub release with generated notes. A tag like `v2.1.0-rc.1`
publishes only that tag and marks the release as a pre-release.
---

## Project structure

```
webui/
├── app.py            # Flask facade — auth, roles, dashboard, proxy, probes
├── accounts.py       # users and the audit log (SQLite, webui.db)
├── site_flow.py      # "new site" flow: nginx site + DNS record, with rollback
├── backends.py       # proxy client (bearer tokens), module map from the registry
├── registry.py       # persistent service registry (services.json, UI-managed)
├── metrics.py        # dependency-free prometheus metrics
├── system_info.py    # host status from /proc
├── templates/ static/  # single-page UI (vanilla JS, dark/light)
├── tests/            # pytest suite
├── requirements.txt  # flask
├── Dockerfile        # Container image (published to ghcr.io)
├── docker-compose.yml # Portal image + named volume + host.docker.internal
├── install.sh        # bootstrapping one-shot installer (--check safe)
├── webui.service     # Systemd unit (bare-metal)
├── .env.example      # Container configuration template
└── LICENSE           # MIT
```

> The backend services live in the companion repos
> [himalsimkhada/nginx-webui](https://github.com/himalsimkhada/nginx-webui) and
> [himalsimkhada/bind9-webui](https://github.com/himalsimkhada/bind9-webui) —
> API-only, with installers that offer to install this portal for you.

---

## How it works

- **Registry** — backend services are seeded from `PORTAL_MODULES` on first run,
  then maintained from the *Services* page; persisted to `SERVICE_REGISTRY_FILE`.
- **Proxy** — the facade answers the browser on `/api/module/<name>/proxy/<path>`,
  forwards to the backend with that service's API token. A backend 401 (wrong
  token) comes back as a 502 with an explanation, so it never logs you out.
- **Frontend** — a single-page UI (vanilla JS, no frameworks) that renders each
  module's dashboard from the proxied API, with a Services page for management.
- **Probes & metrics** — `/healthz`/`/readyz` for orchestration and `/metrics`
  (Prometheus text) for monitoring, plus aggregated backend gauges for the
  dashboard.

No database for the portal itself (just the small `services.json` registry), no
magic — plain HTTP and JSON end to end.

---

<div align="center">

**Poke around, file an issue, open a PR — feedback welcome.**

</div>

## License

MIT