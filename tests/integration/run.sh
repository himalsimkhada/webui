#!/usr/bin/env bash
#
# Integration test: build the portal image, run it, and drive it the way the
# browser does (login, CSRF header, services, proxy). When the published
# nginx-webui image can be pulled, it also runs that backend next to the
# portal and checks the whole chain: token, /api/v1/info, proxied calls.
# Needs Docker, curl, openssl and python3. CI runs it; it also runs locally:
#
#   tests/integration/run.sh
#   IMAGE=my/tag SKIP_BUILD=1 NGINX_IMAGE=other/tag tests/integration/run.sh

set -euo pipefail
cd "$(dirname "$0")/../.."

IMAGE="${IMAGE:-webui:ci}"
NGINX_IMAGE="${NGINX_IMAGE:-ghcr.io/himalsimkhada/nginx-webui:2}"
NET="webui-ci"
PORTAL="webui-ci"
BACKEND="nginx-webui-ci"
PORT="${PORT:-18080}"
BASE="http://127.0.0.1:$PORT"
PASSWORD="ci-$(openssl rand -hex 8)"
TOKEN="$(openssl rand -hex 32)"
JAR="$(mktemp)"
ADMIN_JAR="$JAR"
VIEWER_JAR="$(mktemp)"
VIEWER_PW="viewer-$(openssl rand -hex 8)"

pass() { printf '  ok   %s\n' "$*"; }
skip() { printf '  skip %s\n' "$*"; }
# On GitHub Actions, also report a failure as an error annotation: those are
# readable on the run page (and through the API) without downloading logs.
annotate() {
  [ "${GITHUB_ACTIONS:-}" = "true" ] || return 0
  python3 -c 'import sys; t, m = sys.argv[1], sys.argv[2][-3500:]
enc = lambda s: s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
print("::error title=%s::%s" % (enc(t).replace(":", "%3A").replace(",", "%2C"), enc(m)))' "$1" "$2"
}
fail() { printf '  FAIL %s\n' "$*" >&2; annotate "integration test failed" "$*"; exit 1; }
# A command that fails outside fail() (set -e) is reported with its line.
trap 'annotate "integration test failed" "line $LINENO: $BASH_COMMAND"' ERR

cleanup() {
  local rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "--- portal logs" >&2
    docker logs "$PORTAL" >&2 2>&1 || true
    docker logs "$BACKEND" >&2 2>&1 || true
    annotate "portal container log" "$(docker logs --tail 40 "$PORTAL" 2>&1 || echo 'no container')"
  fi
  docker rm -f "$PORTAL" "$BACKEND" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  rm -f "$ADMIN_JAR" "$VIEWER_JAR"
  exit "$rc"
}
trap cleanup EXIT

# call METHOD PATH [JSON] -> sets CODE and BODY; sends the session cookie
# and the CSRF header like the bundled frontend
call() {
  local method="$1" url="$2" body="${3:-}" out
  local args=(-s -o "" -w '%{http_code}' -b "$JAR" -c "$JAR" -X "$method" -H 'X-Webui-Request: 1')
  out="$(mktemp)"
  args[2]="$out"
  if [ -n "$body" ]; then
    args+=(-H 'Content-Type: application/json' --data "$body")
  fi
  CODE="$(curl "${args[@]}" "$BASE$url")"
  BODY="$(cat "$out")"
  rm -f "$out"
}

# field EXPR: evaluate a Python expression on the JSON body as `d`
field() { python3 -c "import json,sys; d=json.loads(sys.argv[1]); print($1)" "$BODY"; }

expect_code() { [ "$CODE" = "$1" ] || fail "$2: expected HTTP $1, got $CODE: $BODY"; pass "$2"; }

if [ -z "${SKIP_BUILD:-}" ]; then
  echo "==> Building $IMAGE"
  docker build -q -t "$IMAGE" . >/dev/null
fi

docker rm -f "$PORTAL" "$BACKEND" >/dev/null 2>&1 || true
docker network rm "$NET" >/dev/null 2>&1 || true
docker network create "$NET" >/dev/null

WITH_BACKEND=""
if docker pull -q "$NGINX_IMAGE" >/dev/null 2>&1; then
  echo "==> Starting backend $NGINX_IMAGE"
  docker run -d --name "$BACKEND" --network "$NET" -e API_TOKEN="$TOKEN" "$NGINX_IMAGE" >/dev/null
  WITH_BACKEND=1
else
  skip "backend checks: cannot pull $NGINX_IMAGE (not published yet?)"
fi

echo "==> Starting $IMAGE"
docker run -d --name "$PORTAL" --network "$NET" -p "127.0.0.1:$PORT:8080" \
  -e WEBUI_PASSWORD="$PASSWORD" -e SECRET_KEY="$(openssl rand -hex 32)" \
  -e PORTAL_MODULES="nginx=http://$BACKEND:8400" -e PORTAL_TOKEN_NGINX="$TOKEN" \
  "$IMAGE" >/dev/null
for _ in $(seq 1 30); do
  curl -fs "$BASE/healthz" >/dev/null 2>&1 && break
  sleep 1
done
curl -fs "$BASE/healthz" >/dev/null || fail "portal did not come up"
pass "healthz answers"

echo "==> Login and CSRF"
CODE="$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/services")"
expect_code 401 "API needs a login"
call POST /api/login '{"password": "wrong"}'
expect_code 401 "wrong password is refused"
call POST /api/login "{\"username\": \"admin\", \"password\": \"$PASSWORD\"}"
expect_code 200 "login as the first admin (from WEBUI_PASSWORD)"
[ "$(field 'd["data"]["user"]["role"]')" = "admin" ] || fail "first user is not an admin: $BODY"
CODE="$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" -X POST -H 'Content-Type: application/json' \
  --data '{"name": "x", "url": "http://x:1"}' "$BASE/api/services")"
expect_code 403 "a write without the CSRF header is refused"
CODE="$(curl -s -o /dev/null -w '%{http_code}' "$BASE/")"
expect_code 200 "the frontend page loads"

echo "==> Service registry"
call GET /api/services
expect_code 200 "list services"
[ "$(field 'd["data"][0]["name"]')" = "nginx" ] || fail "seeded service missing: $BODY"
[ "$(field '"token" in d["data"][0]')" = "False" ] || fail "token leaked in the API: $BODY"
[ "$(field 'd["data"][0]["has_token"]')" = "True" ] || fail "seeded token missing: $BODY"
pass "seeded from PORTAL_MODULES with its token, token not returned"
# The seeded registry is written on its first change.
call PUT /api/services/nginx '{"enabled": true}'
expect_code 200 "update a service"
mode="$(docker exec "$PORTAL" stat -c '%a' /data/services.json)"
[ "$mode" = "600" ] || fail "services.json mode is $mode, not 600"
pass "services.json is owner-only"

echo "==> Users and the audit log"
call POST /api/users "{\"username\": \"vera\", \"password\": \"$VIEWER_PW\", \"role\": \"viewer\"}"
expect_code 200 "admin creates a viewer"
mode="$(docker exec "$PORTAL" stat -c '%a' /data/webui.db)"
[ "$mode" = "600" ] || fail "webui.db mode is $mode, not 600"
pass "webui.db is owner-only"
JAR="$VIEWER_JAR"
call POST /api/login "{\"username\": \"vera\", \"password\": \"$VIEWER_PW\"}"
expect_code 200 "the viewer logs in"
call GET /api/services
expect_code 200 "the viewer can read"
call PUT /api/services/nginx '{"enabled": true}'
expect_code 403 "the viewer can't change services"
call GET /api/audit
expect_code 403 "the viewer can't read the audit log"
JAR="$ADMIN_JAR"
call GET "/api/audit?user=vera"
expect_code 200 "admin reads the audit log"
[ "$(field '[e["action"] for e in d["data"]][:2]')" = "['PUT /api/services/nginx', 'login']" ] \
  || fail "audit log is missing the viewer's attempt: $BODY"
[ "$(field 'd["data"][0]["status"]')" = "403" ] || fail "audit log has the wrong status: $BODY"
pass "the refused change and the login are in the audit log"
docker restart "$PORTAL" >/dev/null
for _ in $(seq 1 30); do
  curl -fs "$BASE/healthz" >/dev/null 2>&1 && break
  sleep 1
done
call POST /api/login "{\"username\": \"admin\", \"password\": \"$PASSWORD\"}"
call GET "/api/audit?user=vera"
[ "$(field 'len(d["data"])')" -ge 2 ] || fail "audit log lost on restart: $BODY"
pass "users and the audit log survive a restart"

if [ -n "$WITH_BACKEND" ]; then
  echo "==> Portal -> nginx-webui"
  ok=""
  for _ in $(seq 1 30); do
    call GET /api/services
    if [ "$(field 'd["data"][0].get("auth")')" = "ok" ]; then ok=1; break; fi
    sleep 1
  done
  [ -n "$ok" ] || fail "backend never reported auth ok: $BODY"
  [ "$(field 'd["data"][0]["compat"]')" = "ok" ] || fail "backend not compatible: $BODY"
  pass "token accepted, backend $(field 'd["data"][0]["backend"]["version"]') compatible"
  call GET /api/module/nginx/proxy/api/v1/sites
  expect_code 200 "proxied call to the backend"
  call PUT /api/services/nginx "{\"token\": \"$(openssl rand -hex 32)\"}"
  call GET /api/module/nginx/proxy/api/v1/sites
  expect_code 502 "a wrong token is a 502, not a logout"
  call GET /api/session
  [ "$(field 'd["data"]["auth"]')" = "True" ] || fail "portal session lost: $BODY"
  pass "portal session survives a backend 401"
fi

echo "All webui integration checks passed."
